"""평소 범위·계절 보정을 리포트 한 달에 붙인다 (기능 B · B5).

계산은 insight/baseline.py(일 단위)·insight/seasonal.py(월 단위)의 순수 함수가 하고,
여기서는 DB에서 계정 전체 일별 합계를 읽어 한 달 리포트에 필요한 모양으로 자른다.

- 평소 범위(KPI 배지·일별 차트 띠): 광고비·클릭·매출 — D8 대상 지표
  + 비율 지표 전환율·ROAS (B9, 2026-12-16) — 7일 합계의 비율로 판정. 하루 비율은 잡음이 커
  차트 띠는 만들지 않는다. CTR 은 실데이터에서 사건이 가장 잦고(월 0.43건) 원인이 여러
  갈래라 넣지 않았다
- 계절 보정(기간 비교 표 열): 합산 지표 다섯 개 — 비율 지표는 합계의 비율이라 계절성이
  분자·분모에 함께 들어가 따로 보정하지 않는다

대상은 **계정 전체**만이다. D8 확정대로 알림은 계정 전체만 하고, 매체별 표시는 나중 일이다.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.marketing_model import MarketingData, month_bounds, total_conv_expr
from app.services.insight.baseline import (
    DAILY_MARK_Z,
    SMOOTH_DAYS,
    SUSTAIN_Z,
    WINDOW_DAYS,
    Event,
    build_baseline,
    detect_events,
    detect_ratio_events,
    ratio_weekly_z,
    fill_daily,
    weekly_z,
)
from app.services.insight.seasonal import (
    SeasonalAdjustment,
    YearMonth,
    revenue_not_collected_months,
    seasonal_adjustment,
)

RangeMetric = Literal["cost", "clicks", "revenue", "cvr", "roas"]
SeasonalMetric = Literal["impressions", "clicks", "cost", "total_conv", "revenue"]
RangeStatus = Literal["in", "out", "insufficient"]

RANGE_METRICS: tuple[RangeMetric, ...] = ("cost", "clicks", "revenue", "cvr", "roas")
# 비율 지표 → (분자, 분모). 최소 조건은 둘 다 클릭 수로 본다 (7일 클릭 210 — 기획 4-2)
RATIO_PARTS: dict[str, tuple[str, str]] = {
    "cvr": ("total_conv", "clicks"),
    "roas": ("revenue", "cost"),
}
SEASONAL_METRICS: tuple[SeasonalMetric, ...] = (
    "impressions",
    "clicks",
    "cost",
    "total_conv",
    "revenue",
)

# 한 달의 사건을 찾으려면 그 달 앞의 기준선(56일 + 7일)과, 그 달 전에 시작돼 이어지는 사건의
# 시작일까지 봐야 한다. 넉넉히 다섯 달을 읽는다.
DETECTION_LOOKBACK_DAYS = 150


@dataclass(frozen=True, slots=True)
class DailyTotal:
    day: date
    impressions: float
    clicks: float
    cost: float
    total_conv: float
    revenue: float


@dataclass(frozen=True, slots=True)
class BandDay:
    day: date
    value: float
    low: float | None  # 기준선을 못 만든 날(기록 부족)은 None
    high: float | None

    @property
    def outlier(self) -> bool:
        if self.low is None or self.high is None:
            return False
        return not (self.low <= self.value <= self.high)


@dataclass(frozen=True, slots=True)
class MetricRange:
    metric: RangeMetric
    status: RangeStatus
    events: tuple[Event, ...]  # 이 달과 겹치는 사건 (오래된 순)
    last_scored: (
        date | None
    )  # 판정 점수가 있는 마지막 날 — 사건이 아직 이어지는지 볼 때
    band: tuple[BandDay, ...] = field(default=())

    def ongoing(self, event: Event) -> bool:
        return self.last_scored is not None and event.end >= self.last_scored


# 계정의 가장 최근 기록일보다 이만큼 안쪽에서 기록이 끝난 매체만 "아직 안 올린" 매체일 수 있다.
# 행에 업로드 시각이 없어 데이터만으로는 "늦게 올림"과 "집행을 멈춤"을 가를 수 없다 — 늦게 올린
# 것으로 보고 그 며칠의 판정을 미룬다(거짓 "평소보다 낮음"을 막는 쪽). 실제로 멈춘 매체는 이보다
# 새 기록이 쌓이면 판정에 돌아온다. 그래서 짧게 둔다.
LAG_WINDOW_DAYS = 7
# 마지막 기록일까지 7일 중 이만큼 기록이 있어야 꾸준히 집행하는 매체로 본다 — 주 1~2회만 집행하는
# 매체는 마지막 기록일이 늘 며칠 앞이라, 이 조건이 없으면 매번 계정 합계를 붙잡는다.
MIN_ACTIVE_DAYS = 5


def _is_lagging(days: Collection[date], last: date, newest: date) -> bool:
    gap = (newest - last).days
    if not 0 < gap < LAG_WINDOW_DAYS:
        return False
    if sum(1 for d in days if 0 <= (last - d).days < LAG_WINDOW_DAYS) < MIN_ACTIVE_DAYS:
        return False
    # 빠진 날 중 하루라도 일주일 전 같은 요일에 기록이 있어야 "그날 올라왔어야 할 기록"이다 —
    # 평일에만 집행하는 매체가 주말마다 늦은 매체로 잡히지 않게
    return any(last + timedelta(days=k - 7) in days for k in range(1, gap + 1))


def common_data_end(media_days: dict[str, Collection[date]]) -> date | None:
    """계정 합계를 믿을 수 있는 마지막 날. 기록이 없으면 None.

    매체별 파일을 따로 올리므로 한 매체만 며칠 늦게 들어오는 일이 흔하다. 그 며칠의 계정 합계는
    다른 매체만의 합이라 작게 잡혀, 광고비·클릭·매출이 "평소보다 낮음"으로 잘못 판정된다. 그런
    매체(_is_lagging)가 있으면 그 매체의 마지막 기록일, 없으면 계정의 가장 최근 기록일.

    media_days: 매체별 기록이 있는 날짜들 — 계정 최근 기록일 기준 2주치면 충분하다.
    """
    lasts = {m: max(ds) for m, ds in media_days.items() if ds}
    if not lasts:
        return None
    newest = max(lasts.values())
    lagging = [last for m, last in lasts.items() if _is_lagging(media_days[m], last, newest)]
    return min(lagging, default=newest)


def account_data_end(db: Session, company_id: int) -> date | None:
    """회사 전체 기록 기준 common_data_end — 리포트 달과 무관하게 **가장 최근** 데이터에서만 정한다.

    리포트 달 안의 기록만 보고 정하면, 월말 며칠 전에 집행을 멈춘 매체 때문에 지난달 리포트가
    다음 달 데이터를 올린 뒤에도 영영 잘린다.
    """
    newest = (
        db.query(func.max(MarketingData.report_date))
        .filter(MarketingData.company_id == company_id)
        .scalar()
    )
    if newest is None:
        return None
    rows = (
        db.query(MarketingData.campaign_type, MarketingData.report_date)
        .filter(
            MarketingData.company_id == company_id,
            MarketingData.report_date > newest - timedelta(days=2 * LAG_WINDOW_DAYS),
        )
        .distinct()
        .all()
    )
    media_days: dict[str, set[date]] = defaultdict(set)
    for r in rows:
        media_days[r.campaign_type].add(r.report_date)
    return common_data_end(media_days)


def query_daily_totals(
    db: Session, company_id: int, end: date, *, data_end: date | None = None
) -> list[DailyTotal]:
    """end(배타) 이전 계정 전체 일별 합계, 날짜순. 전환수 규칙은 행마다 적용한 뒤 더한다
    (월 집계·변화 시작일과 같은 기준).

    data_end(account_data_end, 안 주면 여기서 구한다) 뒤 날짜는 버린다 — 한 매체만 늦게 올라온
    며칠은 판정에서 "아직 기록 없음"이 되고, 그 달은 계절 보정에서도 진행 중인 달이 된다.
    """
    if data_end is None:
        data_end = account_data_end(db, company_id)
    rows = (
        db.query(
            MarketingData.report_date,
            func.sum(MarketingData.impressions).label("impressions"),
            func.sum(MarketingData.clicks).label("clicks"),
            func.sum(MarketingData.cost).label("cost"),
            func.sum(total_conv_expr()).label("total_conv"),
            func.sum(MarketingData.conversion_revenue).label("revenue"),
        )
        .filter(MarketingData.company_id == company_id, MarketingData.report_date < end)
        .group_by(MarketingData.report_date)
        .order_by(MarketingData.report_date)
        .all()
    )
    return [
        DailyTotal(
            r.report_date,
            float(r.impressions or 0),
            float(r.clicks or 0),
            float(r.cost or 0),
            float(r.total_conv or 0),
            float(r.revenue or 0),
        )
        for r in rows
        if data_end is None or r.report_date <= data_end
    ]


# ── 평소 범위 (일 단위) ──────────────────────────────────────────────────────


def _band(
    days: list[tuple[date, float]], start: date, end: date
) -> tuple[BandDay, ...]:
    """[start, end) 의 날마다 직전 56일 기준선으로 만든 평소 범위 — 차트 띠."""
    out = []
    for i in range(len(days)):
        d, v = days[i]
        if d < start or d >= end:
            continue
        base = (
            build_baseline(days[max(0, i - WINDOW_DAYS) : i])
            if i >= WINDOW_DAYS
            else None
        )
        low, high = (
            base.usual_range(d.weekday(), DAILY_MARK_Z) if base else (None, None)
        )
        out.append(BandDay(day=d, value=v, low=low, high=high))
    return tuple(out)


def _after_last_uncollected(
    year: int, month: int, revenue_not_collected: Collection[YearMonth]
) -> date | None:
    """리포트 달 이전의 마지막 매출 미수집 달 다음 날(그 다음 달 1일). 없으면 None."""
    before = [ym for ym in revenue_not_collected if ym < (year, month)]
    if not before:
        return None
    return month_bounds(*max(before))[1]


def _range_days(
    daily: list[DailyTotal],
    metric: str,
    year: int,
    month: int,
    revenue_not_collected: Collection[YearMonth],
) -> list[tuple[date, float]] | None:
    """metric_range 가 판정하는 일별 계열 (그 달 말까지, 날짜 빈칸은 0). 매출인데 그 달이 매출
    미수집이면 None — 판정하지 않는다."""
    start, end = month_bounds(year, month)
    lo = start - timedelta(DETECTION_LOOKBACK_DAYS)
    if metric == "revenue":
        if (year, month) in revenue_not_collected:
            return None
        clean_from = _after_last_uncollected(year, month, revenue_not_collected)
        if clean_from is not None:
            lo = max(lo, clean_from)
    return fill_daily([(t.day, getattr(t, metric)) for t in daily if lo <= t.day < end])


def metric_range(
    daily: list[DailyTotal],
    metric: RangeMetric | Literal["total_conv"],
    year: int,
    month: int,
    *,
    revenue_not_collected: Collection[YearMonth] = (),
) -> MetricRange:
    """year-month 한 달의 평소 범위 판정. daily 는 그 달 말일까지의 계정 일별 합계.

    매출은 매출 미수집 달(B10)을 건너뛴다. 일부 매체의 매출이 빠진 달은 계정 매출이 작게
    잡혀 "평소보다 낮음"으로 잘못 판정되고, 기준선에 섞이면 그 뒤 달이 "높음"으로 잡힌다.
    - 리포트 달 자체가 미수집이면 "기록 부족"
    - 앞선 미수집 달이 있으면 그 다음 날부터의 기록만 쓴다(기준선이 모자라면 기록 부족)
    합계 일별 계열은 날짜가 이어져야 해서(요일 보정·7일 창) 중간 날만 뺄 수 없다.
    """
    start, end = month_bounds(year, month)
    days = _range_days(daily, metric, year, month, revenue_not_collected)
    if days is None:
        return MetricRange(metric=metric, status="insufficient", events=(), last_scored=None)  # type: ignore[arg-type]
    # 데이터가 끝난 뒤(진행 중인 달의 남은 날)는 0으로 채우지 않는다 — fill_daily 는 마지막
    # 기록일까지만 채운다
    scored = [d for d, _ in weekly_z(days) if start <= d < end]
    if not scored:
        return MetricRange(
            metric=metric,
            status="insufficient",
            events=(),
            last_scored=None,
            band=_band(days, start, end),
        )
    events = tuple(e for e in detect_events(days) if e.start < end and e.end >= start)
    return MetricRange(
        metric=metric,  # type: ignore[arg-type]  # 비교 기준 달 판정(A12)은 전환수도 본다
        status="out" if events else "in",
        events=events,
        last_scored=scored[-1],
        band=_band(days, start, end),
    )


def ratio_range(
    daily: list[DailyTotal],
    metric: RangeMetric,
    year: int,
    month: int,
    *,
    revenue_not_collected: Collection[YearMonth] = (),
) -> MetricRange:
    """비율 지표(전환율·ROAS) 한 달의 평소 범위 판정 — 7일 합계의 비율 (B9).

    ROAS 는 매출을 모으기 시작한 날부터만 보고, 매출 미수집 달(B10)의 날은 분자·분모·조건을
    모두 0으로 둔다 — 그 날들은 판정에도 기준선에도 들어가지 않는다. 그냥 두면 매출 열이
    빠진 달마다 "ROAS 급락"이 잡힌다. 리포트 달 자체가 미수집이면 "기록 부족"이다.
    """
    start, end = month_bounds(year, month)
    if metric == "roas" and (year, month) in revenue_not_collected:
        # 이 달 자체가 미수집이면 이 달 ROAS 는 믿을 수 없다 — 앞달 며칠로 "평소 범위 안"이라고
        # 말하지 않는다 (B10 의 매출 계절 보정과 같은 원칙)
        return MetricRange(metric=metric, status="insufficient", events=(), last_scored=None)
    num, den = RATIO_PARTS[metric]
    rows = [
        t for t in daily if start - timedelta(DETECTION_LOOKBACK_DAYS) <= t.day < end
    ]
    if metric == "roas":
        first_revenue = next((t.day for t in daily if t.revenue > 0), None)
        rows = [t for t in rows if first_revenue is not None and t.day >= first_revenue]
    series = [
        (t.day, 0.0, 0.0, 0.0)
        if metric == "roas" and (t.day.year, t.day.month) in revenue_not_collected
        else (t.day, getattr(t, num), getattr(t, den), t.clicks)
        for t in rows
    ]
    scored = [d for d, _ in ratio_weekly_z(series) if start <= d < end]
    if not scored:
        return MetricRange(
            metric=metric, status="insufficient", events=(), last_scored=None
        )
    events = tuple(
        e for e in detect_ratio_events(series) if e.start < end and e.end >= start
    )
    return MetricRange(
        metric=metric,
        status="out" if events else "in",
        events=events,
        last_scored=scored[-1],
    )


def usual_ranges(
    daily: list[DailyTotal],
    year: int,
    month: int,
    *,
    revenue_not_collected: Collection[YearMonth] = (),
) -> list[MetricRange]:
    return [
        ratio_range(daily, m, year, month, revenue_not_collected=revenue_not_collected)
        if m in RATIO_PARTS
        else metric_range(daily, m, year, month, revenue_not_collected=revenue_not_collected)
        for m in RANGE_METRICS
    ]


# ── 계절 보정 (월 단위) ──────────────────────────────────────────────────────


def monthly_totals(daily: list[DailyTotal]) -> dict[YearMonth, DailyTotal]:
    sums: dict[YearMonth, list[float]] = defaultdict(lambda: [0.0] * 5)
    for t in daily:
        acc = sums[(t.day.year, t.day.month)]
        for i, m in enumerate(
            ("impressions", "clicks", "cost", "total_conv", "revenue")
        ):
            acc[i] += getattr(t, m)
    return {ym: DailyTotal(date(ym[0], ym[1], 1), *v) for ym, v in sums.items()}


def query_revenue_not_collected_months(
    db: Session, company_id: int, end: date
) -> frozenset[YearMonth]:
    """end(배타) 이전에서 매출을 모으지 않은 달 (B10) — 매체·월별 매출·전환으로 판정한다."""
    year = func.extract("year", MarketingData.report_date)
    month = func.extract("month", MarketingData.report_date)
    rows = (
        db.query(
            MarketingData.campaign_type,
            year.label("y"),
            month.label("m"),
            func.sum(MarketingData.conversion_revenue).label("revenue"),
            func.sum(total_conv_expr()).label("total_conv"),
        )
        .filter(MarketingData.company_id == company_id, MarketingData.report_date < end)
        .group_by(MarketingData.campaign_type, year, month)
        .all()
    )
    media_months: dict[str, dict[YearMonth, tuple[float, float]]] = defaultdict(dict)
    for r in rows:
        media_months[r.campaign_type][(int(r.y), int(r.m))] = (
            float(r.revenue or 0),
            float(r.total_conv or 0),
        )
    return revenue_not_collected_months(media_months)


def usual_weekday(recorded: Collection[date], day: date, step: int, lo: date, hi: date) -> bool:
    """day 와 같은 요일에 기록하는 편인가 — 같은 요일 4주(step=-7 이면 앞쪽, +7 이면 뒤쪽) 가운데
    [lo, hi] 안에 있는 날의 절반 이상에 기록이 있으면 True. 비교할 주가 없으면 True(안전한 쪽).

    한 주만 보면 휴일 하루·주말 행 한 건에 판단이 뒤집힌다.
    """
    probes = [day + timedelta(days=step * k) for k in range(1, 5)]
    probes = [p for p in probes if lo <= p <= hi]
    if not probes:
        return True
    return 2 * sum(p in recorded for p in probes) >= len(probes)


def partial_months(
    daily: list[DailyTotal], data_end: date | None = None
) -> frozenset[YearMonth]:
    """기록이 한 달을 다 덮지 못한 달 — 기록 첫 달(중간에 시작)과 아직 진행 중인 달.

    그런 달의 합계는 며칠치뿐이라 전월 대비 변화율도, 과거 같은 시기 표본도 될 수 없다.
    가운데 달은 기록이 이어져 있으므로 행이 없는 날은 집행이 없던 날이다(빼지 않는다).

    data_end: 계정 기록이 실제로 끝난 날(account_data_end). daily 는 리포트 달 말에서 잘려
    오므로 마지막 행만 보면 말일에 집행이 없던 지난달(주말에 쉬는 계정의 11월 등)이 영영 "진행
    중"이 된다. 안 주면 daily 의 마지막 날로 본다.

    빠진 날이 모두 계정이 원래 쉬는 요일(usual_weekday)이면 — 평일에만 집행하는 계정의 월말·월초
    주말 — 기록이 끊긴 것이 아니므로 그 달을 다 덮은 것으로 본다. 첫 달·마지막 달 모두 같은 규칙.
    """
    if not daily:
        return frozenset()
    first, last = daily[0].day, daily[-1].day
    end = data_end or last
    recorded = {t.day for t in daily}
    out = set()
    head = (first.replace(day=1) + timedelta(days=k) for k in range(first.day - 1))
    if any(usual_weekday(recorded, d, 7, first, last) for d in head):
        out.add((first.year, first.month))
    month_end = month_bounds(last.year, last.month)[1]
    rest = (end + timedelta(days=k) for k in range(1, (month_end - end).days))
    if any(usual_weekday(recorded, d, -7, first, last) for d in rest):
        out.add((last.year, last.month))
    return frozenset(out)


def seasonal_adjustments(
    daily: list[DailyTotal],
    target: YearMonth,
    base: YearMonth,
    *,
    revenue_not_collected: Collection[YearMonth] = (),
    data_end: date | None = None,
) -> dict[SeasonalMetric, SeasonalAdjustment]:
    """base → target 비교의 지표별 계절 보정. 표본이 없는 지표는 빠진다.

    revenue_not_collected: 매출을 모으지 않은 달(B10) — 매출 표본에서 뺀다. 이번 비교의 두 달
    중 하나가 그런 달이면 매출 변화율 자체를 믿을 수 없어 매출 계절 보정을 내지 않는다.
    다른 지표(광고비·클릭 등)는 그 달에도 온전하므로 그대로 쓴다.

    기록이 한 달을 다 덮지 못한 달(partial_months)은 모든 지표의 표본에서 빼고, 이번 비교의
    두 달 중 하나가 그런 달이면 계절 보정을 하나도 내지 않는다. data_end 는 partial_months 참고.
    """
    partial = partial_months(daily, data_end)
    if target in partial or base in partial:
        # 진행 중인 달(12월 16일치)을 지난달 한 달 전체와 비교하면 변화가 없는 계정도
        # "-48%"가 된다 — 계절 요인을 뺀 값까지 그 위에 쌓이므로 아예 내지 않는다
        return {}
    months = monthly_totals(daily)
    out: dict[SeasonalMetric, SeasonalAdjustment] = {}
    for metric in SEASONAL_METRICS:
        exclude = set(partial)
        if metric == "revenue":
            if target in revenue_not_collected or base in revenue_not_collected:
                continue
            exclude |= set(revenue_not_collected)
        history = {ym: getattr(t, metric) for ym, t in months.items()}
        result = seasonal_adjustment(history, target, base, exclude=exclude)
        if result is not None:
            out[metric] = result
    return out



# ── 비교 기준 달 (A12) ───────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class BaseMonthSpan:
    """비교 기준 달 안에서 평소 범위를 벗어난 구간 하나 — 그 달 안으로 자른 날짜."""

    start: date
    end: date
    direction: int  # +1 높음 · -1 낮음


def base_month_spans(
    daily: list[DailyTotal],
    target: Literal["revenue", "conversions"],
    year: int,
    month: int,
    *,
    revenue_not_collected: Collection[YearMonth] = (),
) -> tuple[BaseMonthSpan, ...]:
    """비교 기준 달(전월·전년 동월)에 분해 대상 지표가 평소 범위를 벗어난 구간들 (오래된 순).

    기여도 분해는 "기준 달 → 이번 달" 차이를 나눌 뿐이라, 기준 달 자체가 평소보다 높았으면
    이번 달이 평소대로여도 "하락"으로 읽힌다(2026-10 카드: 9월이 높았던 달). 기준 달의 KPI
    배지와 같은 사건 판정(metric_range)을 쓰되 **기준 달 안의 날로 판정된** 사건만 남긴다:

    사건 판정은 7일 평균이라, 앞달에 끝난 사건도 7일 창에 앞달 날이 남는 동안(기준 달 첫
    엿새) 이어진 것으로 나온다. 그 꼬리를 "기준 달이 높았다"로 읽으면 평범한 달을 탓하고,
    앞달이 낮았으면 방향까지 거꾸로 말하게 된다. 그래서 7일 창이 통째로 기준 달 안에 드는 날
    (7일째부터) 중 하루라도 같은 방향으로 판정 기준(|z| ≥ SUSTAIN_Z)을 넘은 사건만 남긴다.
    하루 값 기준(차트 띠)으로 세면 9월처럼 며칠에 걸쳐 완만하게 높은 달을 놓친다.

    매출은 매출 미수집 규칙(B10)을, 전환수 기준 분해면 전환수를 본다. revenue_not_collected 는
    기준 달 말까지의 기록으로 판정한 것을 넘겨야 그 달 배지와 같은 판정이 된다.
    판정할 기록이 모자라면(기록 첫 달·미수집 달) 빈 튜플 — 안내하지 않는다.
    """
    metric = "revenue" if target == "revenue" else "total_conv"
    r = metric_range(daily, metric, year, month, revenue_not_collected=revenue_not_collected)
    if r.status != "out":
        return ()
    days = _range_days(daily, metric, year, month, revenue_not_collected)
    if days is None:
        return ()
    start, end = month_bounds(year, month)
    last = end - timedelta(days=1)
    own_from = start + timedelta(days=SMOOTH_DAYS - 1)  # 7일 창이 통째로 이 달 안에 드는 첫날
    z = weekly_z(days)
    out = []
    for e in r.events:
        lo, hi = max(e.start, own_from), min(e.end, last)
        if any(lo <= d <= hi and v * e.direction >= SUSTAIN_Z for d, v in z):
            out.append(BaseMonthSpan(max(e.start, start), min(e.end, last), e.direction))
    return tuple(out)
