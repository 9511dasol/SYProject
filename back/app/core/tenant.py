"""테넌트(기업) 컨텍스트 — 멀티테넌시 격리의 신뢰 원천.

모든 업무 라우터는 요청 파라미터의 기업 ID 를 절대 믿지 않는다. 데이터 접근의 기준
기업은 오직 여기서 나온다:

- admin/member/trial: 자기 소속 기업(current_user.company_id). 끝.
- dev(무소속): 업무 데이터를 보려면 X-Company-Id 헤더로 대상 기업을 **반드시** 명시해야
  하고(없으면 400 — 기업을 먼저 고른다), 그 열람은 감사 로그(data.view_as_dev)에 반드시
  남는다 — 기획 확정 사항. 헤더로 고른 기업은 **읽기 전용**이다: 데이터를 바꾸는 요청
  (GET·HEAD 가 아닌 요청)은 403 으로 막는다. 같은 헤더가 쓰기 요청에 붙으면 남의 기업
  데이터를 바꾸기 때문이다. POST 지만 읽기만 하는 엔드포인트(엑셀 내려받기 작업
  시작·취소)는 @view_safe 로 연다. 그래서 dev 는 업무 데이터를 어떤 기업 것이든 바꿀 수
  없다 — 기업 데이터 변경은 그 기업 사용자가, 기업·사용자·예산 관리는 /api/dev/* 가 한다.

업무 데이터가 아닌 **개인 도구**(헤딩 문구 추천·이미지 정제·리사이즈)는 이 모듈의
테넌트 컨텍스트를 쓰지 않는다 — 기업을 고를 일이 없고 열람 감사도 필요 없다. 그 AI
사용량·예산의 귀속 기업은 actor_company_id 가 정한다(dev 는 sy).

크론·자동 발송 같은 시스템 경로는 사용자 토큰이 없으므로 이 모듈을 쓰지 않고,
호출부가 company_id 를 명시적으로 든다 (과도기에는 SY_COMPANY_ID 고정 —
기업별 수신자 저장소가 생기면 기업 루프로 바뀐다).
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.security import get_current_user, get_db
from app.models.audit_log_model import AuditLog
from app.models.company_model import Company
from app.models.user_model import User

logger = logging.getLogger(__name__)

# 마이그레이션 0012 가 시드한 첫 기업. 시스템 경로(크론·자동 발송)의 과도기 귀속처다.
SY_COMPANY_ID = 1

VIEW_COMPANY_REQUIRED_DETAIL = "볼 기업을 먼저 골라 주세요."

# 기업 열람(dev + X-Company-Id) 중에도 받는 메서드 — 데이터를 바꾸지 않는 것만
_VIEW_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
VIEW_READ_ONLY_DETAIL = "다른 기업을 열람하는 중에는 데이터를 바꿀 수 없습니다."

_F = TypeVar("_F", bound=Callable)


def view_safe(endpoint: _F) -> _F:
    """GET 이 아니지만 데이터를 바꾸지 않는 엔드포인트 — 기업 열람 중에도 받는다.

    라우터 데코레이터(@router.post …) **아래**에 붙인다. 위에 붙이면 라우터가 표시 전의
    함수를 등록해 표시가 보이지 않는다. 붙이기 전에 그 엔드포인트가 정말 아무것도 바꾸지
    않는지(저장·메일 발송·AI 호출·코멘트 캐시 포함) 확인한다.
    """
    endpoint._tenant_view_safe = True  # type: ignore[attr-defined]
    return endpoint


@dataclass(frozen=True)
class TenantContext:
    """요청 1건의 데이터 접근 범위 — 리포지토리는 이 company_id 밖을 볼 수 없다."""

    user: User
    company_id: int
    # dev 가 X-Company-Id 로 기업을 골라 보는 중(읽기 전용 열람)인지
    is_view: bool = False

    @property
    def is_dev(self) -> bool:
        return self.user.role == "dev"


def actor_company_id(user: User) -> int:
    """개인 도구(AI 문구·이미지)의 사용량·예산 귀속 기업 — 업무 데이터 접근 범위가 아니다.

    소속 기업이 있으면 그 기업, 무소속 dev 는 sy(플랫폼 운영사)로 귀속한다. dev 가
    기업을 골라 보는 중(X-Company-Id)이어도 무시한다 — 열람은 읽기 전용이라 남의 기업
    예산을 쓸 일이 없다.
    """
    return user.company_id if user.company_id is not None else SY_COMPANY_ID


def get_actor_company_id(current_user: User = Depends(get_current_user)) -> int:
    """actor_company_id 의 의존성 형태 — 감사 로그·열람 차단 없음."""
    return actor_company_id(current_user)


def log_audit(
    db: Session,
    *,
    actor: User,
    action: str,
    target_type: str = "",
    target_id: str = "",
    company_id: int | None = None,
    detail: dict | None = None,
) -> None:
    """감사 로그 1건 기록 — append-only, 실패해도 본 작업을 깨뜨리지 않는다."""
    try:
        db.add(
            AuditLog(
                actor_user_id=actor.id,
                actor_email=actor.email,
                actor_role=actor.role,
                action=action,
                target_type=target_type,
                target_id=target_id,
                company_id=company_id,
                detail=detail or {},
            )
        )
        db.commit()
    except Exception:
        logger.exception("감사 로그 기록 실패 (action=%s)", action)
        db.rollback()


def get_tenant_context(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    x_company_id: str | None = Header(default=None, alias="X-Company-Id"),
) -> TenantContext:
    """업무 데이터 라우터의 표준 의존성.

    dev 가 아닌 사용자가 보낸 X-Company-Id 는 무시한다 — 헤더로 남의 기업을
    가리키는 시도 자체가 성립하지 않게 한다.

    dev 가 헤더로 고른 기업은 읽기 전용이다(모듈 docstring). 막힌 요청도 감사 로그에
    남긴다 — 시도 자체가 기록할 일이다.
    """
    if current_user.role != "dev":
        # CHECK 제약(dev 만 NULL)상 여기서 company_id 는 항상 존재한다.
        return TenantContext(user=current_user, company_id=current_user.company_id)

    def reject(code: int, detail: str, reason: str, target: str = "") -> HTTPException:
        # 기업을 못 정한 dev 요청도 시도 자체를 남긴다 — 감사 로그가 열람의 단일 기록이다.
        log_audit(
            db,
            actor=current_user,
            action="data.view_as_dev",
            target_type="company",
            target_id=target,
            detail={
                "method": request.method,
                "path": request.url.path,
                "via_header": bool(x_company_id),
                "rejected": reason,
            },
        )
        return HTTPException(status_code=code, detail=detail)

    # dev 는 업무 데이터를 볼 기업을 반드시 헤더로 고른다 — 예전의 "헤더 없으면 sy" 과도기는
    # 모든 업무 화면이 기업을 고르게 되면서 없앴다(2026-12-19).
    raw = (x_company_id or "").strip()
    if not raw:
        raise reject(status.HTTP_400_BAD_REQUEST, VIEW_COMPANY_REQUIRED_DETAIL, "no_header")
    try:
        company_id = int(raw)
    except ValueError:
        raise reject(
            status.HTTP_400_BAD_REQUEST, "X-Company-Id 가 올바르지 않습니다.", "bad_header", raw[:32]
        ) from None

    company = db.get(Company, company_id)
    if company is None:
        raise reject(status.HTTP_404_NOT_FOUND, "기업을 찾을 수 없습니다.", "unknown_company", str(company_id))
    is_view = True

    endpoint = request.scope.get("endpoint")
    blocked = (
        is_view
        and request.method not in _VIEW_METHODS
        and not getattr(endpoint, "_tenant_view_safe", False)
    )

    # dev 의 기업 데이터 열람은 반드시 감사 로그에 남긴다 — 기획 확정 사항.
    # 어떤 요청이었는지(조회인지, 막힌 변경 시도인지) 구분할 수 있게 메서드·경로를 남긴다.
    log_audit(
        db,
        actor=current_user,
        action="data.view_as_dev",
        target_type="company",
        target_id=str(company_id),
        company_id=company_id,
        detail={
            "method": request.method,
            "path": request.url.path,
            "via_header": True,
            **({"blocked": True} if blocked else {}),
        },
    )
    if blocked:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=VIEW_READ_ONLY_DETAIL)
    return TenantContext(user=current_user, company_id=company_id, is_view=is_view)


def get_admin_tenant_context(
    ctx: TenantContext = Depends(get_tenant_context),
) -> TenantContext:
    """관리자(기업 admin 또는 dev) 전용 테넌트 컨텍스트."""
    if ctx.user.role not in ("admin", "dev"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="관리자 권한이 필요합니다.")
    return ctx
