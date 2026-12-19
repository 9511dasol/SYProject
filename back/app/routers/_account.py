"""계정 생성·역할 변경·이메일 중복 검사를 라우터들이 함께 쓰는 HTTP 층 헬퍼.

dev_router·user_admin_router·auth_router 에 글자 그대로 복사돼 있던 흐름(비밀번호 정책 →
이메일 중복 409 → 생성 → 기업당 admin 1개 제약 위반 시 409)을 한 곳에 모았다. 앞단 검사
(기업 존재·역할 허용·본인 변경 금지)와 감사 로그는 각 라우터에 그대로 둔다.
"""

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import validate_password_policy
from app.models.user_model import User
from app.repositories.user_repo import UserRepository


def _admin_exists_conflict() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT, detail="이 기업에는 이미 관리자 계정이 있습니다."
    )


def ensure_email_available(
    repo: UserRepository, email: str, *, detail: str = "이미 가입된 이메일입니다."
) -> None:
    """이미 쓰이는 이메일이면 409."""
    if repo.get_by_email(email) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def create_account(
    db: Session,
    *,
    email: str,
    password: str,
    name: str,
    role: str,
    company_id: int,
) -> User:
    """비밀번호 정책 → 이메일 중복 409 → 계정 생성. 기업당 admin 1개 제약 위반은 409."""
    validate_password_policy(password)

    repo = UserRepository(db)
    ensure_email_available(repo, email)

    try:
        return repo.create_user(
            email=email, password=password, name=name, role=role, company_id=company_id,
        )
    except IntegrityError:
        # 기업당 admin 1개 — DB partial unique 가 최종 방어선이다.
        db.rollback()
        raise _admin_exists_conflict() from None


def change_role(repo: UserRepository, user: User, role: str) -> User:
    """역할을 바꾼다. 기업당 admin 1개 제약 위반은 409."""
    try:
        return repo.set_role(user, role)
    except IntegrityError:
        repo.db.rollback()
        raise _admin_exists_conflict() from None
