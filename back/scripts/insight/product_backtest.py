"""제품 판정 규칙을 과거 전체 달에 그대로 돌려 본다 (B4 · D8 수용 기준). 읽기 전용.

    cd back && uv run python scripts/insight/product_backtest.py [--db dev|prod] [--env-file 경로]

anomaly_backtest.py 는 원형(_common)의 규칙 후보들을 비교했다. 이 스크립트는 **실제로 화면에
나가는 제품 코드** — `usual_range_service.usual_ranges` — 를 리포트 한 달씩 불러, 그 달 화면에
"평소 범위 밖"이 몇 개 뜨는지 센다. 원형과 달리 하루 튄 값 자르기(|z| 6), 방향별 사건 분리,
비율 지표(전환율·ROAS, B9), 매출 미수집 달 처리(B10)가 모두 들어 있다.

D8 수용 기준: **계정 전체 알림 월 2건 이하.** 여기서 "알림"은 그 달에 처음 시작된(또는
처음 확정된) 사건 수다 — 두 달에 걸친 사건을 두 번 세지 않는다.

DB 는 `_common.readonly_conn`(읽기 전용 트랜잭션)으로만 읽고, 계산은 app 코드가 한다.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import pandas as pd

from _common import add_db_args, db_source, load_daily, readonly_conn

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # back/ — app 패키지

from app.services.insight.seasonal import revenue_not_collected_months  # noqa: E402
from app.services.usual_range_service import (  # noqa: E402
    RANGE_METRICS,
    DailyTotal,
    common_data_end,
    usual_ranges,
)

ACCOUNT_ALERT_BUDGET = 2.0  # D8
NAMES = {
    "cost": "광고비",
    "clicks": "클릭",
    "revenue": "매출",
    "cvr": "전환율",
    "roas": "ROAS",
}


def _daily_totals(df) -> list[DailyTotal]:
    """load_daily 결과(매체·일) → 계정 전체 일별 합계. 전환수 규칙은 load_daily 가 이미 적용했다.

    제품과 같이, 가장 최근 데이터에서 늦게 올라온 매체가 있으면 그 매체의 마지막 기록일까지만
    쓴다(account_data_end 와 같은 규칙).
    """
    media_days = {
        m: set(g["report_date"].dt.date)
        for m, g in df[df["report_date"] > df["report_date"].max() - pd.Timedelta(days=14)]
        .groupby("campaign_type")
    }
    cutoff = common_data_end(media_days)
    if cutoff is not None:
        df = df[df["report_date"].dt.date <= cutoff]
    g = (
        df.groupby("report_date")[["imp", "clk", "cost", "conv", "rev"]]
        .sum()
        .sort_index()
    )
    return [
        DailyTotal(ts.date(), r.imp, r.clk, r.cost, r.conv, r.rev)
        for ts, r in g.iterrows()
    ]


def _not_collected(df) -> frozenset[tuple[int, int]]:
    m = df.assign(y=df["report_date"].dt.year, m=df["report_date"].dt.month)
    g = m.groupby(["campaign_type", "y", "m"])[["rev", "conv"]].sum()
    media_months: dict[str, dict[tuple[int, int], tuple[float, float]]] = defaultdict(
        dict
    )
    for (media, y, mo), r in g.iterrows():
        media_months[media][(int(y), int(mo))] = (float(r.rev), float(r.conv))
    return revenue_not_collected_months(media_months)


def _months(first: date, last: date):
    y, m = first.year, first.month
    while (y, m) <= (last.year, last.month):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_db_args(parser)
    parser.add_argument(
        "--recent", type=int, default=15, help="사건을 최근 몇 건 보여 줄지"
    )
    args = parser.parse_args()

    with readonly_conn(*db_source(args)) as conn:
        df = load_daily(conn, args.company)

    daily = _daily_totals(df)
    not_collected = _not_collected(df)
    print(f"== 매출 미수집 달(B10): {sorted(not_collected) or '없음'}")

    seen: set[tuple[str, date, int]] = (
        set()
    )  # (지표, 시작일, 방향) — 같은 사건을 두 달에 세지 않게
    new_by_month: dict[tuple[int, int], Counter] = {}
    status_by_month: dict[tuple[int, int], dict[str, str]] = defaultdict(dict)
    events = []
    for y, m in _months(daily[0].day, daily[-1].day):
        upto = [t for t in daily if (t.day.year, t.day.month) <= (y, m)]
        new = Counter()
        for r in usual_ranges(upto, y, m, revenue_not_collected=not_collected):
            status_by_month[(y, m)][r.metric] = r.status
            for e in r.events:
                key = (r.metric, e.start, e.direction)
                if key in seen:
                    continue
                seen.add(key)
                new[r.metric] += 1
                events.append(
                    (
                        e.start,
                        e.end,
                        NAMES[r.metric],
                        "상승" if e.direction > 0 else "하락",
                        e.mean_z,
                    )
                )
        new_by_month[(y, m)] = new

    # 판정이 가능했던 달부터 센다 — 앞쪽 기록 부족(기준선 56일 + 7일 전) 달은 뺀다
    first_scored = next(
        ym
        for ym in new_by_month
        if any(
            r.status != "insufficient"
            for r in usual_ranges(
                [t for t in daily if (t.day.year, t.day.month) <= ym],
                *ym,
                revenue_not_collected=not_collected,
            )
        )
    )
    months = [ym for ym in new_by_month if ym >= first_scored]

    print(
        f"== 판정 가능한 달 {len(months)}개 ({months[0][0]}-{months[0][1]:02d} ~ {months[-1][0]}-{months[-1][1]:02d})"
    )
    print(f"{'지표':6s} {'새 사건':>6s} {'월당':>6s}   상태(달 수) 안 / 밖 / 기록 부족")
    total = 0
    for mt in RANGE_METRICS:
        n = sum(new_by_month[ym][mt] for ym in months)
        total += n
        # 판정 가능한 달만 센다 — 위의 월당 사건 수와 같은 분모
        st = Counter(status_by_month[ym][mt] for ym in months)
        print(
            f"{NAMES[mt]:6s} {n:6d} {n / len(months):6.2f}   {st['in']:3d} / {st['out']:3d} / {st['insufficient']:3d}"
        )
    per_month = total / len(months)
    verdict = "통과" if per_month <= ACCOUNT_ALERT_BUDGET else "초과"
    print(
        f"\n== 계정 전체 새 사건 월 {per_month:.2f}건 → D8 기준(월 {ACCOUNT_ALERT_BUDGET}건 이하) {verdict}"
    )

    down = sum(
        1 for e in events if e[3] == "하락" and (e[0].year, e[0].month) >= first_scored
    )
    up = sum(
        1 for e in events if e[3] == "상승" and (e[0].year, e[0].month) >= first_scored
    )
    print(
        f"   방향: 하락 {down}건(월 {down / len(months):.2f}) · 상승 {up}건(월 {up / len(months):.2f})"
    )

    per = sorted(sum(new_by_month[ym].values()) for ym in months)
    over = sum(1 for v in per if v > ACCOUNT_ALERT_BUDGET)
    print(
        f"   달별 분포: 0건 {per.count(0)}달 · 최대 {per[-1]}건 · 2건 넘은 달 {over}개 / {len(months)}"
    )

    print(
        f"\n== 사건 최근 {args.recent}건 (시작일, 마지막 판정일, 지표, 방향, 평균 z) — 담당자와 대조할 것"
    )
    for row in sorted(events, reverse=True)[: args.recent]:
        print("  ", row[0], row[1], *row[2:])


if __name__ == "__main__":
    main()
