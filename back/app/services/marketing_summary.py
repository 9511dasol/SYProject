"""대시보드 요약(/api/marketing/summary) 조립 — 그 달 리포트 + 기간 비교 + 분석.

리포트(매체별 KPI)에 전월(MoM)·전년동월(YoY) 비교 블록을 붙이고, 기능이 켜져 있으면
기여도 분해(기능 A)·평소 범위와 계절 보정(기능 B)을 더한다. 분석은 부가 정보라 실패해도
그 부분만 빼고 응답한다(_isolated_analysis).
"""

import logging
from contextlib import contextmanager

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.feature_flags import CHANGE_FACTOR_FLAG, USUAL_RANGE_FLAG, is_feature_enabled
from app.core.periods import period_label, previous_month
from app.models.marketing_model import derived_kpis, month_bounds
from app.repositories.marketing_repo import MarketingRepository
from app.schemas.marketing_schema import (
    ComparePeriod,
    Decomposition,
    MediaSummary,
    MetricUsualRange,
    ReportResponse,
    SeasonalOut,
)
from app.services.analysis_service import AnalysisService
from app.services.insight.wording import base_month_text
from app.services.marketing_report import build_report, db_rows_to_media_kpis
from app.services.usual_range_service import (
    account_data_end,
    base_month_spans,
    partial_months,
    query_daily_totals,
    query_revenue_not_collected_months,
    seasonal_adjustments,
    usual_ranges,
)

logger = logging.getLogger(__name__)


def build_summary(db: Session, company_id: int, year: int, month: int) -> ReportResponse:
    """특정 연월의 대시보드 요약 — preview 리포트와 같은 모양에 비교·분석을 더한다."""
    repo = MarketingRepository(db, company_id)
    rows = repo.get_rows_by_period(year, month)
    report = build_report(db_rows_to_media_kpis(rows), period_label(year, month))
    report_dict = report.model_dump()
    report_dict['comment'], report_dict['comment_updated_at'] = repo.get_comment_meta(year, month)

    # 기간 비교 블록 — 전월(MoM)·전년동월(YoY). 해당 달 데이터가 없으면 None 그대로.
    mom_year, mom_month = previous_month(year, month)
    analysis = AnalysisService(
        db, company_id, breakdown_enabled=is_feature_enabled(db, CHANGE_FACTOR_FLAG)
    )
    for key, (cy, cm) in (("compare_mom", (mom_year, mom_month)), ("compare_yoy", (year - 1, month))):
        block = _compare_period(repo, cy, cm)
        if block is not None:
            # 기여도 분해 — '평소 매출 매체' 목록(analysis.usual_revenue_media, 리포트 달까지)으로
            # 매출 미수집 달을 가린다(A9). 계산은 코멘트·메일과 같은 함수 한 곳.
            # 분석은 부가 정보라 실패해도 비교 블록·대시보드는 그대로 낸다(_isolated_analysis).
            with _isolated_analysis(db, "기여도 분해", company_id):
                breakdown = analysis.breakdown(year, month, cy, cm)
                if breakdown is not None:
                    block.decomposition = Decomposition.from_breakdown(breakdown)
        report_dict[key] = block

    # 평소 범위·계절 보정(기능 B) — 계정 전체만. 일별 이력 한 번 읽어 둘 다 계산한다.
    if is_feature_enabled(db, USUAL_RANGE_FLAG) and rows:
        with _isolated_analysis(db, "평소 범위·계절 보정", company_id) as failed:
            _attach_usual_range(
                db, company_id, year, month, mom_year, mom_month, report_dict
            )
        if failed:
            report_dict["usual_range"] = []
            if report_dict["compare_mom"] is not None:
                report_dict["compare_mom"].seasonal = []
    return ReportResponse(**report_dict)


