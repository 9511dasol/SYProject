"""평소 범위와 지속 이탈 판정 (기능 B · B1) — DB를 모르는 순수 함수.

지표 하나의 일별 계열을 받아 "이 계정의 평소 범위"를 만들고, 벗어난 사건과
**언제부터 벗어났는지**를 찾는다.

    1) 요일 지수 = 그 요일의 중앙값 / 전체 중앙값        (주말에 줄어드는 계정 보정)
    2) 요일 보정값 = 값 / 요일 지수
    3) 기준 = 보정값의 중앙값, 흩어짐 = MAD (하한: 기준의 2%)
    4) z = 0.6745 × (보정값 − 기준) / 흩어짐

평균·표준편차 대신 중앙값·MAD를 쓰는 이유: 하루 튄 값이 기준 자체를 끌고 가지 않게.

판정은 **7일 평균 방식**이다(2026-12-15 (5)). 하루 값을 직전 56일과 비교하는 일별 방식은
수준이 내려앉으면 내려앉은 값이 곧바로 기준선에 섞여 점수가 스스로 약해져, 지속 하락을
놓친다(가상 하락 15%를 20개 계열 모두 놓침). 그래서
- 최근 7일 평균(요일 보정)을, 그 7일과 겹치지 않는 직전 56일의 7일 평균 분포와 비교하고
- |z| ≥ 3 이 같은 방향으로 3일 이어지면 사건으로 본다.
일별 z(`daily_z`)는 차트에 점을 찍는 용도로만 쓴다.

원형과 다른 점 하나 — 평균 내기 전에 하루 값을 일별 |z| 6 상당에서 자른다. 자르지
않으면 하루 튄 날(평소의 5배) 하나가 7일 평균을 일주일 내내 끌어올려 "지속 이탈"로
판정된다. 하루 급변은 경고하지 않고 점으로만 보인다는 원칙(기획 (2) 3-3)과 어긋난다.
진짜 수준 변화는 날마다 6 안쪽으로 쌓이므로 거의 그대로 잡힌다 — 3.5로 자르면 40% 하락
확정이 최대 4일 → 7일로 늦어져(가상 계열 20개), 6으로 두었다(최대 5일).

판정 임계값(3 · 3일)은 D8 확정값이다(2026-12-16 — 실데이터 33개월 소급에서 계정 전체 월 1.58건,
scripts/insight/product_backtest.py). 인자로 바꿀 수 있게 두었다.

기획: docs/분석알고리즘-개발기획-누적.md 4-2, (2) 3, (5). 원형: back/scripts/insight/_common.py
"""

from __future__ import annotations

import statistics as st
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

WINDOW_DAYS = 56  # 기준선 길이 (8주)
SMOOTH_DAYS = 7  # 판정용 평균 길이
MIN_RECORD_DAYS = (
    WINDOW_DAYS // 2
)  # 기준선 56일 중 값이 있는 날이 이보다 적으면 "기록 부족"
# 흩어짐(MAD) 하한 — 기준값의 이 비율. 일 예산 한도에 붙어 광고비가 거의 일정한 매체는
# MAD 가 0에 가까워 z 가 수십억으로 튄다(2026-12-15 네이버BS 광고비 실사례).
MAD_FLOOR_RATIO = 0.02
Z_SCALE = 0.6745  # MAD 를 표준편차 단위로 맞추는 상수

# D8 확정값 (2026-12-16) — 바꾸려면 product_backtest.py 로 월 사건 수를 다시 확인한다
SUSTAIN_Z = 3.0
SUSTAIN_DAYS = 3
# 7일 평균에 넣기 전 하루 값을 자르는 일별 |z|. 낮추면 하루 튄 날에 더 둔해지지만 큰 하락의
# 확정도 늦어진다 (3.5: 40% 하락 최대 7일 · 6: 최대 5일 — 잡음 ±8% 가상 계열 20개)
SPIKE_CLIP_Z = 6.0
# 일별 차트의 평소 범위 띠·점 — 하루 값의 |z| 가 이보다 크면 띠 밖(점). 기획 원안의 "하루 급변"
# 기준과 같은 값이다. 경고는 하지 않고 점으로만 보인다(사건 판정은 7일 평균 z).
DAILY_MARK_Z = 3.5
EVENT_GAP_DAYS = 7  # 같은 방향 판정이 이 안에 이어지면 한 사건
# 변화 시작일을 찾을 때 판정 첫날보다 이만큼 앞까지 본다 (7일 평균이 늦게 반응하는 만큼)
START_LOOKBACK_DAYS = SMOOTH_DAYS + 7


