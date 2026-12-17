import logging
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from functools import cached_property

from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.marketing_model import (
    MarketingData,
    derived_kpis,
    in_month,
    month_bounds,
    total_conv_expr,
)
from app.services.insight.change_start import (
    DETECTABLE_FACTORS,
    ChangeStart,
    DailyMetrics,
    find_change_start,
)
from app.services.insight.decomposition import (
    Decomposition,
    Factor,
    MediaPeriod,
    RoasSplit,
    Target,
    decompose,
    roas_split,
    usual_revenue_media,
)
from app.services.usual_range_service import account_data_end

logger = logging.getLogger(__name__)


def _safe_pct(new: float, old: float) -> float:
    """전기 대비 변화율(%) — 0 제수는 0 반환"""
    if old == 0:
        return 0.0
    return round((new - old) / old * 100, 2)


def _safe_div(num: float, den: float) -> float:
    return round(num / den, 4) if den else 0.0


@dataclass
class MediaKPI:
    campaign_type: str
    impressions: int = 0
    clicks: int = 0
    cost: float = 0.0
    # 구글은 전환수가 소수로 온다 (하루 66.38건) — 정수로 두면 코멘트 수치가 어긋난다
    conversions: float = 0.0
    revenue: float = 0.0
    ctr: float = 0.0
    cpc: float = 0.0
    conv_rate: float = 0.0
    conv_cost: float = 0.0
    roas: float = 0.0


def _trend(now_chg: float, prev_chg: float) -> str:
    """2개월치 변화율로 추세를 한 단어로 요약.

    2개월 비교만으로는 '진짜 성장'과 '급락 후 회복'이 똑같이 +30%로 보인다.
    직전 구간의 변화율을 같이 봐야 방향을 구분할 수 있다.
    """
    if now_chg > 0 and prev_chg > 0:
        return "2개월 연속 증가"
    if now_chg < 0 and prev_chg < 0:
        return "2개월 연속 감소"
    if now_chg > 0 and prev_chg < 0:
        return "반등"
    if now_chg < 0 and prev_chg > 0:
        return "조정"
    return "보합"


@dataclass
class MediaComparison:
    campaign_type: str
    curr: MediaKPI = field(default_factory=lambda: MediaKPI(""))
    prev: MediaKPI = field(default_factory=lambda: MediaKPI(""))
    prev2: MediaKPI = field(default_factory=lambda: MediaKPI(""))
    yoy: MediaKPI = field(default_factory=lambda: MediaKPI(""))
    cost_chg: float = 0.0
    conv_chg: float = 0.0
    revenue_chg: float = 0.0
    # 전전월 → 전월 변화율 (직전 구간)
    prev_cost_chg: float = 0.0
    prev_conv_chg: float = 0.0
    prev_revenue_chg: float = 0.0
    # 전년 동월 → 당월 변화율
    yoy_cost_chg: float = 0.0
    yoy_conv_chg: float = 0.0
    yoy_revenue_chg: float = 0.0
    cost_trend: str = ""
    conv_trend: str = ""
    revenue_trend: str = ""
    # 이 매체가 전전월에는 아예 없었는지 (신규 매체 → 추세 판단 불가)
    prev2_missing: bool = False
    # 이 매체가 전년 동월에는 아예 없었는지 (신규 매체 → YoY 비교 불가)
    yoy_missing: bool = True


@dataclass(frozen=True)
class ChangeBreakdown:
    """두 달 사이 증감의 기여도 분해(기능 A) — 화면·코멘트·메일이 같은 값을 쓴다.

    roas 는 매출 기준 분해일 때만 채운다. 전환수로 분해한 비교(매출 미수집·매출 없는
    계정)에서 ROAS를 함께 내면 미수집 0원이 "효율 급락"으로 읽힌다.
    """

    decomposition: Decomposition
    roas: RoasSplit | None
    # 상위 요인(끌어내린 3 · 받쳐 준 2)의 변화 시작일 (A13). 키는 (매체, 요인).
    # 계단 변화가 뚜렷하지 않은 요인은 빠진다.
    change_starts: dict[tuple[str, Factor], ChangeStart] = field(default_factory=dict)


