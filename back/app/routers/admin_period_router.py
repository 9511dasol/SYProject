"""업로드된 마케팅 데이터의 연월별 관리 (관리자 전용).

지금까지 잘못 올린 데이터를 지우려면 DB를 직접 만지는 수밖에 없었다.
연월 단위로 무엇이 얼마나 쌓여 있는지 보고, 통째로 지울 수 있게 한다.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Path, status
from sqlalchemy.orm import Session

from app.core.security import get_db
from app.core.tenant import TenantContext, get_admin_tenant_context
from app.repositories.marketing_repo import (
    INTERACTIVE_WAIT_SECONDS,
    CompanyBusyError,
    MarketingRepository,
    company_write_lock,
)
from app.schemas.admin_period_schema import (
    BUDGET_MEDIA,
    MediaBudgetsResponse,
    MediaBudgetsUpdate,
    PeriodDeleteResponse,
    PeriodOverviewItem,
    PeriodOverviewResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin/periods", tags=["admin-periods"])


@router.get("", response_model=PeriodOverviewResponse)
def list_periods(
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_admin_tenant_context),
) -> PeriodOverviewResponse:
    items = MarketingRepository(db, ctx.company_id).list_period_overview()
    return PeriodOverviewResponse(
        items=[PeriodOverviewItem(**item) for item in items],
        total_rows=sum(item["row_count"] for item in items),
    )


@router.get("/{year}/{month}/budgets", response_model=MediaBudgetsResponse)
def get_media_budgets(
    year: int = Path(..., ge=2000, le=2999),
    month: int = Path(..., ge=1, le=12),
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_admin_tenant_context),
) -> MediaBudgetsResponse:
    """엑셀 summary '■ 매체별 예산'에 채울 값.

    해당 기간에 저장된 값이 없으면 그 이전 기간에서 이어받는다 — 어디서 왔는지는
    inherited_from 으로 알려준다.
    """
    budgets, source = MarketingRepository(db, ctx.company_id).get_media_budgets(year, month)
    return MediaBudgetsResponse(
        year=year,
        month=month,
        budgets=budgets,
        inherited_from=f"{source[0]}-{source[1]:02d}" if source else None,
        media=list(BUDGET_MEDIA),
    )


@router.put("/{year}/{month}/budgets", response_model=MediaBudgetsResponse)
def update_media_budgets(
    payload: MediaBudgetsUpdate,
    year: int = Path(..., ge=2000, le=2999),
    month: int = Path(..., ge=1, le=12),
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_admin_tenant_context),
) -> MediaBudgetsResponse:
    repo = MarketingRepository(db, ctx.company_id)
    try:
        repo.set_media_budgets(year, month, payload.budgets)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("매체별 예산 저장 실패: %d-%02d", year, month)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="저장하지 못했습니다. 잠시 후 다시 시도해 주세요.",
        ) from exc

    logger.info("관리자 %s 가 %d년 %d월 매체별 예산 수정", ctx.user.email, year, month)
    budgets, source = repo.get_media_budgets(year, month)
    return MediaBudgetsResponse(
        year=year,
        month=month,
        budgets=budgets,
        inherited_from=f"{source[0]}-{source[1]:02d}" if source else None,
        media=list(BUDGET_MEDIA),
    )


@router.delete("/{year}/{month}", response_model=PeriodDeleteResponse)
def delete_period(
    year: int = Path(..., ge=2000, le=2999),
    month: int = Path(..., ge=1, le=12),
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_admin_tenant_context),
) -> PeriodDeleteResponse:
    """해당 연월의 데이터 행·코멘트·엑셀 원본을 모두 삭제한다 (되돌릴 수 없음)."""
    repo = MarketingRepository(db, ctx.company_id)
    try:
        # 삭제와 커밋을 같은 잠금 안에서 — 커밋 전에 놓으면 그 사이 저장이 지울 행을 다시 읽는다
        with company_write_lock(ctx.company_id).hold(INTERACTIVE_WAIT_SECONDS):
            result = repo.delete_period(year, month)
            db.commit()
    except CompanyBusyError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="같은 계정의 다른 저장이 진행 중입니다. 잠시 후 다시 시도해 주세요.",
        ) from exc
    except Exception as exc:
        db.rollback()
        logger.exception("기간 삭제 실패: %d-%02d", year, month)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="삭제하지 못했습니다. 잠시 후 다시 시도해 주세요.",
        ) from exc

    if not result["deleted_rows"] and not result["deleted_meta"]:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="해당 기간에 삭제할 데이터가 없습니다."
        )

    logger.info(
        "관리자 %s 가 %d년 %d월 데이터 삭제 (행 %d건)",
        ctx.user.email, year, month, result["deleted_rows"],
    )
    return PeriodDeleteResponse(
        year=year,
        month=month,
        message=f"{year}년 {month}월 데이터 {result['deleted_rows']}건을 삭제했습니다.",
        **result,
    )