Series = Sequence[tuple[date, float]]


def fill_daily(series: Series) -> list[tuple[date, float]]:
    """날짜순으로 정렬하고 빠진 날을 0으로 채운다 — 광고 데이터에서 행이 없는 날은 집행 0이다.

    같은 날이 여러 번 오면 더한다(매체 합계 계열을 만들 때).
    """
    if not series:
        return []
    sums: dict[date, float] = {}
    for d, v in series:
        sums[d] = sums.get(d, 0.0) + float(v)
    first, last = min(sums), max(sums)
    return [
        (first + timedelta(days=i), sums.get(first + timedelta(days=i), 0.0))
        for i in range((last - first).days + 1)
    ]


# ── 순위 알림 허용 오차 자동값 (B7) ──────────────────────────────────────────

AUTO_TOLERANCE_K = 2.0  # MAD 표준편차 환산값의 몇 배까지를 평소 흔들림으로 볼지
AUTO_TOLERANCE_MIN = (
    0.3  # 안정적인 키워드도 이보다 좁히지 않는다 — 소수점 흔들림까지 이탈로 세지 않게
)
AUTO_TOLERANCE_MAX = (
    2.0  # 출렁이는 키워드도 이보다 넓히지 않는다 — 진짜 하락을 덮지 않게
)


def auto_tolerance(ranks: Sequence[float]) -> float:
    """순위 알림 허용 오차 자동값 = 2 × 1.4826 × MAD(최근 평균 순위), 0.3 ~ 2.0 (기획 4-4).

    가상 수치: 안정적인 키워드 0.30, 출렁이는 키워드 1.78 (현재는 둘 다 고정 0.5).
    MAD 라 하락이 시작된 며칠이 섞여도 값이 크게 부풀지 않는다.
    """
    med = st.median(ranks)
    spread = 1.4826 * st.median(abs(r - med) for r in ranks)
    return min(AUTO_TOLERANCE_MAX, max(AUTO_TOLERANCE_MIN, AUTO_TOLERANCE_K * spread))


# ── 기준선 ────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Baseline:
    """한 구간(보통 직전 56일)으로 만든 평소 수준."""

    weekday_index: tuple[float, ...]  # 월(0) ~ 일(6)
    median: float  # 요일 보정값의 중앙값
    mad: float  # 흩어짐 (하한 적용 후)

    def adjusted(self, value: float, weekday: int) -> float:
        return value / self.weekday_index[weekday]

    def z(self, value: float, weekday: int) -> float:
        return Z_SCALE * (self.adjusted(value, weekday) - self.median) / self.mad

    def usual_range(self, weekday: int, z: float = SUSTAIN_Z) -> tuple[float, float]:
        """그 요일의 평소 범위(차트 띠) — |z| 가 z 이하인 값의 구간. 하한은 0."""
        half = z * self.mad / Z_SCALE
        idx = self.weekday_index[weekday]
        return max(0.0, (self.median - half) * idx), (self.median + half) * idx


def _weekday_index(history: Sequence[tuple[int, float]]) -> dict[int, float] | None:
    overall = st.median(v for _, v in history)
    if overall <= 0:
        return None
    index = {}
    for w in range(7):
        same = [v for ww, v in history if ww == w]
        ratio = st.median(same) / overall if same else 1.0
        # 그 요일이 늘 0이면(주말 미집행) 나눌 수 없다 — 보정하지 않는다
        index[w] = ratio if ratio > 0 else 1.0
    return index