# 변화 시작일은 두 기간이 이만큼(달 수) 안에 붙어 있을 때만 찾는다. 전년 동월 비교는
# 그 사이 1년 치를 계단 하나로 보는 셈이라 날짜가 뜻을 잃는다.
CHANGE_START_MAX_SPAN_MONTHS = 2


def change_start_window(
    year: int, month: int, base_year: int, base_month: int
) -> tuple[date, date] | None:
    """변화 시작일을 찾을 [비교 기준 달 첫날, 대상 달 다음 달 1일). 너무 떨어졌으면 None."""
    span = _ordinal(year, month) - _ordinal(base_year, base_month)
    if not 0 < span <= CHANGE_START_MAX_SPAN_MONTHS:
        return None
    return month_bounds(base_year, base_month)[0], month_bounds(year, month)[1]


def attach_change_starts(
    breakdown: ChangeBreakdown | None, daily: dict[str, list[DailyMetrics]]
) -> ChangeBreakdown | None:
    """상위 요인마다 일별 값에서 변화 시작일을 찾아 붙인다."""
    if breakdown is None:
        return None
    d = breakdown.decomposition
    starts: dict[tuple[str, Factor], ChangeStart] = {}
    for cell in (*d.drags(), *d.supports()):
        if cell.factor not in DETECTABLE_FACTORS:
            continue
        found = find_change_start(daily.get(cell.media, []), cell.factor, cell.amount)
        if found is not None:
            starts[(cell.media, cell.factor)] = found
    return replace(breakdown, change_starts=starts)


def top_cell_media(breakdown: ChangeBreakdown | None) -> set[str]:
    """변화 시작일을 찾을 매체 — 일별 조회를 그 매체로만 좁힌다."""
    if breakdown is None:
        return set()
    d = breakdown.decomposition
    return {c.media for c in (*d.drags(), *d.supports()) if c.factor in DETECTABLE_FACTORS}


def _media_periods(kpis: dict[str, MediaKPI]) -> dict[str, MediaPeriod]:
    return {
        name: MediaPeriod(
            cost=k.cost, imp=k.impressions, clk=k.clicks, conv=k.conversions, rev=k.revenue
        )
        for name, k in kpis.items()
    }


def build_breakdown(
    base: dict[str, MediaKPI], target: dict[str, MediaKPI], usual_revenue: frozenset[str]
) -> ChangeBreakdown | None:
    """base(비교 기준 달) → target(대상 달) 분해. 어느 한쪽이라도 데이터가 없으면 None."""
    if not base or not target:
        return None
    prev, curr = _media_periods(base), _media_periods(target)
    result = decompose(prev, curr, usual_revenue)
    roas = roas_split(prev, curr) if result.target is Target.REVENUE else None
    return ChangeBreakdown(decomposition=result, roas=roas)


