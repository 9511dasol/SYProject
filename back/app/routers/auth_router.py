from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.rate_limit import limiter
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_refresh_token,
    ensure_company_access,
    get_current_user,
    get_db,
    validate_password_policy,
    verify_password,
)
from app.core.settings import settings
from app.core.tenant import SY_COMPANY_ID
from app.models.user_model import User
from app.repositories.user_repo import AccountLockedError, UserRepository
from app.schemas.auth_schema import (
    AccessTokenResponse,
    PasswordChange,
    ProfileUpdate,
    RefreshRequest,
    TokenResponse,
    UserCreate,
    UserLogin,
    UserOut,
)

router = APIRouter(prefix="/api/auth", tags=["Auth"])


def _to_user_out(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        name=user.name,
        role=user.role,
        created_at=user.created_at,
    )


def _access_claims(user: User) -> dict:
    # company_id 를 claim 에 싣는 이유: 프론트 세션이 소속 기업을 알아야 하고,
    # 데이터 접근 기준 기업이 요청 파라미터가 아니라 토큰·DB 에서만 나오게 한다.
    return {"role": user.role, "company_id": user.company_id}


def _to_token_response(user: User) -> TokenResponse:
    access_token = create_access_token(subject=str(user.id), extra_claims=_access_claims(user))
    refresh_token = create_refresh_token(subject=str(user.id))
    return TokenResponse(access_token=access_token, refresh_token=refresh_token, user=_to_user_out(user))


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit(settings.RATE_LIMIT_LOGIN)
def register(request: Request, body: UserCreate, db: Session = Depends(get_db)):
    # 회원가입은 로컬 개발 환경에서만 허용 (운영 계정은 별도로 생성)
    if settings.ENVIRONMENT != "development":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="회원가입은 비활성화되어 있습니다.")

    validate_password_policy(body.password)

    repo = UserRepository(db)
    if repo.get_by_email(body.email) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="이미 가입된 이메일입니다.")

    # 개발 환경 전용 경로 — 시드 기업 sy 소속의 member 로 만든다.
    user = repo.create_user(
        email=body.email, password=body.password, name=body.name, company_id=SY_COMPANY_ID
    )
    return _to_token_response(user)


@router.post("/login", response_model=TokenResponse)
@limiter.limit(settings.RATE_LIMIT_LOGIN)
def login(request: Request, body: UserLogin, db: Session = Depends(get_db)):
    try:
        user = UserRepository(db).authenticate(body.email, body.password)
    except AccountLockedError as exc:
        # 계정 단위 잠금 — IP 기반 제한과 달리 프록시 헤더를 바꿔도 우회할 수 없다.
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"로그인 시도가 너무 많습니다. {settings.LOGIN_LOCKOUT_MINUTES}분 후 다시 시도해 주세요."
            ),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc

    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="이메일 또는 비밀번호가 올바르지 않습니다.")

    # 아래 거절은 비밀번호가 맞은 뒤에만 도달한다 — 틀린 시도에는 계정 상태가 드러나지 않는다.
    #
    # 401 이 아니라 403 인 이유: 화면은 로그인 401 을 전부 "비밀번호 틀림"으로 안내한다.
    # 예전에는 비활성 계정에 토큰을 내줘서 첫 요청에서 이유 없이 튕겼고, 기업 정지·체험
    # 만료는 401 로 거절돼 "비밀번호 틀림"으로 보였다. 사용자가 할 일(관리자 문의)이
    # 다르므로 원인을 그대로 전한다. 매 요청 검사(get_current_user)는 401 그대로다 —
    # 이미 들어와 있던 세션은 그 401 로 로그아웃돼야 한다.
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="비활성화된 계정입니다. 관리자에게 문의해 주세요.",
        )
    try:
        ensure_company_access(db, user)
    except HTTPException as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=exc.detail) from exc
    return _to_token_response(user)


@router.post("/refresh", response_model=AccessTokenResponse)
def refresh(body: RefreshRequest, db: Session = Depends(get_db)):
    payload = decode_refresh_token(body.refresh_token)
    user_id = payload.get("sub")
    if user_id is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="인증 토큰이 유효하지 않습니다.")

    user = db.get(User, int(user_id))
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="사용자를 찾을 수 없습니다.")

    # 기업 정지·체험 만료 시 refresh 를 거절해 토큰 수명을 즉시 끊는다.
    ensure_company_access(db, user)
    access_token = create_access_token(subject=str(user.id), extra_claims=_access_claims(user))
    return AccessTokenResponse(access_token=access_token)


@router.get("/me", response_model=UserOut)
def read_me(current_user: User = Depends(get_current_user)):
    return _to_user_out(current_user)


@router.patch("/me", response_model=UserOut)
def update_me(
    body: ProfileUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    repo = UserRepository(db)
    if body.email is not None and body.email != current_user.email:
        if repo.get_by_email(body.email) is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="이미 사용 중인 이메일입니다.")

    user = repo.update_profile(current_user, name=body.name, email=body.email)
    return _to_user_out(user)


@router.post("/me/password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(
    body: PasswordChange,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not verify_password(body.current_password, current_user.hashed_password):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="현재 비밀번호가 올바르지 않습니다.")

    validate_password_policy(body.new_password)

    UserRepository(db).update_password(current_user, body.new_password)