def build_baseline(history: Series) -> Baseline | None:
    """일별 값으로 기준선을 만든다. 값이 있는 날이 MIN_RECORD_DAYS 미만이면 None(기록 부족)."""
    pairs = [(d.weekday(), float(v)) for d, v in history]
    if sum(1 for _, v in pairs if v > 0) < MIN_RECORD_DAYS:
        return None
    index = _weekday_index(pairs)
    if index is None:
        return None
    adjusted = [v / index[w] for w, v in pairs]
    med = st.median(adjusted)
    mad = max(st.median(abs(x - med) for x in adjusted), MAD_FLOOR_RATIO * abs(med))
    if mad <= 0:
        return None
    return Baseline(
        weekday_index=tuple(index[w] for w in range(7)), median=med, mad=mad
    )


# ── 점수 ─────────────────────────────────────────────────────────────────────


def daily_z(series: Series, window: int = WINDOW_DAYS) -> list[tuple[date, float]]:
    """날짜별 일별 z — 그날 값을 직전 window 일과 비교. **차트 점 표시용**(판정에 쓰지 않는다)."""
    days = fill_daily(series)
    out = []
    for i in range(window, len(days)):
        base = build_baseline(days[i - window : i])
        if base is not None:
            d, v = days[i]
            out.append((d, base.z(v, d.weekday())))
    return out


def _clipper(adjusted: Sequence[float]):
    """요일 보정값을 일별 평소 범위(중앙값 ± SPIKE_CLIP_Z 표준편차 상당)로 자르는 함수."""
    med = st.median(adjusted)
    mad = max(st.median(abs(x - med) for x in adjusted), MAD_FLOOR_RATIO * abs(med))
    half = SPIKE_CLIP_Z * mad / Z_SCALE
    return lambda x: min(max(x, med - half), med + half)


def weekly_z(
    series: Series, window: int = WINDOW_DAYS, smooth: int = SMOOTH_DAYS
) -> list[tuple[date, float]]:
    """날짜별 7일 평균 z — 판정용. z 가 붙는 날짜는 최근 7일 창의 마지막 날이다.

    최근 창과 기준선 창을 겹치지 않게 둔다 → 내려앉은 값이 기준선을 끌고 가지 않는다.
    7일 평균이라 하루 잡음이 줄고, 요일 효과도 한 바퀴씩 상쇄된다.
    """
    days = fill_daily(series)
    out = []
    for i in range(window + smooth - 1, len(days)):
        lo, hi = i - smooth + 1 - window, i - smooth + 1
        hist = days[lo:hi]
        pairs = [(d.weekday(), v) for d, v in hist]
        if sum(1 for _, v in pairs if v > 0) < window // 2:
            continue
        index = _weekday_index(pairs)
        if index is None:
            continue
        adjusted = [v / index[w] for w, v in pairs]
        clip = _clipper(adjusted)
        adjusted = [clip(x) for x in adjusted]
        means = [
            sum(adjusted[j : j + smooth]) / smooth
            for j in range(len(adjusted) - smooth + 1)
        ]
        med = st.median(means)
        mad = max(st.median(abs(x - med) for x in means), MAD_FLOOR_RATIO * abs(med))
        if mad <= 0:
            continue
        recent = [clip(v / index[d.weekday()]) for d, v in days[hi : i + 1]]
        out.append((days[i][0], Z_SCALE * (sum(recent) / smooth - med) / mad))
    return out


# ── 사건 ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Event:
    """평소 범위를 벗어난 사건 하나."""

    start: date  # 수준이 바뀐 날(추정) — 화면의 "언제부터"
    detected: date  # 판정이 확정된 날 (연속 sustain_days 일째)
    end: date  # 마지막으로 판정된 날
    direction: int  # +1 상승 · -1 하락
    mean_z: float  # 판정된 날들의 평균 z


def _step_start(days: Sequence[tuple[date, float]], lo: int, hi: int, end: int) -> int:
    """days[lo:end] 를 앞뒤 두 수준으로 나눌 때 오차가 가장 작은 경계 k (lo < k ≤ hi)."""
    best_k, best_sse = hi, float("inf")
    for k in range(lo + 1, hi + 1):
        a, b = days[lo:k], days[k:end]
        if not a or not b:
            continue
        ma = sum(v for _, v in a) / len(a)
        mb = sum(v for _, v in b) / len(b)
        sse = sum((v - ma) ** 2 for _, v in a) + sum((v - mb) ** 2 for _, v in b)
        if sse < best_sse:
            best_k, best_sse = k, sse
    return best_k