@dataclass
class PeriodComparison:
    curr_year: int
    curr_month: int
    prev_year: int
    prev_month: int
    prev2_year: int = 0
    prev2_month: int = 0
    by_media: list[MediaComparison] = field(default_factory=list)
    # 전체 합계
    curr_cost: float = 0.0
    prev_cost: float = 0.0
    prev2_cost: float = 0.0
    curr_conversions: float = 0.0
    prev_conversions: float = 0.0
    prev2_conversions: float = 0.0
    curr_revenue: float = 0.0
    prev_revenue: float = 0.0
    prev2_revenue: float = 0.0
    cost_chg: float = 0.0
    conv_chg: float = 0.0
    revenue_chg: float = 0.0
    # 전전월 → 전월 변화율과 그로부터 판정한 추세
    prev_cost_chg: float = 0.0
    prev_conv_chg: float = 0.0
    prev_revenue_chg: float = 0.0
    cost_trend: str = ""
    conv_trend: str = ""
    revenue_trend: str = ""
    # 전전월 데이터가 DB에 있는지 — 없으면 프롬프트에서 3개월 블록을 통째로 생략한다
    has_prev2: bool = False
    # ── 전년 동월(YoY) ────────────────────────────────────────────────────────
    # 광고는 계절성이 강해(10월 성수기 등) 전월 비교만으로는 성과 판단이 왜곡된다.
    # yoy_* 가 채워지면 프롬프트에 전년 동월 블록이 붙는다.
    yoy_year: int = 0
    yoy_month: int = 0
    yoy_cost: float = 0.0
    yoy_conversions: float = 0.0
    yoy_revenue: float = 0.0
    yoy_cost_chg: float = 0.0
    yoy_conv_chg: float = 0.0
    yoy_revenue_chg: float = 0.0
    has_yoy: bool = False
    # 비교한 달이 정확히 그 달인지 — 데이터가 없어 주변 달로 대신했으면 False.
    # 프롬프트가 "전년 동월"이라고 말해도 되는지를 이 플래그로 정한다.
    prev_is_exact: bool = True
    yoy_is_exact: bool = True
    # ── 기여도 분해(기능 A) — 전월(prev) → 당월, 전년 동월(yoy) → 당월 ────────
    breakdown: ChangeBreakdown | None = None
    yoy_breakdown: ChangeBreakdown | None = None

    def without_breakdown(self) -> "PeriodComparison":
        """기여도 분해를 뺀 비교 — 분해 표기가 실패했을 때 기능 A 이전과 같은 프롬프트·메일로 되돌린다."""
        return replace(self, breakdown=None, yoy_breakdown=None)


def _ordinal(year: int, month: int) -> int:
    return year * 12 + month


def _from_ordinal(value: int) -> tuple[int, int]:
    year, month = divmod(value - 1, 12)
    return year, month + 1


@dataclass(frozen=True)
class CommentPeriods:
    """코멘트가 비교할 기간 — 전월과 전년 동월, 그리고 각각이 '정확한 그 달'인지.

    달력상의 전월·전년 동월에 데이터가 없으면 가장 가까운 보유 월로 대신한다.
    데이터가 띄엄띄엄 쌓인 초기 운영 단계에서도 비교가 비지 않게 하기 위함인데,
    대신한 사실은 is_exact 플래그로 프롬프트까지 전달해 "전년 동월"이라고
    말하지 않게 한다 — 숫자는 맞는데 라벨이 거짓이면 코멘트 전체가 의심받는다.
    """

    prev_year: int
    prev_month: int
    prev_is_exact: bool
    yoy_year: int | None
    yoy_month: int | None
    yoy_is_exact: bool


def _query_kpis(
    db: Session, year: int, month: int, company_id: int
) -> dict[str, MediaKPI]:
    rows = (
        db.query(
            MarketingData.campaign_type,
            func.sum(MarketingData.impressions).label("impressions"),
            func.sum(MarketingData.clicks).label("clicks"),
            func.sum(MarketingData.cost).label("cost"),
            func.sum(total_conv_expr()).label("total_conv"),
            func.sum(MarketingData.conversion_revenue).label("revenue"),
        )
        .filter(MarketingData.company_id == company_id, in_month(year, month))
        .group_by(MarketingData.campaign_type)
        .all()
    )

    result: dict[str, MediaKPI] = {}
    for r in rows:
        imp = int(r.impressions or 0)
        clk = int(r.clicks or 0)
        cost = float(r.cost or 0)
        conv = round(float(r.total_conv or 0), 2)  # 행마다 규칙 적용 후 합계
        rev = float(r.revenue or 0)
        # CTR·CPC·ROAS 는 derived_kpis 단일 출처 — 대시보드·비교 블록과 공식이 같아야
        # AI 코멘트의 수치가 화면과 어긋나지 않는다. 반올림(4자리)은 여기 표시 규칙.
        kpis = derived_kpis(impressions=imp, clicks=clk, cost=cost, revenue=rev)
        result[r.campaign_type] = MediaKPI(
            campaign_type=r.campaign_type,
            impressions=imp,
            clicks=clk,
            cost=cost,
            conversions=conv,
            revenue=rev,
            ctr=round(kpis.ctr, 4),
            cpc=round(kpis.cpc, 4),
            conv_rate=_safe_div(conv, clk),
            conv_cost=_safe_div(cost, conv),
            roas=round(kpis.roas, 4),
        )
    return result


