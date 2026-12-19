"""감사 로그(audit_logs) 조회 저장소.

dev 감사 로그 화면의 거르기(기업·행위)와 페이지 나누기 조회를 맡는다. 기록 쪽은
app.core.tenant.log_audit 가 한다.
"""

from sqlalchemy.orm import Session

from app.models.audit_log_model import AuditLog


class AuditLogRepository:
    def __init__(self, db: Session):
        self.db = db

    def list(
        self, company_id: int | None, action: str | None, limit: int, offset: int
    ) -> tuple[list[AuditLog], int]:
        """최신순(created_at desc, id desc) 한 페이지와 거르기 조건에 맞는 전체 건수."""
        query = self.db.query(AuditLog)
        if company_id is not None:
            query = query.filter(AuditLog.company_id == company_id)
        if action:
            query = query.filter(AuditLog.action == action)

        total = query.count()
        items = (
            query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )
        return items, total