def _compare_period(repo: MarketingRepository, year: int, month: int) -> ComparePeriod | None:
    """MoM·YoY 비교 블록 — 해당 연월 합계를 MediaSummary 모양으로. 데이터가 없으면 None.

    파생지표(CTR·CPC·ROAS)는 derived_kpis 단일 출처를 쓴다 — 전환수도
    get_period_totals 가 resolve_total_conv 를 거치므로 당월 리포트와 기준이 일치한다.
    """
    t = repo.get_period_totals(year, month)
    if t is None:
        return None
    imp, clk, cost = t["impressions"], t["clicks"], t["cost"]
    kpis = derived_kpis(impressions=imp, clicks=clk, cost=cost, revenue=t["revenue"])
    total = MediaSummary(
        label=period_label(year, month),
        impressions=imp,
        clicks=clk,
        cost=cost,
        ctr=kpis.ctr,
        cpc=kpis.cpc,
        total_conv=t["conversions"],
        signup=t["signup"],
        purchase=t["purchase"],
        revenue=t["revenue"],
        apply=t["apply"],
        roas=kpis.roas,
    )
    return ComparePeriod(year=year, month=month, label=period_label(year, month), total=total)


class _AnalysisFailure:
    """_isolated_analysis 가 돌려주는 표시 — 블록 안에서 예외가 났으면 참."""

    def __init__(self) -> None:
        self.failed = False

    def __bool__(self) -> bool:
        return self.failed


@contextmanager
def _isolated_analysis(db: Session, what: str, company_id: int):
    """분석(기능 A·B)은 대시보드의 부가 정보다 — 실패해도 KPI·기간 비교는 그대로 낸다.

    예외는 로그로만 남기고 삼킨다. DB 오류였으면 세션을 되돌린다 — PostgreSQL 은 오류 난
    트랜잭션의 다음 쿼리를 모두 거부해서, 그대로 두면 뒤따르는 조회까지 실패한다(이 경로는
    읽기만 하므로 되돌려도 잃는 것이 없다).
    """
    outcome = _AnalysisFailure()
    try:
        yield outcome
    except Exception as exc:
        outcome.failed = True
        logger.exception("%s 계산 실패 — 그 부분만 빼고 응답합니다 (company=%s)", what, company_id)
        if isinstance(exc, SQLAlchemyError):
            db.rollback()


def _attach_usual_range(
    db: Session, company_id: int, year: int, month: int, mom_year: int, mom_month: int, report_dict: dict
) -> None:
    """평소 범위(usual_range)와 전월 비교의 계절 보정(compare_mom.seasonal)을 report_dict 에 채운다."""
    month_end = month_bounds(year, month)[1]
    # 계정 합계를 믿을 수 있는 마지막 날 — 늦게 올라온 매체 앞에서 자르고, 지난달이
    # "진행 중인 달"인지도 이 날로 가린다
    data_end = account_data_end(db, company_id)
    daily = query_daily_totals(db, company_id, month_end, data_end=data_end)
    # 매출 미수집 달(B10) — ROAS 판정과 매출 계절 보정이 같이 쓴다
    not_collected = query_revenue_not_collected_months(db, company_id, month_end)
    report_dict["usual_range"] = [
        MetricUsualRange.from_range(r)
        for r in usual_ranges(daily, year, month, revenue_not_collected=not_collected)
    ]
    if report_dict["compare_mom"] is not None:
        report_dict["compare_mom"].seasonal = [
            SeasonalOut.from_adjustment(metric, s)
            for metric, s in seasonal_adjustments(
                daily,
                (year, month),
                (mom_year, mom_month),
                # 매출 미수집 달은 매출 표본에서 뺀다 (B10)
                revenue_not_collected=not_collected,
                data_end=data_end,
            ).items()
        ]

    # 비교 기준 달 자체가 평소 범위 밖이었는지(A12) — "매출이 왜 변했나" 카드 첫 줄 안내.
    # 안내 한 줄이라 실패해도 평소 범위·계절 보정은 그대로 둔다(따로 격리).
    in_progress = (year, month) in partial_months(daily, data_end)
    for key, base in (("compare_mom", (mom_year, mom_month)), ("compare_yoy", (year - 1, month))):
        block = report_dict[key]
        d = block.decomposition if block is not None else None
        if d is None:
            continue
        with _isolated_analysis(db, "비교 기준 달 평소 범위", company_id):
            spans = base_month_spans(
                daily,
                d.target,
                *base,
                # 기준 달 말까지의 기록으로 판정 — 그 달 리포트의 매출 배지와 같은 판정
                revenue_not_collected=query_revenue_not_collected_months(
                    db, company_id, month_bounds(*base)[1]
                ),
            )
            if spans:
                metric = "revenue" if d.target == "revenue" else "total_conv"
                d.base_note = base_month_text(
                    metric, block.label, spans, d.change, in_progress=in_progress
                )