def _query_monthly_revenue(db: Session, company_id: int, end: date) -> dict[str, list[float]]:
    """end(배타) 이전, 매체별로 데이터가 있는 달마다의 매출 합계 — "평소 매출 매체" 판정용(A9).

    리포트 달 이후는 보지 않는다 — 기능 B 의 매출 미수집 판정(usual_range_service)과 같은
    범위여야 같은 달을 두 기능이 다르게 말하지 않고, 나중 달을 올려도 지난 리포트가 바뀌지 않는다.
    """
    year = func.extract("year", MarketingData.report_date)
    month = func.extract("month", MarketingData.report_date)
    rows = (
        db.query(
            MarketingData.campaign_type,
            func.sum(MarketingData.conversion_revenue).label("revenue"),
        )
        .filter(MarketingData.company_id == company_id, MarketingData.report_date < end)
        .group_by(MarketingData.campaign_type, year, month)
        .all()
    )
    history: dict[str, list[float]] = {}
    for r in rows:
        history.setdefault(r.campaign_type, []).append(float(r.revenue or 0))
    return history


def _query_daily(
    db: Session, company_id: int, media: set[str], start: date, end: date
) -> dict[str, list[DailyMetrics]]:
    """[start, end) 의 매체별 일별 합계 — 변화 시작일(A13)용. 전환수 규칙은 월 집계와 같다."""
    if not media:
        return {}
    rows = (
        db.query(
            MarketingData.campaign_type,
            MarketingData.report_date,
            func.sum(MarketingData.impressions).label("impressions"),
            func.sum(MarketingData.clicks).label("clicks"),
            func.sum(MarketingData.cost).label("cost"),
            func.sum(total_conv_expr()).label("total_conv"),
            func.sum(MarketingData.conversion_revenue).label("revenue"),
        )
        .filter(
            MarketingData.company_id == company_id,
            MarketingData.campaign_type.in_(sorted(media)),
            MarketingData.report_date >= start,
            MarketingData.report_date < end,
        )
        .group_by(MarketingData.campaign_type, MarketingData.report_date)
        .all()
    )
    out: dict[str, list[DailyMetrics]] = {}
    for r in rows:
        out.setdefault(r.campaign_type, []).append(
            DailyMetrics(
                day=r.report_date,
                cost=float(r.cost or 0),
                imp=float(r.impressions or 0),
                clk=float(r.clicks or 0),
                conv=float(r.total_conv or 0),
                rev=float(r.revenue or 0),
            )
        )
    return out


def _account_days(db: Session, company_id: int, start: date, last: date) -> set[date]:
    """[start, last] 안에서 계정에 기록(어느 매체든)이 있는 날."""
    rows = (
        db.query(MarketingData.report_date)
        .filter(
            MarketingData.company_id == company_id,
            MarketingData.report_date >= start,
            MarketingData.report_date <= last,
        )
        .distinct()
        .all()
    )
    return {r.report_date for r in rows}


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


