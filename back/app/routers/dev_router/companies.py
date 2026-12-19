"""/api/dev/companies* — 기업 목록·생성·정지/재개·AI 예산·admin 발급·체험 기업 물리 삭제 엔드포인트.

prefix·tags 는 패키지(__init__)의 상위 router 가 붙인다.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import get_db, require_dev
from app.core.tenant import log_audit
from app.models.company_model import Company
from app.models.user_model import User
from app.repositories.ai_usage_budget_repo import AIUsageBudgetRepository
from app.routers._account import create_account
from app.routers.dev_router._common import _get_company, _integrity_error
from app.schemas.dev_schema import (
    AdminIssueRequest,
    CompanyActiveUpdate,
    CompanyBudgetUpdate,
    CompanyCreate,
    CompanyListResponse,
    CompanyOut,
    DevUserOut,
)
from app.services import trial_service
from app.services.company_overview import company_stats

router = APIRouter()


# ── 기업 관리 ─────────────────────────────────────────────────────────────────


@router.get("/companies", response_model=CompanyListResponse)
def list_companies(
    db: Session = Depends(get_db),
    _dev: User = Depends(require_dev),
) -> CompanyListResponse:
    """기업 목록 + 기업별 현황(계정 수·admin·이번 달 토큰 사용량·예산)을 한 번에."""
    companies = db.query(Company).order_by(Company.id).all()
    user_counts, admin_emails, budgets, month_usage = company_stats(db)

    items = [
        CompanyOut(
            id=c.id,
            name=c.name,
            is_active=c.is_active,
            is_trial=c.is_trial,
            expires_at=c.expires_at,
            created_at=c.created_at,
            user_count=int(user_counts.get(c.id, 0)),
            admin_email=admin_emails.get(c.id),
            monthly_token_budget=int(budgets.get(c.id, 0)),
            month_tokens_used=int(month_usage.get(c.id, 0)),
        )
        for c in companies
    ]
    return CompanyListResponse(items=items, total=len(items))


@router.post("/companies", response_model=CompanyOut, status_code=status.HTTP_201_CREATED)
def create_company(
    body: CompanyCreate,
    db: Session = Depends(get_db),
    dev: User = Depends(require_dev),
) -> CompanyOut:
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="기업명을 입력해 주세요.")

    company = Company(name=name)
    db.add(company)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise _integrity_error(exc, what="기업 생성") from None
    db.refresh(company)

    log_audit(
        db, actor=dev, action="company.create", target_type="company",
        target_id=str(company.id), company_id=company.id, detail={"name": name},
    )
    return CompanyOut.model_validate(company)


@router.patch("/companies/{company_id}/active", response_model=CompanyOut)
def update_company_active(
    company_id: int,
    body: CompanyActiveUpdate,
    db: Session = Depends(get_db),
    dev: User = Depends(require_dev),
) -> CompanyOut:
    """기업 정지/재개 — 정지하면 소속 계정 전원이 즉시(매 요청 검사) 차단된다."""
    company = _get_company(db, company_id)
    company.is_active = body.is_active
    db.commit()
    db.refresh(company)

    log_audit(
        db, actor=dev, action="company.active_change", target_type="company",
        target_id=str(company_id), company_id=company_id,
        detail={"is_active": body.is_active},
    )
    return CompanyOut.model_validate(company)


@router.patch("/companies/{company_id}/budget", response_model=CompanyOut)
def update_company_budget(
    company_id: int,
    body: CompanyBudgetUpdate,
    db: Session = Depends(get_db),
    dev: User = Depends(require_dev),
) -> CompanyOut:
    company = _get_company(db, company_id)
    AIUsageBudgetRepository(db).set(company_id, body.monthly_token_budget)

    log_audit(
        db, actor=dev, action="budget.set", target_type="budget",
        target_id=str(company_id), company_id=company_id,
        detail={"monthly_token_budget": body.monthly_token_budget},
    )
    out = CompanyOut.model_validate(company)
    out.monthly_token_budget = body.monthly_token_budget
    return out


@router.post(
    "/companies/{company_id}/admin",
    response_model=DevUserOut,
    status_code=status.HTTP_201_CREATED,
)
def issue_company_admin(
    company_id: int,
    body: AdminIssueRequest,
    db: Session = Depends(get_db),
    dev: User = Depends(require_dev),
) -> DevUserOut:
    """기업의 admin 계정 발급 — 기업당 1개는 DB(partial unique)가 강제한다."""
    _get_company(db, company_id)
    user = create_account(
        db, email=body.email, password=body.password, name=body.name,
        role="admin", company_id=company_id,
    )

    log_audit(
        db, actor=dev, action="user.create", target_type="user",
        target_id=str(user.id), company_id=company_id,
        detail={"email": user.email, "role": "admin"},
    )
    return DevUserOut.model_validate(user)


@router.delete("/companies/{company_id}")
def delete_company(
    company_id: int,
    db: Session = Depends(get_db),
    dev: User = Depends(require_dev),
) -> dict:
    """체험 기업 물리 삭제. 실기업은 정지(soft)만 가능하다 — 400."""
    company = _get_company(db, company_id)
    if not company.is_trial:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="실기업은 삭제할 수 없습니다. 정지(비활성화)를 사용하세요.",
        )

    name = company.name
    trial_service.delete_company_cascade(db, company_id)
    db.commit()

    log_audit(
        db, actor=dev, action="trial.delete", target_type="company",
        target_id=str(company_id), company_id=company_id, detail={"name": name},
    )
    return {"message": f"체험 기업 '{name}' 을 삭제했습니다."}
