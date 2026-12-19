"""dev 라우터 묶음이 함께 쓰는 응답 변환·대상 조회 헬퍼.

기업명 중복 IntegrityError 를 409/500 응답으로 바꾸는 _integrity_error 와, 기업·계정을
찾지 못하면 404(dev 계정이면 403)로 끊는 조회 함수를 둔다.
"""

import logging

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.company_model import Company
from app.models.user_model import User

logger = logging.getLogger(__name__)

# 기업명 유니크 제약 — Postgres 가 자동으로 붙이는 이름과 모델에서 지정할 수 있는 이름 둘 다.
_COMPANY_NAME_CONSTRAINTS = {"companies_name_key", "uq_companies_name"}


def _integrity_error(exc: IntegrityError, *, what: str) -> HTTPException:
    """IntegrityError 를 사용자에게 보일 응답으로 바꾼다.

    기업명 중복(23505 + 기업명 제약)만 409 로 특정하고, 나머지는 원인을 로그에 남긴 뒤
    500 으로 돌린다.

    예전에는 어떤 IntegrityError 든 "이미 같은 이름의 기업이 있습니다"로 뭉뚱그렸다.
    체험 발급은 기업·계정·예산·샘플 데이터를 한 트랜잭션에 넣기 때문에, 전혀 다른
    원인이 기업명 탓으로 둔갑했다 — 실제로 ai_usage_budget.id 시퀀스 누락(0016)이
    "이미 같은 이름의 기업이 있습니다"로 보고돼 원인 추적을 막았다. 기업명은 UUID
    조각으로 만들어져 중복될 수가 없는데도 그렇게 표시됐다.
    """
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None)
    constraint = getattr(getattr(orig, "diag", None), "constraint_name", None) or ""
    message = str(orig)

    # Postgres 는 제약 이름으로 정확히 판별한다. SQLite(로컬·테스트)는 sqlstate 도
    # 제약 이름도 주지 않으므로 메시지로 본다 — 두 경로 모두 받아야 테스트와 운영이
    # 같은 응답을 낸다.
    name_conflict = (sqlstate == "23505" and constraint in _COMPANY_NAME_CONSTRAINTS) or (
        "UNIQUE constraint failed" in message and "companies.name" in message
    )
    if name_conflict:
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="이미 같은 이름의 기업이 있습니다."
        )

    logger.error(
        "%s 실패 — IntegrityError (sqlstate=%s, constraint=%s): %s",
        what, sqlstate or "?", constraint or "?", orig,
    )
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=f"{what}에 실패했습니다. 잠시 후 다시 시도하거나 서버 로그를 확인해 주세요.",
    )


def _get_company(db: Session, company_id: int) -> Company:
    company = db.get(Company, company_id)
    if company is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="기업을 찾을 수 없습니다.")
    return company


def _get_user(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="사용자를 찾을 수 없습니다.")
    if user.role == "dev":
        # dev 계정은 이 화면의 관리 대상이 아니다 — 승격·강등 모두 스크립트로만.
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="dev 계정은 여기서 관리할 수 없습니다.")
    return user
