from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from app.services.insight import wording
from app.services.insight.change_start import ChangeStart
from app.services.insight.decomposition import Cell, Factor, Target, TargetReason

if TYPE_CHECKING:
    from app.services.analysis_service import ChangeBreakdown
    from app.services.insight.seasonal import SeasonalAdjustment
    from app.services.usual_range_service import MetricRange


class MediaDailyRow(BaseModel):
    date: str
    impressions: float
    clicks: float
    cost: float
    ctr: float
    cpc: float
    total_conv: float
    conv_rate: float
    conv_cost: float
    signup: float
    purchase: float
    revenue: float
    apply: float
    roas: float


class MediaSummary(BaseModel):
    label: str
    impressions: float
    clicks: float
    cost: float
    ctr: float
    cpc: float
    total_conv: float
    signup: float
    purchase: float
    revenue: float
    apply: float
    roas: float


class RowDiff(BaseModel):
    added: list[str] = []    # "YYYY-MM-DD" 형식
    updated: list[str] = []


class ChangeStartOut(BaseModel):
    """요인의 변화 시작일(A13)과 고객사 확인 질문(A14). 계단 변화가 뚜렷할 때만 있다."""

    day: date  # 이날부터 달라졌다
    before: float  # 앞 구간 수준(요인 단위 — 비율·원)
    after: float
    text: str  # "9월 28일부터 약 4.5% → 0.79%"
    question: str  # "9월 28일 전후로 구글DA 캠페인의 소재·타겟·노출 위치를 바꾸셨나요?"
    history_hint: str  # 그 날짜를 찾아볼 매체 메뉴 — "Google Ads › 캠페인 › 변경 내역"


class DecompositionCell(BaseModel):
    """매체 × 요인 한 칸. amount 는 분해 대상 단위(target 이 revenue 면 원, conversions 면 건)."""

    media: str
    factor: Factor
    label: str  # "노출 단가" 등 화면 표시 이름
    amount: float
    small_sample: bool  # 표본 적음 — 상위 요인(drags·supports)에서 빠진다
    change_start: ChangeStartOut | None = None  # 상위 요인만, 찾았을 때만


class RoasSplitOut(BaseModel):
    """ROAS 증감 = mix(배분) + rate(효율) + unallocated. 값은 비율(1.0 = 100%)."""

    prev_roas: float
    curr_roas: float
    mix: float
    rate: float
    unallocated: float


class Decomposition(BaseModel):
    """비교 달 → 대상 달 증감의 기여도 분해(기능 A). cells 의 amount 합 = change."""

    target: Target
    reason: TargetReason | None = None
    notice: str | None = None  # 전환수 기준으로 바꾼 경우 화면 안내 문구
    # 비교 기준 달 자체가 평소 범위 밖이었을 때의 안내(A12) — 기능 B 가 켜져 있을 때만 채운다
    base_note: str | None = None
    not_collected_media: list[str] = []  # 매출 미수집으로 판정된 매체
    prev_total: float
    curr_total: float
    change: float
    cells: list[DecompositionCell]
    inflow: float  # 유입 묶음(광고비·노출 단가·클릭률) 합
    click_value: float  # 클릭 가치 묶음(전환율·객단가·클릭당 매출) 합
    other: float  # 신규·중단·ROAS 등 묶음 밖 칸 합
    drags: list[DecompositionCell]  # 끌어내린 요인 상위 3
    supports: list[DecompositionCell]  # 받쳐 준 요인 상위 2
    roas: RoasSplitOut | None = None  # 매출 기준 분해일 때만

    @classmethod
    def from_breakdown(cls, breakdown: ChangeBreakdown) -> Decomposition:
        d = breakdown.decomposition
        starts = breakdown.change_starts

        def _cell(c: Cell) -> DecompositionCell:
            return _cell_out(c, starts.get((c.media, c.factor)))

        inflow, click_value, other = d.group_totals()
        r = breakdown.roas
        return cls(
            target=d.target,
            reason=d.reason,
            notice=d.notice,
            not_collected_media=list(d.not_collected_media),
            prev_total=d.prev_total,
            curr_total=d.curr_total,
            change=d.change,
            cells=[_cell(c) for c in d.cells],
            inflow=inflow,
            click_value=click_value,
            other=other,
            drags=[_cell(c) for c in d.drags()],
            supports=[_cell(c) for c in d.supports()],
            roas=(
                RoasSplitOut(
                    prev_roas=r.prev_roas,
                    curr_roas=r.curr_roas,
                    mix=r.mix,
                    rate=r.rate,
                    unallocated=r.unallocated,
                )
                if r
                else None
            ),
        )


def _cell_out(c: Cell, start: ChangeStart | None) -> DecompositionCell:
    return DecompositionCell(
        media=c.media,
        factor=c.factor,
        label=c.label,
        amount=c.amount,
        small_sample=c.small_sample,
        change_start=(
            ChangeStartOut(
                day=start.day,
                before=start.before,
                after=start.after,
                text=wording.change_start_text(c.factor, start),
                question=wording.confirm_question(c.media, c.factor, start),
                history_hint=wording.change_history_hint(c.media),
            )
            if start
            else None
        ),
    )