def detect_events(
    series: Series,
    *,
    sustain_z: float = SUSTAIN_Z,
    sustain_days: int = SUSTAIN_DAYS,
    gap_days: int = EVENT_GAP_DAYS,
    window: int = WINDOW_DAYS,
    smooth: int = SMOOTH_DAYS,
) -> list[Event]:
    """일별 계열에서 지속 이탈 사건을 찾는다 (오래된 순).

    - 7일 평균 z 가 같은 방향으로 |z| ≥ sustain_z 를 sustain_days 일 이어가면 판정한다.
    - 같은 방향 판정이 gap_days 안에 이어지면 한 사건으로 묶는다. 방향이 다르면 따로 센다.
    - 시작일은 판정 첫날이 아니라 **수준이 바뀐 날**로 추정한다. 7일 평균은 변화 뒤 며칠이
      지나야 임계값을 넘으므로, 판정 첫날 앞 START_LOOKBACK_DAYS 일 안에서 요일 보정값이
      계단처럼 바뀐 날을 찾는다.
    """
    days = fill_daily(series)
    zs = weekly_z(days, window=window, smooth=smooth)
    position = {d: i for i, (d, _) in enumerate(days)}
    groups = _group_runs(zs, sustain_z, sustain_days, gap_days)

    # 변화 시작일 추정 — 요일 보정값의 계단
    events = []
    for g in groups:
        first = position[g["run_first"]]
        base_end = first - smooth + 1  # 판정 첫날의 기준선 창 끝(배타)
        base = build_baseline(days[max(0, base_end - window) : base_end])
        if base is not None:
            adjusted = [(d, base.adjusted(v, d.weekday())) for d, v in days]
        else:
            adjusted = list(days)
        events.append(_event(g, adjusted, first, position[g["end"]] + 1))
    return events


def _event(
    g: dict, values: Sequence[tuple[date, float]], first: int, end: int
) -> Event:
    """묶인 판정 하나를 사건으로 — 시작일은 판정 첫날 앞 START_LOOKBACK_DAYS 일 안의 계단."""
    lo = max(0, first - START_LOOKBACK_DAYS)
    return Event(
        start=values[_step_start(values, lo, first, end)][0],
        detected=g["detected"],
        end=g["end"],
        direction=g["direction"],
        mean_z=round(sum(g["zs"]) / len(g["zs"]), 1),
    )


def _group_runs(
    zs: Sequence[tuple[date, float]], sustain_z: float, sustain_days: int, gap_days: int
) -> list[dict]:
    """z 계열에서 연속 판정을 찾아 사건 단위로 묶는다 (합산·비율 지표 공통)."""
    # 1) 연속 판정 → (방향, 연속 첫날, 확정일, 이 날의 z)
    flagged: list[tuple[int, date, date, float]] = []
    run_dir, run_len, run_start = 0, 0, None
    for d, z in zs:
        direction = 1 if z >= sustain_z else -1 if z <= -sustain_z else 0
        if direction and direction == run_dir:
            run_len += 1
        else:
            run_dir, run_len, run_start = direction, (1 if direction else 0), d
        if run_len >= sustain_days:
            flagged.append((direction, run_start, d, z))

    # 2) 사건으로 묶기
    groups: list[dict] = []
    for direction, run_first, day, z in flagged:
        last = groups[-1] if groups else None
        if (
            last
            and last["direction"] == direction
            and (run_first - last["end"]).days <= gap_days
        ):
            last["end"] = day
            last["zs"].append(z)
        else:
            groups.append(
                {
                    "direction": direction,
                    "run_first": run_first,
                    "detected": day,
                    "end": day,
                    "zs": [z],
                }
            )

    return groups


# ── 비율 지표 (B9) ───────────────────────────────────────────────────────────

# 비율 하나를 판정할 7일 창의 최소 분모 규모 — 기획 4-2 "일 노출 1,000 · 일 클릭 30에 못 미치면
# 7일 합산" 을 7일로 늘린 값. 이보다 작은 창은 판정하지 않는다(전환 몇 건에 비율이 널뛴다).
RATIO_MIN_GATE_7D = 7 * 30

