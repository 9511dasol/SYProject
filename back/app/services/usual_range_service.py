"""평소 범위·계절 보정을 리포트 한 달에 붙인다 (기능 B · B5).

계산은 insight/baseline.py(일 단위)·insight/seasonal.py(월 단위)의 순수 함수가 하고,
여기서는 DB에서 계정 전체 일별 합계를 읽어 한 달 리포트에 필요한 모양으로 자른다.

- 평소 범위(KPI 배지·일별 차트 띠): 광고비·클릭·매출 — D8 제안 대상 지표
- 계절 보정(기간 비교 표 열): 합산 지표 다섯 개 — 비율 지표는 합계의 비율이라 계절성이
  분자·분모에 함께 들어가 따로 보정하지 않는다

대상은 **계정 전체**만이다. D8 제안대로 알림은 계정 전체만 하고, 매체별 표시는 나중 일이다.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.marketing_model import MarketingData, month_bounds, resolve_total_conv
from app.services.insight.baseline import (
    DAILY_MARK_Z,
    WINDOW_DAYS,
    Event,
    build_baseline,
    detect_events,
    fill_daily,
    weekly_z,
)
from app.services.insight.seasonal import (
    SeasonalAdjustment,
    YearMonth,
    revenue_not_collected_months,
    seasonal_adjustment,
)

RangeMetric = Literal["cost", "clicks", "revenue"]
SeasonalMetric = Literal["impressions", "clicks", "cost", "total_conv", "revenue"]
RangeStatus = Literal["in", "out", "insufficient"]

RANGE_METRICS: tuple[RangeMetric, ...] = ("cost", "clicks", "revenue")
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


def query_daily_totals(db: Session, company_id: int, end: date) -> list[DailyTotal]:
    """end(배타) 이전 계정 전체 일별 합계, 날짜순. 전환수 규칙은 매체·일 단위로 적용한 뒤 더한다
    (월 집계·변화 시작일과 같은 기준)."""
    rows = (
        db.query(
            MarketingData.report_date,
            func.sum(MarketingData.impressions).label("impressions"),
            func.sum(MarketingData.clicks).label("clicks"),
            func.sum(MarketingData.cost).label("cost"),
            func.sum(MarketingData.conversions).label("conversions"),
            func.sum(MarketingData.conversion_revenue).label("revenue"),
            func.sum(MarketingData.signup).label("signup"),
            func.sum(MarketingData.purchase).label("purchase"),
            func.sum(MarketingData.apply).label("apply"),
        )
        .filter(MarketingData.company_id == company_id, MarketingData.report_date < end)
        .group_by(MarketingData.campaign_type, MarketingData.report_date)
        .all()
    )
    sums: dict[date, list[float]] = defaultdict(lambda: [0.0] * 5)
    for r in rows:
        acc = sums[r.report_date]
        acc[0] += float(r.impressions or 0)
        acc[1] += float(r.clicks or 0)
        acc[2] += float(r.cost or 0)
        acc[3] += resolve_total_conv(r.conversions, r.signup, r.purchase, r.apply)
        acc[4] += float(r.revenue or 0)
    return [DailyTotal(d, *v) for d, v in sorted(sums.items())]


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


def metric_range(
    daily: list[DailyTotal], metric: RangeMetric, year: int, month: int
) -> MetricRange:
    """year-month 한 달의 평소 범위 판정. daily 는 그 달 말일까지의 계정 일별 합계."""
    start, end = month_bounds(year, month)
    series = [
        (t.day, getattr(t, metric))
        for t in daily
        if start - timedelta(DETECTION_LOOKBACK_DAYS) <= t.day < end
    ]
    days = fill_daily(series)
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
        metric=metric,
        status="out" if events else "in",
        events=events,
        last_scored=scored[-1],
        band=_band(days, start, end),
    )


def usual_ranges(daily: list[DailyTotal], year: int, month: int) -> list[MetricRange]:
    return [metric_range(daily, m, year, month) for m in RANGE_METRICS]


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
            func.sum(MarketingData.conversions).label("conversions"),
            func.sum(MarketingData.signup).label("signup"),
            func.sum(MarketingData.purchase).label("purchase"),
            func.sum(MarketingData.apply).label("apply"),
        )
        .filter(MarketingData.company_id == company_id, MarketingData.report_date < end)
        .group_by(MarketingData.campaign_type, year, month)
        .all()
    )
    media_months: dict[str, dict[YearMonth, tuple[float, float]]] = defaultdict(dict)
    for r in rows:
        media_months[r.campaign_type][(int(r.y), int(r.m))] = (
            float(r.revenue or 0),
            resolve_total_conv(r.conversions, r.signup, r.purchase, r.apply),
        )
    return revenue_not_collected_months(media_months)


def seasonal_adjustments(
    daily: list[DailyTotal],
    target: YearMonth,
    base: YearMonth,
    *,
    revenue_not_collected: Collection[YearMonth] = (),
) -> dict[SeasonalMetric, SeasonalAdjustment]:
    """base → target 비교의 지표별 계절 보정. 표본이 없는 지표는 빠진다.

    revenue_not_collected: 매출을 모으지 않은 달(B10) — 매출 표본에서 뺀다. 이번 비교의 두 달
    중 하나가 그런 달이면 매출 변화율 자체를 믿을 수 없어 매출 계절 보정을 내지 않는다.
    다른 지표(광고비·클릭 등)는 그 달에도 온전하므로 그대로 쓴다.
    """
    months = monthly_totals(daily)
    out: dict[SeasonalMetric, SeasonalAdjustment] = {}
    for metric in SEASONAL_METRICS:
        exclude = revenue_not_collected if metric == "revenue" else ()
        if target in exclude or base in exclude:
            continue
        history = {ym: getattr(t, metric) for ym, t in months.items()}
        result = seasonal_adjustment(history, target, base, exclude=exclude)
        if result is not None:
            out[metric] = result
    return out
