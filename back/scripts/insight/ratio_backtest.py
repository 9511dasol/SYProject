"""비율 지표(CTR·전환율·ROAS) 이상 탐지 소급 검증 (B9). 읽기 전용.

    cd back && uv run python scripts/insight/ratio_backtest.py [--db dev|prod] [--company 1]
    cd back && uv run python scripts/insight/ratio_backtest.py --synthetic     # DB 불필요

광고비·클릭·매출(합산 지표)과 같은 판정 규칙(7일 · |z|≥3 3일, D8 제안)을 비율 지표에 걸면
사건이 월 몇 건 나오는지 센다. 결과로 B9 — "비율 지표를 이상 탐지 대상에 넣을까" — 를 정한다.

비율은 합산 지표와 계산이 다르다.
- 하루 비율의 평균이 아니라 **7일 합계의 비율**(클릭 합 / 노출 합)을 쓴다. 노출이 적은 날의
  0%·100% 같은 값이 평균을 흔들지 않고, 기획 4-2 "못 미치면 7일 합산으로 계산"과 같다.
- 7일 창이 요일을 한 바퀴 돌므로 요일 보정은 하지 않는다.
- 7일 합계가 최소 조건(기획 4-2: 일 노출 1,000 · 일 클릭 30 → 7일이면 7,000 · 210)에
  못 미치는 창은 판정하지 않는다.
- ROAS 는 매출을 모으기 시작한 날 이후만 본다(그 전은 매출 0이라 ROAS 0%가 된다).

수용 기준(D8 제안)은 "계정 전체 알림 월 2건 이하"다. 광고비·클릭·매출 3종이 이미 월 약
1.1건(anomaly_backtest)이므로, 비율 3종을 더하려면 계정 전체 비율 사건이 월 0.9건 이하여야 한다.
"""

from __future__ import annotations

import argparse
import random
import statistics as st

import pandas as pd
from _common import (
    MAD_FLOOR_RATIO,
    WINDOW_DAYS,
    add_db_args,
    detect_events,
    env_path,
    load_daily,
    readonly_conn,
)

SMOOTH_DAYS = 7
SUSTAIN = dict(sustain_z=3.0, sustain_days=3)  # D8 제안값 — 합산 지표와 같다
MAJOR_SHARE = 0.10
EXISTING_ACCOUNT_EVENTS_PER_MONTH = 1.1  # 광고비·클릭·매출 3종 (2026-12-15 (5) 실측)
ACCOUNT_ALERT_BUDGET = 2.0  # D8 제안 수용 기준

# 지표 → (분자, 분모, 최소 조건을 볼 열, 7일 최소값)
RATIOS = {
    "ctr": ("clk", "imp", "imp", 7 * 1000),
    "cvr": ("conv", "clk", "clk", 7 * 30),
    "roas": ("rev", "cost", "clk", 7 * 30),
}


def zscores_ratio(num: pd.Series, den: pd.Series, gate: pd.Series, min_gate: float) -> pd.Series:
    """7일 합계 비율의 z — 최근 7일을, 그 7일과 겹치지 않는 직전 56일 안의 7일 창들과 비교한다.

    날짜 인덱스(일 단위, 빠진 날은 0)인 세 계열을 받는다. z 가 붙는 날짜는 최근 창의 마지막 날.
    """
    n, d, g = (s.to_numpy(dtype=float) for s in (num, den, gate))
    dates = num.index

    def pooled(lo: int, hi: int) -> float | None:  # [lo, hi)
        if g[lo:hi].sum() < min_gate or d[lo:hi].sum() <= 0:
            return None
        return n[lo:hi].sum() / d[lo:hi].sum()

    out = {}
    for i in range(WINDOW_DAYS + SMOOTH_DAYS - 1, len(n)):
        start = i - SMOOTH_DAYS + 1
        recent = pooled(start, i + 1)
        if recent is None:
            continue
        base = [
            r
            for j in range(start - WINDOW_DAYS, start - SMOOTH_DAYS + 1)
            if (r := pooled(j, j + SMOOTH_DAYS)) is not None
        ]
        if len(base) < (WINDOW_DAYS - SMOOTH_DAYS + 1) // 2:
            continue
        med = st.median(base)
        mad = max(st.median(abs(x - med) for x in base), MAD_FLOOR_RATIO * abs(med))
        if mad <= 0:
            continue
        out[dates[i]] = 0.6745 * (recent - med) / mad
    return pd.Series(out, dtype=float)


def _daily_frame(df: pd.DataFrame) -> pd.DataFrame:
    """날짜별 합계, 빠진 날은 0."""
    total = df.groupby("report_date")[["imp", "clk", "cost", "conv", "rev"]].sum()
    full = pd.date_range(total.index.min(), total.index.max())
    return total.reindex(full, fill_value=0.0)


def _ratio_z(frame: pd.DataFrame, metric: str) -> pd.Series:
    num, den, gate, min_gate = RATIOS[metric]
    if metric == "roas":
        collected = frame.index[frame["rev"] > 0]
        if len(collected) == 0:
            return pd.Series(dtype=float)
        frame = frame.loc[collected[0] :]
    return zscores_ratio(frame[num], frame[den], frame[gate], min_gate)


# ── 실데이터 ─────────────────────────────────────────────────────────────────


