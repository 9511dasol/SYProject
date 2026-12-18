"""데이터가 분석 알고리즘의 전제를 만족하는지 본다 (T0-1 ~ T0-4). 읽기 전용.

    cd back && uv run python scripts/insight/data_profile.py [--db dev|prod] [--company 1]

- 기업별 기간·행 수, 매체·날짜당 행 수(1이어야 일 단위)
- 매체별 지표 채움 비율(값이 0이 아닌 날의 %)과 광고비 비중
- 매출이 한 달 내내 0인데 전환은 있는 매체·월 (= 매출 미수집 의심)
- 순위 스냅샷 기록 수
"""

from __future__ import annotations

import argparse

from _common import add_db_args, db_source, load_daily, readonly_conn, revenue_media
from sqlalchemy import text


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_db_args(parser)
    args = parser.parse_args()

    with readonly_conn(*db_source(args)) as conn:
        print("== 기업별 범위 (company_id, 행, 시작, 끝, 날짜 수)")
        for row in conn.execute(text(
            "select company_id, count(*), min(report_date), max(report_date), "
            "count(distinct report_date) from marketing_data group by 1 order by 1"
        )):
            print("  ", tuple(row))
        df = load_daily(conn, args.company)
        snap = conn.execute(text(
            "select count(*), count(distinct watch_id), min(stat_date), max(stat_date), "
            "count(distinct stat_date), count(conv_amount) "
            "from keyword_rank_snapshot where company_id = :cid"
        ), {"cid": args.company}).one()

    per_day = df.groupby(["report_date", "campaign_type"]).size().max()
    print(f"\n== 기업 {args.company}: {len(df):,}행, 매체·날짜당 최대 {per_day}행"
          f" ({'일 단위' if per_day == 1 else '중복 있음 — 확인 필요'})")

    print("\n== 매체별 채움 비율 (값이 0이 아닌 날 %) · 광고비 비중 %")
    share = df.groupby("campaign_type")["cost"].sum() / df["cost"].sum() * 100
    fill = df.groupby("campaign_type").agg(
        days=("cost", "size"),
        **{m: (m, lambda s: (s > 0).mean() * 100) for m in ("cost", "imp", "clk", "conv", "rev")},
    )
    fill.insert(1, "광고비 비중", share)
    print(fill.round(1).sort_values("광고비 비중", ascending=False).to_string())

    usual = revenue_media(df)
    print(f"\n== 평소 매출이 잡히는 매체: {sorted(usual)}")
    print("== 매출 미수집 의심 (위 매체 중 한 달 매출 0 · 전환 > 0)")
    df["ym"] = df["report_date"].dt.strftime("%Y-%m")
    mon = df.groupby(["campaign_type", "ym"])[["conv", "rev"]].sum()
    suspect = mon[(mon["rev"] == 0) & (mon["conv"] > 0)].reset_index()
    suspect = suspect[suspect["campaign_type"].isin(usual)]
    if suspect.empty:
        print("  없음")
    for media, grp in suspect.groupby("campaign_type"):
        months = sorted(grp["ym"])
        print(f"  {media}: {len(months)}개월 ({months[0]} ~ {months[-1]})")

    print("\n== 순위 스냅샷 (행, 감시 수, 시작, 끝, 날짜 수, 성과 지표 있는 행)")
    print("  ", tuple(snap))


if __name__ == "__main__":
    main()
