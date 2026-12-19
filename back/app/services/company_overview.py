"""dev 기업 목록 화면에 붙는 기업별 현황 집계를 조회하는 모듈.

계정 수·admin 이메일·월 토큰 예산·이번 달 토큰 사용량을 기업 id 기준 dict 로 한 번에
모아 돌려준다. 응답 조립은 라우터가 한다.
"""

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.ai_budget import current_month_start
from app.models.ai_tool_usage_log_model import AIToolUsageLog
from app.models.ai_usage_budget_model import AIUsageBudget
from app.models.user_model import User


def company_stats(db: Session) -> tuple[dict, dict, dict, dict]:
    """(계정 수, admin 이메일, 월 토큰 예산, 이번 달 토큰 사용량) — 모두 company_id 기준 dict."""
    user_counts = dict(
        db.query(User.company_id, func.count(User.id))
        .filter(User.company_id.isnot(None))
        .group_by(User.company_id)
        .all()
    )
    admin_emails = dict(
        db.query(User.company_id, User.email).filter(User.role == "admin").all()
    )
    budgets = dict(
        db.query(AIUsageBudget.company_id, AIUsageBudget.monthly_token_budget).all()
    )
    month_usage = dict(
        db.query(
            AIToolUsageLog.company_id,
            func.coalesce(func.sum(AIToolUsageLog.total_tokens), 0),
        )
        .filter(AIToolUsageLog.created_at >= current_month_start())
        .group_by(AIToolUsageLog.company_id)
        .all()
    )
    return user_counts, admin_emails, budgets, month_usage
