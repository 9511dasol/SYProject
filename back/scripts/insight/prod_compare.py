"""개발 DB 와 운영 DB 를 대조하고, 한 매체의 주간 추이를 운영 값으로 본다. 둘 다 읽기 전용.

    cd back && uv run python scripts/insight/prod_compare.py --from 2026-08 --to 2026-11
    cd back && uv run python scripts/insight/prod_compare.py --trend 구글DA --trend-from 2026-08-01 --trend-to 2026-11-30

- 대조: 월·매체 칸마다 개발 / 운영 배율을 구한다. 전부 같은 배율이면 축소 사본이다
  (2026-12-19 전 기간 확인 0.67 — _common.DEV_SCALE). 배율이 DEV_SCALE 과 다르면 경고한다.
- 추이: 지정 매체의 주간 노출·클릭·CTR·광고비·전환·매출 (운영 DB).

운영 env 는 기본으로 back/.env.bak-20261130-prod, 없으면 개발 env 의 PROD_DATABASE_URL 을 읽는다. 둘 다 없으면
--prod-env 로 지정한다.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from _common import DEV_ENV, DEV_SCALE, METRICS, load_daily, prod_source, readonly_conn


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--company", type=int, default=1)
    parser.add_argument("--dev-env", type=Path, default=DEV_ENV)
    parser.add_argument("--prod-env", type=Path, help="운영 DATABASE_URL 이 든 env (기본: 백업 파일, 없으면 개발 env 의 PROD_DATABASE_URL)")
    parser.add_argument("--from", dest="ym_from", default="2026-08", help="대조 시작 달 YYYY-MM")
    parser.add_argument("--to", dest="ym_to", default="2026-11", help="대조 끝 달 YYYY-MM")
    parser.add_argument("--trend", help="주간 추이를 볼 매체 이름 (예: 구글DA)")
    parser.add_argument("--trend-from", default="2026-08-01")
    parser.add_argument("--trend-to", default="2026-11-30")
    args = parser.parse_args()

    prod_src = (args.prod_env, "DATABASE_URL") if args.prod_env else prod_source()
    with readonly_conn(*prod_src) as conn:
        prod = load_daily(conn, args.company)
    with readonly_conn(args.dev_env) as conn:
        dev = load_daily(conn, args.company)

    def month_table(df):
        df = df.assign(ym=df["report_date"].dt.strftime("%Y-%m"))
        df = df[(df["ym"] >= args.ym_from) & (df["ym"] <= args.ym_to)]
        return df.groupby(["ym", "campaign_type"])[list(METRICS)].sum()

    p, d = month_table(prod), month_table(dev)
    joined = p.join(d, lsuffix="_p", rsuffix="_d", how="outer").fillna(0)
    ratios = []
    for m in METRICS:
        # 작은 정수(클릭 31회 등)는 반올림 때문에 배율이 흔들린다 → 1,000 이상만 비교
        nonzero = joined[joined[f"{m}_p"] >= 1000]
        ratios += list((nonzero[f"{m}_d"] / nonzero[f"{m}_p"]).round(3))
    distinct = sorted(set(ratios))
    print(f"== 개발 / 운영 대조 {args.ym_from} ~ {args.ym_to}: 월·매체 {len(joined)}칸, 지표 값 {len(ratios)}개")
    print(f"   배율 종류 {len(distinct)}개: {distinct[:10]}{' …' if len(distinct) > 10 else ''}")
    if len(distinct) == 1:
        print(f"   → 개발 DB 는 운영 값의 {distinct[0]}배 일괄 축소 사본입니다.")
    # 건수는 정수로 반올림돼 0.669·0.671 처럼 흔들린다 → ±0.002 밖이면 배율이 바뀐 것
    if not distinct or any(abs(r - DEV_SCALE) > 0.002 for r in distinct):
        print(f"   ⚠ 배율이 _common.DEV_SCALE({DEV_SCALE}) 과 다릅니다. 개발 DB 로 낸 금액 환산이 틀립니다 —"
              " DEV_SCALE 을 고치거나 운영 DB 로 실측하세요.")

    if args.trend:
        one = prod[(prod["campaign_type"] == args.trend)
                   & (prod["report_date"] >= args.trend_from)
                   & (prod["report_date"] <= args.trend_to)].set_index("report_date")
        if one.empty:
            raise SystemExit(f"운영 DB 에 '{args.trend}' 데이터가 없습니다.")
        weekly = one[list(METRICS)].resample("W-MON", label="left", closed="left").sum()
        weekly["ctr%"] = (weekly["clk"] / weekly["imp"] * 100).round(2)
        print(f"\n== 운영 {args.trend} 주간 추이 (주 시작일 = 월요일)")
        cols = ["imp", "clk", "cost", "conv", "rev"]
        weekly[cols] = weekly[cols].round(0)
        print(weekly[["imp", "clk", "ctr%", "cost", "conv", "rev"]].to_string())


if __name__ == "__main__":
    main()