RatioSeries = Sequence[
    tuple[date, float, float, float]
]  # (날짜, 분자, 분모, 최소 조건을 볼 값)


def _fill_ratio(series: RatioSeries) -> list[tuple[date, float, float, float]]:
    """첫 기록일부터 마지막 기록일까지 하루도 빠짐없이 — 빈 날은 0 (같은 날짜는 더한다)."""
    if not series:
        return []
    by_day: dict[date, list[float]] = {}
    for d, n, den, g in series:
        acc = by_day.setdefault(d, [0.0, 0.0, 0.0])
        acc[0] += n
        acc[1] += den
        acc[2] += g
    first, last = min(by_day), max(by_day)
    out = []
    for k in range((last - first).days + 1):
        d = first + timedelta(days=k)
        n, den, g = by_day.get(d, (0.0, 0.0, 0.0))
        out.append((d, n, den, g))
    return out


def ratio_weekly_z(
    series: RatioSeries,
    *,
    min_gate: float = RATIO_MIN_GATE_7D,
    window: int = WINDOW_DAYS,
    smooth: int = SMOOTH_DAYS,
) -> list[tuple[date, float]]:
    """비율 지표의 7일 z — **7일 합계의 비율**(분자 합 / 분모 합)을 직전 56일 안 7일 창들과 비교.

    하루 비율의 평균이 아니라 합계의 비율이라, 클릭 몇 번인 날의 0%·100% 가 평균을 흔들지
    않는다. 7일 창이 요일을 한 바퀴 돌므로 요일 보정은 하지 않는다. 분모 규모(gate 합)가
    min_gate 에 못 미치는 창은 판정하지도, 기준선에 넣지도 않는다.
    원형: scripts/insight/ratio_backtest.py (실데이터 32.7개월 — 2026-12-16)
    """
    days = _fill_ratio(series)
    n = [x[1] for x in days]
    d = [x[2] for x in days]
    g = [x[3] for x in days]

    def pooled(lo: int, hi: int) -> float | None:
        den = sum(d[lo:hi])
        if sum(g[lo:hi]) < min_gate or den <= 0:
            return None
        return sum(n[lo:hi]) / den

    out = []
    for i in range(window + smooth - 1, len(days)):
        start = i - smooth + 1
        recent = pooled(start, i + 1)
        if recent is None:
            continue
        base = [
            r
            for j in range(start - window, start - smooth + 1)
            if (r := pooled(j, j + smooth)) is not None
        ]
        if len(base) < (window - smooth + 1) // 2:
            continue
        med = st.median(base)
        mad = max(st.median(abs(x - med) for x in base), MAD_FLOOR_RATIO * abs(med))
        if mad <= 0:
            continue
        out.append((days[i][0], Z_SCALE * (recent - med) / mad))
    return out


def detect_ratio_events(
    series: RatioSeries,
    *,
    min_gate: float = RATIO_MIN_GATE_7D,
    sustain_z: float = SUSTAIN_Z,
    sustain_days: int = SUSTAIN_DAYS,
    gap_days: int = EVENT_GAP_DAYS,
    window: int = WINDOW_DAYS,
    smooth: int = SMOOTH_DAYS,
) -> list[Event]:
    """비율 지표의 지속 이탈 사건 — 판정 규칙(|z|≥3 3일, 7일 안 묶기)은 합산 지표와 같다.

    시작일은 하루 비율의 계단으로 찾는다. 분모가 0인 날은 앞날 비율을 이어 쓴다.
    """
    days = _fill_ratio(series)
    zs = ratio_weekly_z(days, min_gate=min_gate, window=window, smooth=smooth)
    position = {x[0]: i for i, x in enumerate(days)}
    rates: list[tuple[date, float]] = []
    last = 0.0
    for day, num, den, _ in days:
        if den > 0:
            last = num / den
        rates.append((day, last))
    return [
        _event(g, rates, position[g["run_first"]], position[g["end"]] + 1)
        for g in _group_runs(zs, sustain_z, sustain_days, gap_days)
    ]
