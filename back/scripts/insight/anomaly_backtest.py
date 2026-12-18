"""이상 탐지 규칙을 과거 전체에 소급해 사건 수를 센다 (기능 B 원형·B4). 읽기 전용.

    cd back && uv run python scripts/insight/anomaly_backtest.py [--db dev|prod] [--company 1]

대상: 계정 전체 + 광고비 비중 10% 이상 매체, 지표 광고비·클릭·매출.
사건 = 7일 이내에 이어진 판정을 하나로 묶은 것. z 점수는 배율과 무관하므로
dev / prod 결과가 같다.

일별 방식(zscores)은 사건 수가 적지만 지속 하락을 놓치고(synthetic_check),
7일 평균 방식(zscores_weekly)은 하락을 잡지만 사건 수가 많다. 어느 쪽을 쓸지는
docs/분석알고리즘-개발할일.md 의 D8 — 7일 평균 · |z|≥3 3일로 확정(2026-12-16). 제품 규칙 그대로의
소급은 product_backtest.py.
"""

from __future__ import annotations

import argparse

from _common import (
    add_db_args,
    detect_events,
    db_source,
    load_daily,
    readonly_conn,
    zscores,
    zscores_weekly,
)

MAJOR_SHARE = 0.10
TARGET_METRICS = ("cost", "clk", "rev")
# (라벨, z 방식, detect_events 인자)
RULES = [
    ("일별 · 원안: 급변 3.5 · |z|≥2 3일", "daily", dict(spike_z=3.5, sustain_z=2.0, sustain_days=3)),
    ("일별 · 급변 6.0 · |z|≥3 5일", "daily", dict(spike_z=6.0, sustain_z=3.0, sustain_days=5)),
    ("일별 · |z|≥3 5일", "daily", dict(sustain_z=3.0, sustain_days=5)),
    ("7일 평균 · |z|≥3 3일", "weekly", dict(sustain_z=3.0, sustain_days=3)),
    ("7일 평균 · |z|≥4 3일", "weekly", dict(sustain_z=4.0, sustain_days=3)),
]
LIST_RULE = 3  # 사건 목록을 보여 줄 규칙 (RULES 의 위치)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_db_args(parser)
    parser.add_argument("--recent", type=int, default=10, help="확정 규칙 사건을 최근 몇 건 보여 줄지")
    args = parser.parse_args()

    with readonly_conn(*db_source(args)) as conn:
        df = load_daily(conn, args.company)

    share = df.groupby("campaign_type")["cost"].sum() / df["cost"].sum()
    major = share[share >= MAJOR_SHARE].index.tolist()
    total = df.groupby("report_date")[list(TARGET_METRICS)].sum()
    series = {("전체", m): total[m] for m in TARGET_METRICS}
    for media in major:
        one = df[df["campaign_type"] == media].set_index("report_date")
        for m in TARGET_METRICS:
            series[(media, m)] = one[m]
    z_by = {
        "daily": {key: zscores(s) for key, s in series.items()},
        "weekly": {key: zscores_weekly(s) for key, s in series.items()},
    }

    span = (total.index.max() - total.index.min()).days - 63
    months = span / 30.4
    print(f"== 소급 {months:.1f}개월 · 주요 매체 {major}")
    print(f"{'규칙':34s} {'계정 전체':>8s} {'주요 매체 포함':>12s}  (월당 사건 수)")
    for label, method, kw in RULES:
        zs = z_by[method]
        acct = sum(len(detect_events(zs[("전체", m)], **kw)) for m in TARGET_METRICS)
        every = sum(len(detect_events(z, **kw)) for z in zs.values())
        print(f"{label:34s} {acct / months:8.2f} {every / months:12.2f}")

    label, method, kw = RULES[LIST_RULE]
    rows = []
    for (who, metric), z in z_by[method].items():
        for e in detect_events(z, **kw):
            rows.append((e["start"].date(), e["end"].date(), who, metric, e["mean_z"]))
    print(f"\n== [{label}] 사건 최근 {args.recent}건 (시작일, 마지막 판정일, 대상, 지표, 평균 z)")
    for row in sorted(rows, reverse=True)[: args.recent]:
        print("  ", row)


if __name__ == "__main__":
    main()
