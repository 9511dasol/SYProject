"""/api/dev/audit-logs — 감사 로그를 기업·행위로 걸러 최신순으로 보는 엔드포인트.

prefix·tags 는 패키지(__init__)의 상위 router 가 붙인다.
"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.security import get_db, require_dev
from app.models.user_model import User
from app.repositories.audit_log_repo import AuditLogRepository
from app.schemas.dev_schema import AuditLogListResponse, AuditLogOut

router = APIRouter()


# ── 감사 로그 ─────────────────────────────────────────────────────────────────


@router.get("/audit-logs", response_model=AuditLogListResponse)
def list_audit_logs(
    company_id: int | None = Query(None, description="대상 기업으로 거르기"),
    action: str | None = Query(None, description="행위 종류로 거르기 (예: user.create)"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    _dev: User = Depends(require_dev),
) -> AuditLogListResponse:
    items, total = AuditLogRepository(db).list(company_id, action, limit, offset)
    return AuditLogListResponse(
        items=[AuditLogOut.model_validate(log) for log in items], total=total
    )
