"""실제 두 달 치로 기여도 분해를 돌린다 (기능 A 원형). 읽기 전용.

    cd back && uv run python scripts/insight/decompose_real.py --prev 2026-09 --curr 2026-10
    cd back && uv run python scripts/insight/decompose_real.py --prev 2025-10 --curr 2026-10 --db prod

출력: 매체 × 요인 기여액, 분해 합계 검증, 유입 / 클릭 가치 두 묶음,
끌어내린 요인 3 · 받쳐 준 요인 2, ROAS 배분·효율 분해.
--db dev 이면 모든 금액을 운영 기준(÷ DEV_SCALE)으로 돌려 출력한다 — 문서에 그대로 옮겨도 된다.
표본 적음 판정만은 개발 DB 의 축소된 건수로 한 것이다(_common.DEV_SCALE 주석).
"""

from __future__ import annotations

import argparse

from _common import (
    CLICK_VALUE,
    DEV_SCALE,
    amount_scale,
    INFLOW,
    add_db_args,
    decompose,
    db_source,
    load_daily,
    monthly,
    readonly_conn,
    revenue_media,
    roas_split,
    won,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_db_args(parser)
    parser.add_argument("--prev", required=True, help="비교 기준 달 YYYY-MM")
    parser.add_argument("--curr", required=True, help="대상 달 YYYY-MM")
    args = parser.parse_args()

    with readonly_conn(*db_source(args)) as conn:
        df = load_daily(conn, args.company)
    prev, curr = monthly(df, args.prev), monthly(df, args.curr)
    if not prev or not curr:
        raise SystemExit(f"데이터가 없는 달이 있습니다: {args.prev}={bool(prev)}, {args.curr}={bool(curr)}")

    k = amount_scale(args)
    r0 = sum(m["rev"] for m in prev.values()) * k
    r1 = sum(m["rev"] for m in curr.values()) * k
    # 분해는 비율의 로그 평균이라 금액에 같은 배수를 곱해도 비중이 그대로다 → 결과에만 곱한다
    cells = [(n, f, v * k, s) for n, f, v, s in decompose(prev, curr, revenue_media(df))]
    total = sum(v for _, _, v, _ in cells)

    print(f"== {args.prev} → {args.curr} 매출 {r0:,.0f} → {r1:,.0f} ({(r1 - r0) / r0 * 100:+.1f}%)")
    print(f"   분해 합 {won(total)} / 실제 {won(r1 - r0)} / 오차 {abs(total - (r1 - r0)):.4f}")
    if k != 1.0:
        print(f"   ※ 개발 DB 를 읽었고, 금액은 모두 운영 기준으로 환산했습니다 (÷ {DEV_SCALE}).")

    print("\n== 매체 × 요인")
    for name in sorted({c[0] for c in cells}):
        mine = [(k, v, s) for n, k, v, s in cells if n == name]
        tag = " [표본 적음]" if mine[0][2] else ""
        print(f"  {name}{tag} 합 {won(sum(v for _, v, _ in mine))} | "
              + " · ".join(f"{k} {won(v)}" for k, v, _ in mine))

    inflow = sum(v for _, k, v, _ in cells if k in INFLOW)
    value = sum(v for _, k, v, _ in cells if k in CLICK_VALUE)
    other = total - inflow - value
    print(f"\n== 두 묶음: 유입 {won(inflow)} · 클릭 가치 {won(value)} · 기타(신규·중단·미수집 등) {won(other)}")

    ranked = [c for c in cells if not c[3]]
    down = sorted((c for c in ranked if c[2] < 0), key=lambda c: c[2])[:3]
    up = sorted((c for c in ranked if c[2] > 0), key=lambda c: -c[2])[:2]
    print("   끌어내린 요인:", ", ".join(f"{n} {k} {won(v)}" for n, k, v, _ in down) or "없음")
    print("   받쳐 준 요인:", ", ".join(f"{n} {k} {won(v)}" for n, k, v, _ in up) or "없음")

    t0, t1, mix, rate = roas_split(prev, curr)
    print(f"\n== ROAS {t0 * 100:.0f}% → {t1 * 100:.0f}% ({(t1 - t0) * 100:+.1f}%p)"
          f" = 배분 {mix * 100:+.1f}%p + 효율 {rate * 100:+.1f}%p")


if __name__ == "__main__":
    main()
