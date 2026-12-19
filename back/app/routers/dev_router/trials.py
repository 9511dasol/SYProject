"""/api/dev/trials* — 체험 샌드박스 발급과 기간 연장 엔드포인트.

prefix·tags 는 패키지(__init__)의 상위 router 가 붙인다.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import get_db, require_dev, validate_password_policy
from app.core.tenant import log_audit
from app.models.user_model import User
from app.repositories.user_repo import UserRepository
from app.routers.dev_router._common import _get_company, _integrity_error
from app.schemas.dev_schema import CompanyOut, TrialCreate, TrialExtend, TrialOut
from app.services import trial_service

router = APIRouter()


# ── 체험 계정 ─────────────────────────────────────────────────────────────────


@router.post("/trials", response_model=TrialOut, status_code=status.HTTP_201_CREATED)
def create_trial(
    body: TrialCreate,
    db: Session = Depends(get_db),
    dev: User = Depends(require_dev),
) -> TrialOut:
    """체험 샌드박스 발급 — 기업+계정+샘플 데이터+소액 예산이 한 번에 만들어진다.

    응답의 password 는 이 자리에서만 노출된다(서버에는 해시만 남는다).
    """
    if body.password is not None:
        validate_password_policy(body.password)
    if body.email is not None and UserRepository(db).get_by_email(body.email) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="이미 가입된 이메일입니다.")

    try:
        result = trial_service.create_trial(
            db,
            days=body.days,
            company_name=body.company_name,
            email=body.email,
            password=body.password,
        )
    except IntegrityError as exc:
        db.rollback()
        raise _integrity_error(exc, what="체험 발급") from None

    log_audit(
        db, actor=dev, action="trial.create", target_type="company",
        target_id=str(result["company_id"]), company_id=result["company_id"],
        detail={"days": body.days, "email": result["email"]},
    )
    return TrialOut(**result)


@router.patch("/trials/{company_id}", response_model=CompanyOut)
def extend_trial(
    company_id: int,
    body: TrialExtend,
    db: Session = Depends(get_db),
    dev: User = Depends(require_dev),
) -> CompanyOut:
    """체험 기간 연장 — 지금부터 days 일 뒤로 만료를 다시 잡는다."""
    company = _get_company(db, company_id)
    if not company.is_trial:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="체험 기업이 아닙니다.")

    trial_service.extend_trial(db, company, body.days)

    log_audit(
        db, actor=dev, action="trial.extend", target_type="company",
        target_id=str(company_id), company_id=company_id,
        detail={"days": body.days, "expires_at": company.expires_at.isoformat()},
    )
    return CompanyOut.model_validate(company)
