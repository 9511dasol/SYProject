"""가상 수치로 계산식이 닫히는지·탐지가 되는지 확인한다 (DB 불필요).

    cd back && uv run python scripts/insight/synthetic_check.py

1) 기여도 분해 — 예시 5개 매체 + 무작위 1만 건에서 분해 합계 = 실제 증감
2) ROAS 배분·효율 분해 — 합 = 실제 증감
3) 이상 탐지 — 요일 패턴이 있는 가상 계열에 수준 하락을 심고, 규칙별로 며칠 만에 잡는지
   (2026-12-15: 일별 방식은 지속 하락을 놓친다는 것을 이 검사로 발견했다)
4) 순위 허용 오차 자동값 — 안정 키워드 vs 출렁이는 키워드
"""

from __future__ import annotations

import random
import statistics as st

import pandas as pd
from _common import (
    auto_tolerance,
    decompose,
    decompose_media,
    detect_events,
    roas_split,
    won,
    zscores,
    zscores_weekly,
)

PREV = {
    "네이버SA": dict(cost=19_000_000, imp=1_200_000, clk=42_000, conv=820, rev=61_500_000),
    "구글SA": dict(cost=6_500_000, imp=540_000, clk=15_100, conv=265.4, rev=18_600_000),
    "카카오SA": dict(cost=1_200_000, imp=210_000, clk=3_300, conv=41, rev=2_460_000),
    "메타DA": dict(cost=3_000_000, imp=2_400_000, clk=19_000, conv=0, rev=1_900_000),
}
CURR = {
    "네이버SA": dict(cost=18_200_000, imp=980_000, clk=35_300, conv=700, rev=51_100_000),
    "구글SA": dict(cost=6_900_000, imp=560_000, clk=15_900, conv=231.2, rev=16_900_000),
    "메타DA": dict(cost=3_400_000, imp=2_900_000, clk=21_500, conv=0, rev=2_300_000),
    "당근DA": dict(cost=800_000, imp=400_000, clk=3_900, conv=28, rev=1_120_000),
}


def check_decomposition() -> None:
    cells = decompose(PREV, CURR)
    r0 = sum(m["rev"] for m in PREV.values())
    r1 = sum(m["rev"] for m in CURR.values())
    total = sum(v for _, _, v, _ in cells)
    print(f"[분해] 매출 {r0:,.0f} → {r1:,.0f}  실제 {won(r1 - r0)}  분해 합 {won(total)}"
          f"  오차 {abs(total - (r1 - r0)):.6f}")
    for name in sorted({c[0] for c in cells}):
        parts = " · ".join(f"{k} {won(v)}" for n, k, v, _ in cells if n == name)
        print(f"  {name}: {parts}")

    rng = random.Random(7)
    worst = 0.0
    for _ in range(10_000):
        a, b = _random_media(rng), _random_media(rng)
        d = decompose_media(a, b)
        worst = max(worst, abs(sum(d.values()) - (b["rev"] - a["rev"])) / max(a["rev"], b["rev"]))
    print(f"[분해] 무작위 1만 건 최대 상대오차 {worst:.2e}")

    t0, t1, mix, rate = roas_split(PREV, CURR)
    print(f"[ROAS] {t0 * 100:.1f}% → {t1 * 100:.1f}%  증감 {(t1 - t0) * 100:+.2f}%p"
          f" = 배분 {mix * 100:+.2f}%p + 효율 {rate * 100:+.2f}%p"
          f"  오차 {abs((t1 - t0) - mix - rate):.2e}")


def _random_media(rng: random.Random) -> dict[str, float]:
    cost = rng.uniform(1e5, 5e7)
    imp = rng.uniform(1e3, 5e6)
    clk = imp * rng.uniform(0.001, 0.2)
    conv = clk * rng.uniform(0.0005, 0.2)
    return dict(cost=cost, imp=imp, clk=clk, conv=conv, rev=conv * rng.uniform(1e3, 5e5))


# (라벨, z 계산 함수, detect_events 인자)
DETECTION_RULES = [
    ("일별 · 원안 (급변 3.5 또는 |z|≥2 3일)", zscores, dict(sustain_z=2.0, sustain_days=3, spike_z=3.5)),
    ("일별 · 12-15 (2) 채택안 (|z|≥3 5일)", zscores, dict(sustain_z=3.0, sustain_days=5)),
    ("7일 평균 · |z|≥3 3일", zscores_weekly, dict(sustain_z=3.0, sustain_days=3)),
    ("7일 평균 · |z|≥4 3일", zscores_weekly, dict(sustain_z=4.0, sustain_days=3)),
]


def check_detection(noises=(0.08, 0.20), drops=(0.15, 0.28, 0.40), seeds: int = 20) -> None:
    """주말에 줄어드는 가상 계열에 수준 하락을 심고, 규칙별로 며칠 만에 확정되는지 본다.

    지연 = 하락 시작일부터 판정이 확정되는 날(연속 n일째)까지. 시드 여러 개의 중앙값.
    """
    weekly = [1.0, 1.05, 1.05, 1.0, 0.95, 0.6, 0.55]  # 월~일
    n_normal, n_after = 90, 21
    print(f"\n[탐지] 하락을 심은 가상 계열 {seeds}개씩 — 지연 중앙값 / 21일 안에 못 잡은 수 / 하락 전 오탐 수")
    for noise in noises:
        for drop in drops:
            lags: dict[str, list[int | None]] = {label: [] for label, _, _ in DETECTION_RULES}
            false_pos = dict.fromkeys(lags, 0)
            for seed in range(seeds):
                rng = random.Random(seed)
                values = [
                    1000 * weekly[d % 7] * rng.gauss(1, noise) * ((1 - drop) if d >= n_normal else 1)
                    for d in range(n_normal + n_after)
                ]
                series = pd.Series(values, index=pd.date_range("2026-01-05", periods=len(values)))
                change_day = series.index[n_normal]
                for label, z_fn, kw in DETECTION_RULES:
                    events = detect_events(z_fn(series), **kw)
                    false_pos[label] += sum(1 for e in events if e["end"] < change_day)
                    after = [e for e in events if e["end"] >= change_day]
                    lags[label].append(
                        (after[0]["start"] - change_day).days + kw["sustain_days"] - 1 if after else None
                    )
            print(f"  잡음 ±{noise:.0%} · 하락 {drop:.0%}")
            for label, found in lags.items():
                got = sorted(x for x in found if x is not None)
                median = f"{got[len(got) // 2]}일" if got else "—"
                print(f"    {label:34s} {median:>4s} / 못 잡음 {found.count(None):2d} / 오탐 {false_pos[label]}")


def check_tolerance() -> None:
    stable = [2.1, 2.0, 2.2, 2.1, 2.0, 2.1, 2.2, 2.0, 2.1, 2.1, 2.0, 2.2, 2.1, 2.0]
    jumpy = [2.1, 3.4, 2.6, 4.0, 2.2, 3.1, 3.8, 2.4, 2.9, 3.6, 2.0, 3.3, 2.7, 3.9]
    print(f"\n[허용 오차] 안정 키워드 {auto_tolerance(stable):.2f} (중앙 {st.median(stable)})"
          f" / 출렁이는 키워드 {auto_tolerance(jumpy):.2f} (중앙 {st.median(jumpy)}) — 현재 고정 0.5")


if __name__ == "__main__":
    check_decomposition()
    check_detection()
    check_tolerance()
