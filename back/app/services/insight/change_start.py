"""요인의 변화 시작일 찾기 (A13) — DB를 모르는 순수 함수.

기여도 분해가 "구글DA 클릭률이 매출을 -4.9억 끌어내렸다"까지 알려 주면, 담당자는
다음으로 "언제부터?"를 묻는다. 그 날짜만 있으면 매체 변경 내역에서 그날 전후만 찾아
보면 된다(실사례: 구글DA 클릭률 2026-09-28 하루 사이 4% → 0.8%).

방법 — 한 번의 계단 변화(단일 변화점):
- 두 달 치 일별 비율(예: 클릭/노출)을 "앞 구간 / 뒤 구간" 두 수준으로 나눴을 때 가중
  제곱 오차가 가장 작아지는 날을 고른다. 구간 수준은 일별 비율의 평균이 아니라
  **합계의 비율**(Σ클릭/Σ노출)이다 — 노출이 적은 날 하루가 수준을 흔들지 않게.
- 다음 셋을 모두 만족할 때만 날짜를 낸다. 아니면 None(서서히 변했거나 들쭉날쭉함).
  · 나눈 덕분에 오차가 MIN_EXPLAINED 이상 줄었다 — 계단이 실제로 있다
  · 계단이 직선 추세보다 확실히 잘 맞는다(STEP_VS_TREND) — 서서히 식은 변화는 계단 하나로도
    오차가 크게 줄어서, 이 비교가 없으면 가운데 아무 날이나 "이날부터"가 된다
  · 앞뒤 수준 차이가 MIN_LOG_CHANGE 이상이다 — 눈에 띄는 변화다
  · 변화 방향이 분해 기여액의 부호와 같다 — 다른 변화를 짚지 않는다

원인은 단정하지 않는다. 이 날짜는 "확인해 볼 곳"이다.

일별 시계열 준비(행 없는 날 0 채우기·집행 요일 판정 — _zero_fill/_active_weekdays)도 여기 있다.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from app.services.insight.decomposition import Factor

MIN_SEGMENT_DAYS = 3
MIN_EXPLAINED = 0.3  # 오차가 30% 이상 줄어야 계단으로 본다
MIN_LOG_CHANGE = math.log(1.1)  # 앞뒤 수준이 10% 이상 달라야 한다
STEP_VS_TREND = 0.5  # 계단의 오차가 직선 추세 오차의 절반 이하여야 한다


@dataclass(frozen=True, slots=True)
class DailyMetrics:
    day: date
    cost: float = 0.0
    imp: float = 0.0
    clk: float = 0.0
    conv: float = 0.0
    rev: float = 0.0


@dataclass(frozen=True, slots=True)
class ChangeStart:
    day: date  # 뒤 구간의 첫날 — "이날부터"
    before: float  # 앞 구간 수준 (요인 단위: 비율·원 등)
    after: float  # 뒤 구간 수준


# 요인 → (분자, 분모). 분모가 None 이면 일별 값 그대로(광고비).
_RATIO: dict[Factor, tuple[str, str | None]] = {
    Factor.BUDGET: ("cost", None),
    Factor.IMP_PER_COST: ("imp", "cost"),
    Factor.CTR: ("clk", "imp"),
    Factor.CVR: ("conv", "clk"),
    Factor.AOV: ("rev", "conv"),
    Factor.REV_PER_CLICK: ("rev", "clk"),
    Factor.ROAS: ("rev", "cost"),
    Factor.CONV_PER_COST: ("conv", "cost"),
}

DETECTABLE_FACTORS = frozenset(_RATIO)


def _level(points: Sequence[tuple[float, float]]) -> float | None:
    den = sum(w for _, w in points)
    return sum(n for n, _ in points) / den if den > 0 else None


def _sse(points: Sequence[tuple[float, float]], level: float) -> float:
    # 일별 비율 r = n/w 의 가중 제곱 오차 Σ w·(r − level)²
    return sum(w * (n / w - level) ** 2 for n, w in points)


def _trend_sse(points: Sequence[tuple[float, float]]) -> float:
    """일별 비율을 날짜 순번에 대한 가중 직선으로 맞췄을 때의 오차."""
    ws = [w for _, w in points]
    rs = [n / w for n, w in points]
    xs = range(len(points))
    sw = sum(ws)
    mx = sum(w * x for w, x in zip(ws, xs)) / sw
    my = sum(w * r for w, r in zip(ws, rs)) / sw
    sxx = sum(w * (x - mx) ** 2 for w, x in zip(ws, xs))
    slope = (
        sum(w * (x - mx) * (r - my) for w, x, r in zip(ws, xs, rs)) / sxx
        if sxx
        else 0.0
    )
    return sum(w * (r - (my + slope * (x - mx))) ** 2 for w, x, r in zip(ws, xs, rs))


def find_change_start(
    days: Sequence[DailyMetrics], factor: Factor, direction: float
) -> ChangeStart | None:
    """factor 의 일별 값에서 계단 변화가 시작된 날을 찾는다. 없으면 None.

    days: 비교 기준 달 첫날 ~ 대상 달 마지막 날의 일별 합계(날짜순). 집행이 없던 날은 0으로
    채워 넘겨야 한다 — 빠진 날은 그냥 건너뛰므로, 광고를 멈춘 며칠이 "변화"로 보이지 않는다.
    direction: 분해 기여액 — 부호가 같은 변화만 인정한다(음수면 하락).
    """
    if factor not in _RATIO or direction == 0:
        return None
    num_key, den_key = _RATIO[factor]
    points: list[tuple[date, float, float]] = []
    for d in sorted(days, key=lambda x: x.day):
        n = getattr(d, num_key)
        w = 1.0 if den_key is None else getattr(d, den_key)
        if w > 0 and n >= 0:
            points.append((d.day, n, w))
    if len(points) < 2 * MIN_SEGMENT_DAYS:
        return None

    nw = [(n, w) for _, n, w in points]
    whole = _level(nw)
    if not whole:
        return None
    sse0 = _sse(nw, whole)
    if sse0 <= 0:
        return None

    best: tuple[float, int, float, float] | None = None
    for k in range(MIN_SEGMENT_DAYS, len(nw) - MIN_SEGMENT_DAYS + 1):
        a, b = _level(nw[:k]), _level(nw[k:])
        if den_key is None:
            if a is None or b is None:  # 일 광고비 0 은 유효한 수준이다 — 광고를 멈춘 구간
                continue
        elif not a or not b:  # 비율이 0 인 구간은 수집 누락·전환 끊김이지 "단가 변화"가 아니다
            continue
        sse = _sse(nw[:k], a) + _sse(nw[k:], b)
        if best is None or sse < best[0]:
            best = (sse, k, a, b)
    if best is None:
        return None

    sse1, k, before, after = best
    if (sse0 - sse1) / sse0 < MIN_EXPLAINED:
        return None
    if sse1 > STEP_VS_TREND * _trend_sse(nw):
        return None
    if before > 0 and after > 0:
        step = math.log(after / before)
    elif before == after:
        return None
    else:  # 일 광고비 한쪽이 0 — 멈췄거나 새로 시작했다. 변화 폭은 무한대로 본다
        step = math.inf if after > before else -math.inf
    if abs(step) < MIN_LOG_CHANGE or (step > 0) != (direction > 0):
        return None
    return ChangeStart(day=points[k][0], before=before, after=after)


# 요일 패턴을 따지려면 이만큼(일) 기록이 이어져 있어야 한다 — 그보다 짧으면 모든 요일을 집행일로 본다
_WEEKDAY_PATTERN_MIN_DAYS = 14
# 요일 패턴을 셀 때 한 주로 치는 최소 집행일 수
_WEEK_MIN_DAYS = 3


def _active_weekdays(days: set[date]) -> set[int]:
    """매체가 집행하는 요일 — 기록이 있는 주(週)들에서 그 요일의 절반 이상에 기록이 있는 요일.

    - 비율로 본다: 주말 행 한 건(주말 프로모션·시간대 경계)으로 주말이 집행일이 되지 않게
    - 기록이 있는 주만 센다: 매일 집행하다 몇 주 멈춘 매체의 쉰 주가 모든 요일을 깎아, 멈춘 날이
      채워지지 않거나 다음 집행 요일로 밀리지 않게
    - 집행이 3일 이상인 주만 센다: 멈춘 뒤에도 가끔 남는 0원 행(늦게 잡힌 전환 등) 하나가 쉰 주를
      "기록이 있는 주"로 만들지 않게 (days 에는 실제로 집행한 날만 넘긴다)
    - 기록이 2주보다 짧거나 그런 주가 없는 매체는 패턴을 말할 수 없어 모든 요일
    """
    if not days:
        return set()
    first, last = min(days), max(days)
    if (last - first).days + 1 < _WEEKDAY_PATTERN_MIN_DAYS:
        return set(range(7))
    per_week = Counter(d - timedelta(days=d.weekday()) for d in days)  # 주의 월요일 → 집행일 수
    weeks = {w for w, n in per_week.items() if n >= _WEEK_MIN_DAYS}
    if not weeks:
        return set(range(7))
    days = {d for d in days if d - timedelta(days=d.weekday()) in weeks}
    occurs = Counter(
        wd for w in weeks for wd in range(7) if first <= w + timedelta(days=wd) <= last
    )
    counts = Counter(d.weekday() for d in days)
    return {wd for wd in range(7) if 2 * counts[wd] >= occurs[wd]}


def _zero_fill(
    daily: dict[str, list[DailyMetrics]], account_days: Collection[date], last: date
) -> dict[str, list[DailyMetrics]]:
    """매체마다 행이 없는 날을 0으로 채운다 — 행이 없는 날은 집행이 없던 날이다(baseline.fill_daily
    와 같은 규칙). 채우지 않으면 광고를 멈춘 며칠이 그냥 빠져, 광고비 요인의 "언제부터"가 잡히지
    않거나 어긋난다.

    채우는 범위는 계정 기록이 있다고 말할 수 있는 날만이다:
    - 계정 첫 기록일부터 — 그 전 날을 0으로 채우면 데이터를 처음 올린 날이 "0원 → X" 시작일이 된다
    - 계정 기록이 하나라도 있는 달만 — 통째로 안 올린 달(두 달 전과 비교할 때 가운데 달)은 0이 아니다
    - 그 매체가 집행하는 요일만(_active_weekdays) — 평일에만 집행하는 매체의 주말을 0으로 채우면
      매주 두 번의 0이 계단을 덮어 예산 변경일을 못 찾는다
    - last 까지 — 그 뒤 기록은 버린다(늦게 올라온 매체와 맞춤)
    """
    if not account_days:
        return {media: [] for media in daily}
    first = min(account_days)
    months = {(d.year, d.month) for d in account_days}
    span = [
        first + timedelta(days=k)
        for k in range((last - first).days + 1)
        if ((first + timedelta(days=k)).year, (first + timedelta(days=k)).month) in months
    ]
    out: dict[str, list[DailyMetrics]] = {}
    for media, days in daily.items():
        by_day = {d.day: d for d in days}
        weekdays = _active_weekdays({d.day for d in days if d.cost > 0 or d.imp > 0})
        out[media] = [
            by_day.get(d, DailyMetrics(day=d))
            for d in span
            if d in by_day or d.weekday() in weekdays
        ]
    return out