class AnalysisService:
    """기간 비교 집계 — 생성 시 받은 기업 범위 안에서만 계산한다.

    company_id 가 필수인 이유는 MarketingRepository 와 같다: 빠뜨린 호출부가
    조용히 타기업 숫자를 섞는 대신 그 자리에서 드러나게 한다.
    """

    def __init__(self, db: Session, company_id: int, breakdown_enabled: bool = True):
        """breakdown_enabled: 기여도 분해(기능 A)를 계산할지 — 기능 플래그
        is_change_factor_enabled 를 호출부가 읽어 넘긴다. 끄면 PeriodComparison 의
        breakdown 이 비어, 코멘트 프롬프트·메일이 기능 A 이전과 글자 하나까지 같다."""
        self.db = db
        self.company_id = company_id
        self.breakdown_enabled = breakdown_enabled

    @cached_property
    def _usual_revenue_cache(self) -> dict[tuple[int, int], frozenset[str]]:
        return {}

    def usual_revenue_media(self, year: int, month: int) -> frozenset[str]:
        """평소 매출이 잡히는 매체 — year-month 리포트 달까지의 월별 매출로 판정한다(A9).

        한 달만 보고는 "매출 0원"과 "매출 열을 안 모은 달"을 가릴 수 없어서, 이 목록이
        분해의 "매출 미수집" 판정 근거가 된다. 리포트 달 이후는 보지 않는다 — 기능 B 와 같은
        범위. 인스턴스(= 요청) 하나에서 리포트 달마다 한 번만 읽는다.
        """
        key = (year, month)
        if key not in self._usual_revenue_cache:
            end = month_bounds(year, month)[1]
            self._usual_revenue_cache[key] = usual_revenue_media(
                _query_monthly_revenue(self.db, self.company_id, end)
            )
        return self._usual_revenue_cache[key]

    def breakdown(
        self, year: int, month: int, base_year: int, base_month: int
    ) -> ChangeBreakdown | None:
        """(base_year, base_month) → (year, month) 기여도 분해. 데이터가 없는 달·기능이 꺼져
        있으면 None."""
        if not self.breakdown_enabled:
            return None
        result = self._isolated(
            "기여도 분해",
            lambda: build_breakdown(
                _query_kpis(self.db, base_year, base_month, self.company_id),
                _query_kpis(self.db, year, month, self.company_id),
                self.usual_revenue_media(year, month),
            ),
        )
        return self._with_change_starts(result, year, month, base_year, base_month)

    def _isolated[T](self, what: str, compute: Callable[[], T]) -> T | None:
        """기여도 분해(기능 A)는 부가 정보다 — 계산 코드가 실패해도 기간 비교·대시보드·코멘트·
        메일은 분해 없이(기능 A 이전과 같게) 나가야 한다. 실패는 로그로만 남긴다.

        DB 오류(SQLAlchemyError)는 삼키지 않고 올린다. 일시적인 오류라 같은 달을 다시 계산하면
        분해가 붙는데, 여기서 빼 버리면 프롬프트가 달라져 코멘트 캐시가 빗나간다 — 미리보기에서
        검토한 코멘트를 검토 안 한 새 코멘트로 덮어쓰고 메일로 보내게 된다. 그래서 코멘트·메일은
        예전처럼 실패(재시도)로 두고, 대시보드(/summary)만 라우터에서 DB 오류까지 격리한다.
        코드 오류는 같은 데이터면 매번 똑같이 나서 미리보기와 발송의 프롬프트가 같다.
        """
        try:
            return compute()
        except SQLAlchemyError:
            raise
        except Exception:
            logger.exception("%s 계산 실패 — 분해 없이 계속합니다 (company=%s)", what, self.company_id)
            return None

    def _with_change_starts(
        self,
        breakdown: ChangeBreakdown | None,
        year: int,
        month: int,
        base_year: int,
        base_month: int,
    ) -> ChangeBreakdown | None:
        """두 달이 붙어 있으면 상위 요인의 변화 시작일을 찾아 붙인다(A13)."""
        if breakdown is None:
            return None
        # 변화 시작일은 분해에 덧붙는 정보 — 찾다가 실패하면 시작일 없는 분해를 그대로 낸다
        found = self._isolated(
            "변화 시작일", lambda: self._find_change_starts(breakdown, year, month, base_year, base_month)
        )
        return breakdown if found is None else found

    def _find_change_starts(
        self,
        breakdown: ChangeBreakdown,
        year: int,
        month: int,
        base_year: int,
        base_month: int,
    ) -> ChangeBreakdown:
        window = change_start_window(year, month, base_year, base_month)
        media = top_cell_media(breakdown)
        if window is None or not media:
            return breakdown
        # 0으로 채우는 끝은 계정 합계를 믿을 수 있는 마지막 날까지 — 한 매체만 늦게 올라왔을 때
        # 그 며칠이 "일 광고비 → 0원"이라는 거짓 시작일이 되지 않게(기능 B 와 같은 기준)
        data_end = account_data_end(self.db, self.company_id)
        if data_end is None:
            return breakdown
        last = min(data_end, window[1] - timedelta(days=1))
        daily = _zero_fill(
            _query_daily(self.db, self.company_id, media, *window),
            _account_days(self.db, self.company_id, window[0], last),
            last,
        )
        return attach_change_starts(breakdown, daily)

    def available_periods(self) -> list[tuple[int, int]]:
        """데이터가 있는 (연, 월) 목록 — 오래된 순."""
        rows = (
            self.db.query(MarketingData.report_date)
            .filter(MarketingData.company_id == self.company_id)
            .distinct()
            .all()
        )
        return sorted({(r.report_date.year, r.report_date.month) for r in rows})

    def resolve_comment_periods(self, curr_year: int, curr_month: int) -> CommentPeriods:
        """코멘트가 비교할 전월·전년 동월을 정한다. 없으면 가장 가까운 보유 월로.

        - 전월: 달력상 전월에 데이터가 있으면 그 달. 없으면 당월보다 앞선 달 중
          가장 최근 달(= 직전 보유 월). 앞선 데이터가 아예 없으면 달력상 전월을
          그대로 쓴다(빈 비교 — 기존 동작과 같다).
        - 전년 동월: 정확히 1년 전 달이 있으면 그 달. 없으면 **전월보다 더 오래된**
          보유 월 중 1년 전과 가장 가까운 달. 전월과 겹치는 후보는 제외한다 —
          같은 달을 "전월"과 "전년 동월"로 두 번 보여주면 비교가 아니라 중복이다.
          후보가 없으면 None(프롬프트에서 YoY 블록 생략).
        """
        curr = _ordinal(curr_year, curr_month)
        available = {_ordinal(y, m) for y, m in self.available_periods()}

        calendar_prev = curr - 1
        if calendar_prev in available:
            prev, prev_is_exact = calendar_prev, True
        else:
            earlier = [o for o in available if o < curr]
            if earlier:
                prev, prev_is_exact = max(earlier), False
            else:
                prev, prev_is_exact = calendar_prev, True  # 대신할 달도 없다 — 빈 비교

        yoy_target = curr - 12
        yoy: int | None
        if yoy_target in available and yoy_target < prev:
            yoy, yoy_is_exact = yoy_target, True
        else:
            # 전월보다 오래된 달만 후보 — 거리가 같으면 더 오래된 쪽(작년에 가까운 쪽)
            candidates = [o for o in available if o < prev]
            if candidates:
                yoy = min(candidates, key=lambda o: (abs(o - yoy_target), o))
                yoy_is_exact = yoy == yoy_target
            else:
                yoy, yoy_is_exact = None, True

        prev_y, prev_m = _from_ordinal(prev)
        yoy_y, yoy_m = _from_ordinal(yoy) if yoy is not None else (None, None)
        return CommentPeriods(
            prev_year=prev_y,
            prev_month=prev_m,
            prev_is_exact=prev_is_exact,
            yoy_year=yoy_y,
            yoy_month=yoy_m,
            yoy_is_exact=yoy_is_exact,
        )

    def compare(
        self,
        curr_year: int,
        curr_month: int,
        prev_year: int,
        prev_month: int,
        prev2_year: int | None = None,
        prev2_month: int | None = None,
        yoy_year: int | None = None,
        yoy_month: int | None = None,
    ) -> PeriodComparison:
        """당월·전월·전전월 3개월을 비교한다.

        prev2 를 주지 않으면 전월의 직전 달로 잡는다. 전전월 데이터가 DB에 없으면
        has_prev2=False 가 되고, 코멘트 프롬프트는 3개월 블록을 생략해 2개월 비교로 돌아간다.

        yoy_year/yoy_month 를 주면 그 달(보통 전년 동월)과의 비교도 함께 채운다 —
        광고는 계절성이 강해 전월 비교만으로는 판단이 왜곡되기 때문이다. 주지 않으면
        has_yoy=False 로 기존과 완전히 같게 동작한다(리포트 메일 경로는 그대로).
        """
        if prev2_year is None or prev2_month is None:
            prev2_year, prev2_month = (
                (prev_year - 1, 12) if prev_month == 1 else (prev_year, prev_month - 1)
            )

        curr_map = _query_kpis(self.db, curr_year, curr_month, self.company_id)
        prev_map = _query_kpis(self.db, prev_year, prev_month, self.company_id)
        prev2_map = _query_kpis(self.db, prev2_year, prev2_month, self.company_id)
        yoy_requested = yoy_year is not None and yoy_month is not None
        yoy_map = (
            _query_kpis(self.db, yoy_year, yoy_month, self.company_id)
            if yoy_requested
            else {}
        )

        all_types = sorted(set(curr_map) | set(prev_map) | set(prev2_map) | set(yoy_map))
        by_media: list[MediaComparison] = []

        for ct in all_types:
            curr = curr_map.get(ct, MediaKPI(ct))
            prev = prev_map.get(ct, MediaKPI(ct))
            prev2 = prev2_map.get(ct, MediaKPI(ct))
            yoy = yoy_map.get(ct, MediaKPI(ct))

            cost_chg = _safe_pct(curr.cost, prev.cost)
            conv_chg = _safe_pct(curr.conversions, prev.conversions)
            rev_chg = _safe_pct(curr.revenue, prev.revenue)
            p_cost_chg = _safe_pct(prev.cost, prev2.cost)
            p_conv_chg = _safe_pct(prev.conversions, prev2.conversions)
            p_rev_chg = _safe_pct(prev.revenue, prev2.revenue)

            by_media.append(
                MediaComparison(
                    campaign_type=ct,
                    curr=curr,
                    prev=prev,
                    prev2=prev2,
                    yoy=yoy,
                    cost_chg=cost_chg,
                    conv_chg=conv_chg,
                    revenue_chg=rev_chg,
                    prev_cost_chg=p_cost_chg,
                    prev_conv_chg=p_conv_chg,
                    prev_revenue_chg=p_rev_chg,
                    yoy_cost_chg=_safe_pct(curr.cost, yoy.cost),
                    yoy_conv_chg=_safe_pct(curr.conversions, yoy.conversions),
                    yoy_revenue_chg=_safe_pct(curr.revenue, yoy.revenue),
                    cost_trend=_trend(cost_chg, p_cost_chg),
                    conv_trend=_trend(conv_chg, p_conv_chg),
                    revenue_trend=_trend(rev_chg, p_rev_chg),
                    prev2_missing=ct not in prev2_map,
                    yoy_missing=ct not in yoy_map,
                )
            )

        curr_cost = sum(k.cost for k in curr_map.values())
        prev_cost = sum(k.cost for k in prev_map.values())
        prev2_cost = sum(k.cost for k in prev2_map.values())
        # 소수 전환수가 그대로 흘러가면 프롬프트에 66.38000000000001 같은 값이 박힌다
        curr_conv = round(sum(k.conversions for k in curr_map.values()), 2)
        prev_conv = round(sum(k.conversions for k in prev_map.values()), 2)
        prev2_conv = round(sum(k.conversions for k in prev2_map.values()), 2)
        curr_rev = sum(k.revenue for k in curr_map.values())
        prev_rev = sum(k.revenue for k in prev_map.values())
        prev2_rev = sum(k.revenue for k in prev2_map.values())

        yoy_cost = sum(k.cost for k in yoy_map.values())
        yoy_conv = round(sum(k.conversions for k in yoy_map.values()), 2)
        yoy_rev = sum(k.revenue for k in yoy_map.values())

        cost_chg = _safe_pct(curr_cost, prev_cost)
        conv_chg = _safe_pct(curr_conv, prev_conv)
        rev_chg = _safe_pct(curr_rev, prev_rev)
        p_cost_chg = _safe_pct(prev_cost, prev2_cost)
        p_conv_chg = _safe_pct(prev_conv, prev2_conv)
        p_rev_chg = _safe_pct(prev_rev, prev2_rev)

        # "정확한 그 달"인지 — 달력 계산으로 판별한다. 대신한 달이면 프롬프트가
        # "전월"/"전년 동월" 대신 실제 연·월을 밝혀 말한다.
        prev_is_exact = _ordinal(prev_year, prev_month) == _ordinal(curr_year, curr_month) - 1
        yoy_is_exact = (
            yoy_requested
            and _ordinal(yoy_year, yoy_month) == _ordinal(curr_year, curr_month) - 12
        )

        return PeriodComparison(
            curr_year=curr_year,
            curr_month=curr_month,
            prev_year=prev_year,
            prev_month=prev_month,
            prev2_year=prev2_year,
            prev2_month=prev2_month,
            by_media=by_media,
            curr_cost=curr_cost,
            prev_cost=prev_cost,
            prev2_cost=prev2_cost,
            curr_conversions=curr_conv,
            prev_conversions=prev_conv,
            prev2_conversions=prev2_conv,
            curr_revenue=curr_rev,
            prev_revenue=prev_rev,
            prev2_revenue=prev2_rev,
            cost_chg=cost_chg,
            conv_chg=conv_chg,
            revenue_chg=rev_chg,
            prev_cost_chg=p_cost_chg,
            prev_conv_chg=p_conv_chg,
            prev_revenue_chg=p_rev_chg,
            cost_trend=_trend(cost_chg, p_cost_chg),
            conv_trend=_trend(conv_chg, p_conv_chg),
            revenue_trend=_trend(rev_chg, p_rev_chg),
            has_prev2=bool(prev2_map),
            yoy_year=yoy_year or 0,
            yoy_month=yoy_month or 0,
            yoy_cost=yoy_cost,
            yoy_conversions=yoy_conv,
            yoy_revenue=yoy_rev,
            yoy_cost_chg=_safe_pct(curr_cost, yoy_cost),
            yoy_conv_chg=_safe_pct(curr_conv, yoy_conv),
            yoy_revenue_chg=_safe_pct(curr_rev, yoy_rev),
            has_yoy=bool(yoy_map),
            prev_is_exact=prev_is_exact,
            yoy_is_exact=yoy_is_exact,
            breakdown=(
                self._with_change_starts(
                    self._isolated(
                        "전월 기여도 분해",
                        lambda: build_breakdown(
                            prev_map, curr_map, self.usual_revenue_media(curr_year, curr_month)
                        ),
                    ),
                    curr_year,
                    curr_month,
                    prev_year,
                    prev_month,
                )
                if self.breakdown_enabled
                else None
            ),
            yoy_breakdown=(
                self._isolated(
                    "전년 동월 기여도 분해",
                    lambda: build_breakdown(
                        yoy_map, curr_map, self.usual_revenue_media(curr_year, curr_month)
                    ),
                )
                if self.breakdown_enabled
                else None
            ),
        )
