"""/api/dev/users* — 전 기업 계정의 조회·생성·역할/활성 변경·잠금 해제·프로필·비밀번호 초기화·삭제 엔드포인트.

prefix·tags 는 패키지(__init__)의 상위 router 가 붙인다.
"""

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.security import get_db, require_dev, validate_password_policy
from app.core.tenant import log_audit
from app.models.user_model import User
from app.repositories.user_repo import UserRepository
from app.routers._account import change_role, create_account, ensure_email_available
from app.routers.dev_router._common import _get_company, _get_user
from app.schemas.dev_schema import (
    DevUserActiveUpdate,
    DevUserCreate,
    DevUserOut,
    DevUserPasswordReset,
    DevUserProfileUpdate,
    DevUserRoleUpdate,
)

router = APIRouter()


# ── 계정 관리 (전 기업) ───────────────────────────────────────────────────────


@router.get("/users", response_model=list[DevUserOut])
def list_users(
    company_id: int | None = Query(None, description="지정하면 그 기업 소속만"),
    db: Session = Depends(get_db),
    _dev: User = Depends(require_dev),
) -> list[DevUserOut]:
    repo = UserRepository(db)
    users = repo.list_by_company(company_id) if company_id is not None else repo.list_all()
    return [DevUserOut.model_validate(u) for u in users]


@router.post("/users", response_model=DevUserOut, status_code=status.HTTP_201_CREATED)
def create_user(
    body: DevUserCreate,
    db: Session = Depends(get_db),
    dev: User = Depends(require_dev),
) -> DevUserOut:
    _get_company(db, body.company_id)
    user = create_account(
        db, email=body.email, password=body.password, name=body.name,
        role=body.role, company_id=body.company_id,
    )

    log_audit(
        db, actor=dev, action="user.create", target_type="user",
        target_id=str(user.id), company_id=body.company_id,
        detail={"email": user.email, "role": body.role},
    )
    return DevUserOut.model_validate(user)


@router.patch("/users/{user_id}/role", response_model=DevUserOut)
def update_user_role(
    user_id: int,
    body: DevUserRoleUpdate,
    db: Session = Depends(get_db),
    dev: User = Depends(require_dev),
) -> DevUserOut:
    user = _get_user(db, user_id)
    before = user.role
    change_role(UserRepository(db), user, body.role)

    log_audit(
        db, actor=dev, action="user.role_change", target_type="user",
        target_id=str(user_id), company_id=user.company_id,
        detail={"before": before, "after": body.role},
    )
    return DevUserOut.model_validate(user)


@router.patch("/users/{user_id}/active", response_model=DevUserOut)
def update_user_active(
    user_id: int,
    body: DevUserActiveUpdate,
    db: Session = Depends(get_db),
    dev: User = Depends(require_dev),
) -> DevUserOut:
    user = _get_user(db, user_id)
    UserRepository(db).set_active(user, body.is_active)

    log_audit(
        db, actor=dev, action="user.active_change", target_type="user",
        target_id=str(user_id), company_id=user.company_id,
        detail={"is_active": body.is_active},
    )
    return DevUserOut.model_validate(user)


@router.patch("/users/{user_id}/unlock", response_model=DevUserOut)
def unlock_user(
    user_id: int,
    db: Session = Depends(get_db),
    dev: User = Depends(require_dev),
) -> DevUserOut:
    """로그인 연속 실패 잠금 해제."""
    user = _get_user(db, user_id)
    user.failed_login_attempts = 0
    user.locked_until = None
    db.commit()
    db.refresh(user)

    log_audit(
        db, actor=dev, action="user.unlock", target_type="user",
        target_id=str(user_id), company_id=user.company_id,
    )
    return DevUserOut.model_validate(user)


@router.patch("/users/{user_id}/profile", response_model=DevUserOut)
def update_user_profile(
    user_id: int,
    body: DevUserProfileUpdate,
    db: Session = Depends(get_db),
    dev: User = Depends(require_dev),
) -> DevUserOut:
    user = _get_user(db, user_id)
    repo = UserRepository(db)

    if body.email is not None and body.email != user.email:
        ensure_email_available(repo, body.email, detail="이미 사용 중인 이메일입니다.")

    updated = repo.update_profile(user, name=body.name, email=body.email)
    log_audit(
        db, actor=dev, action="user.profile_change", target_type="user",
        target_id=str(user_id), company_id=user.company_id,
    )
    return DevUserOut.model_validate(updated)


@router.post("/users/{user_id}/reset-password", status_code=status.HTTP_204_NO_CONTENT)
def reset_user_password(
    user_id: int,
    body: DevUserPasswordReset,
    db: Session = Depends(get_db),
    dev: User = Depends(require_dev),
):
    validate_password_policy(body.new_password)
    user = _get_user(db, user_id)
    UserRepository(db).update_password(user, body.new_password)

    log_audit(
        db, actor=dev, action="user.password_reset", target_type="user",
        target_id=str(user_id), company_id=user.company_id,
    )


@router.delete("/users/{user_id}")
def delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    dev: User = Depends(require_dev),
) -> dict:
    """계정 영구 삭제. 데이터 이력(사용량 로그 등)은 남는다 — 지우는 건 계정뿐이다."""
    user = _get_user(db, user_id)
    email, company_id = user.email, user.company_id
    db.delete(user)
    db.commit()

    log_audit(
        db, actor=dev, action="user.delete", target_type="user",
        target_id=str(user_id), company_id=company_id, detail={"email": email},
    )
    return {"message": f"{email} 계정을 삭제했습니다."}