# ── 평소 범위·계절 보정 (기능 B · B5) ──────────────────────────────────────────


class UsualRangeEvent(BaseModel):
    """평소 범위를 벗어난 사건 — start 는 수준이 바뀐 날(추정), end 는 마지막으로 판정된 날."""

    start: date
    detected: date
    end: date
    direction: Literal[1, -1]
    mean_z: float
    ongoing: bool  # 이 달 마지막 판정일까지 이어지는가


class UsualRangeDay(BaseModel):
    """일별 차트 띠 한 칸. 기준선을 못 만든 날은 low·high 가 None."""

    day: date
    low: float | None
    high: float | None
    outlier: bool


class MetricUsualRange(BaseModel):
    """계정 전체 지표 하나의 이 달 평소 범위 판정."""

    metric: Literal["cost", "clicks", "revenue", "cvr", "roas"]
    status: Literal["in", "out", "insufficient"]
    text: str  # "11월 18일부터 평소보다 높음"
    events: list[UsualRangeEvent]
    band: list[UsualRangeDay]  # 비율 지표(cvr·roas)는 빈 목록 — 하루 비율은 잡음이 커 띠를 그리지 않는다

    @classmethod
    def from_range(cls, r: MetricRange) -> MetricUsualRange:
        return cls(
            metric=r.metric,
            status=r.status,
            text=wording.usual_range_text(r.status, r.events, r.ongoing),
            events=[
                UsualRangeEvent(
                    start=e.start,
                    detected=e.detected,
                    end=e.end,
                    direction=e.direction,
                    mean_z=e.mean_z,
                    ongoing=r.ongoing(e),
                )
                for e in r.events
            ],
            band=[UsualRangeDay(day=b.day, low=b.low, high=b.high, outlier=b.outlier) for b in r.band],
        )


class SeasonalOut(BaseModel):
    """전월 대비 변화의 계절 보정 — 표본 1~2개면 grade=reference(참고)."""

    metric: Literal["impressions", "clicks", "cost", "total_conv", "revenue"]
    actual: float
    expected: float
    adjusted: float
    samples: int
    grade: Literal["reference", "judged"]
    in_usual_range: bool | None  # 판정 등급일 때만
    usual_low: float  # 과거 같은 시기 변화율 최소
    usual_high: float  # 최대
    text: str

    @classmethod
    def from_adjustment(cls, metric: str, s: SeasonalAdjustment) -> SeasonalOut:
        low, high = s.usual_range
        return cls(
            metric=metric,
            actual=s.actual,
            expected=s.expected,
            adjusted=s.adjusted,
            samples=len(s.samples),
            grade=s.grade.value,
            in_usual_range=s.in_usual_range,
            usual_low=low,
            usual_high=high,
            text=wording.seasonal_text(wording.METRIC_NAMES[metric], s),
        )


class ComparePeriod(BaseModel):
    """기간 비교(MoM·YoY)용 다른 달의 전체 합계. 그 달 데이터가 없으면 응답에서 None."""

    year: int
    month: int
    label: str               # "25년 10월"
    total: MediaSummary
    # 이 달 → 조회한 달 증감의 기여도 분해. 두 달 모두 데이터가 있을 때만 채운다.
    decomposition: Decomposition | None = None
    # 이 달 → 조회한 달 변화의 계절 보정 (전월 비교에만). 기능 B 플래그가 꺼져 있으면 빈 목록.
    seasonal: list[SeasonalOut] = []


class ReportResponse(BaseModel):
    period: str
    total: MediaSummary
    by_media: list[MediaSummary]
    daily: dict[str, list[MediaDailyRow]]
    comment: str = ""
    comment_updated_at: datetime | None = None
    diff: dict[str, RowDiff] = {}
    undo_id: str = ""
    compare_mom: ComparePeriod | None = None   # 전월
    compare_yoy: ComparePeriod | None = None   # 전년동월
    # 계정 전체 광고비·클릭·매출의 이 달 평소 범위 판정. 기능 B 플래그가 꺼져 있으면 빈 목록.
    usual_range: list[MetricUsualRange] = []


class RowUpsertBody(BaseModel):
    report_date: str          # "YYYY-MM-DD"
    campaign_type: str
    impressions: int = 0
    clicks: int = 0
    cost: float = 0.0
    conversions: int = 0
    conversion_revenue: float = 0.0
    signup: float = 0.0
    purchase: float = 0.0
    apply: float = 0.0


class TaskStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class AnalysisResponse(BaseModel):
    status: str
    message: str
    processed_rows: int
    ai_comment: str


class UploadTaskResponse(BaseModel):
    task_id: str
    status: TaskStatus
    message: str


class TaskStatusResponse(BaseModel):
    task_id: str
    status: TaskStatus
    processed_rows: int | None = None
    ai_comment: str | None = None
    error: str | None = None