def backtest(args) -> None:
    with readonly_conn(env_path(args)) as conn:
        df = load_daily(conn, args.company)

    share = df.groupby("campaign_type")["cost"].sum() / df["cost"].sum()
    major = share[share >= MAJOR_SHARE].index.tolist()
    frames = {"전체": _daily_frame(df)}
    for media in major:
        frames[media] = _daily_frame(df[df["campaign_type"] == media])

    span_days = (frames["전체"].index.max() - frames["전체"].index.min()).days - (WINDOW_DAYS + SMOOTH_DAYS)
    months = span_days / 30.4
    print(f"== 소급 {months:.1f}개월 · 주요 매체 {major} · 규칙 7일 합계 비율 |z|≥3 3일")
    print(f"{'대상':10s} {'지표':5s} {'판정일':>6s} {'사건':>5s} {'월당':>6s}")

    rows = []
    account_per_month = 0.0
    for who, frame in frames.items():
        for metric in RATIOS:
            z = _ratio_z(frame, metric)
            events = detect_events(z, **SUSTAIN)
            per_month = len(events) / months if months > 0 else 0.0
            if who == "전체":
                account_per_month += per_month
            print(f"{who:10s} {metric:5s} {len(z):6d} {len(events):5d} {per_month:6.2f}")
            rows += [(e["start"].date(), e["end"].date(), who, metric, e["mean_z"]) for e in events]

    total = EXISTING_ACCOUNT_EVENTS_PER_MONTH + account_per_month
    verdict = "통과" if total <= ACCOUNT_ALERT_BUDGET else "초과"
    print(
        f"\n== 계정 전체 알림: 기존 3종 약 {EXISTING_ACCOUNT_EVENTS_PER_MONTH} + 비율 3종 {account_per_month:.2f}"
        f" = 월 {total:.2f}건 → D8 제안 기준(월 {ACCOUNT_ALERT_BUDGET}건 이하) {verdict}"
    )
    print(f"\n== 사건 최근 {args.recent}건 (시작일, 마지막 판정일, 대상, 지표, 평균 z) — 담당자와 대조할 것")
    for row in sorted(rows, reverse=True)[: args.recent]:
        print("  ", row)


# ── 가상 계열 ────────────────────────────────────────────────────────────────


def synthetic(seeds: int = 20) -> None:
    """CTR 이 n_normal 일째부터 떨어지는 가상 계정 — 노출 규모별로 며칠 만에 잡는지.

    클릭 = 노출 × CTR 에 포아송 잡음. 노출이 적을수록 하루 CTR 이 크게 흔들린다.
    """
    weekly = [1.0, 1.05, 1.05, 1.0, 0.95, 0.6, 0.55]
    n_normal, n_after = 120, 21
    print(f"[가상] CTR 2% 계정, 하락 시작 {n_normal}일째 — 지연 중앙값 / 21일 안에 못 잡은 수 / 하락 전 헛판정 수 (계열 {seeds}개)")
    for daily_imp in (20_000, 3_000):
        for drop in (0.0, 0.15, 0.30):
            lags, misses, false_pos = [], 0, 0
            for seed in range(seeds):
                rng = random.Random(seed)
                dates = pd.date_range("2026-01-05", periods=n_normal + n_after)
                imp = [daily_imp * weekly[k % 7] * rng.gauss(1, 0.1) for k in range(len(dates))]
                ctr = [0.02 * ((1 - drop) if k >= n_normal else 1) for k in range(len(dates))]
                clk = [_poisson(rng, i * c) for i, c in zip(imp, ctr)]
                imp_s, clk_s = pd.Series(imp, index=dates), pd.Series(clk, index=dates, dtype=float)
                z = zscores_ratio(clk_s, imp_s, imp_s, RATIOS["ctr"][3])
                events = detect_events(z, **SUSTAIN)
                change = dates[n_normal]
                false_pos += sum(1 for e in events if e["end"] < change)
                after = [e for e in events if e["end"] >= change and e["mean_z"] < 0]
                if after:
                    lags.append((after[0]["start"] - change).days + SUSTAIN["sustain_days"] - 1)
                else:
                    misses += 1
            if drop == 0:
                # 변화가 없으니 "잡은 하락"은 전부 헛판정이다 — 141일 전 구간에서 센다
                print(f"  일 노출 {daily_imp:>6,} · 변화 없음  헛판정 {false_pos + len(lags)}건 (전 구간)")
                continue
            lags.sort()
            median = f"{lags[len(lags) // 2]}일" if lags else "—"
            print(
                f"  일 노출 {daily_imp:>6,} · {drop:.0%} 하락   지연 {median:>4s} / 못 잡음 {misses:2d} / 헛판정 {false_pos}"
            )


def _poisson(rng: random.Random, lam: float) -> int:
    """정규 근사 포아송 — 표준 라이브러리만으로 (λ 가 수십 이상이라 충분하다)."""
    return max(0, round(rng.gauss(lam, lam**0.5)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_db_args(parser)
    parser.add_argument("--recent", type=int, default=10, help="사건을 최근 몇 건 보여 줄지")
    parser.add_argument("--synthetic", action="store_true", help="DB 없이 가상 계열로만 확인")
    args = parser.parse_args()
    if args.synthetic:
        synthetic()
    else:
        backtest(args)


if __name__ == "__main__":
    main()
