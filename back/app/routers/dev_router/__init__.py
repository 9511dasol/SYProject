"""dev(플랫폼 운영자) 전용 관리 API — /api/dev/*

기업·계정·기업별 AI 예산·감사 로그·체험 계정을 여기서 관리한다 (기획 확정 6장).
모든 쓰기 행위는 감사 로그(audit_logs)에 남는다 — dev 의 행위 전수 기록은
기획 확정 사항이다.

실기업 삭제는 soft(정지) 가 기본이고, 물리 삭제(DELETE)는 체험 기업에만 허용한다 —
실기업 데이터를 버튼 하나로 날릴 수 있는 경로를 아예 만들지 않는다.
"""

from fastapi import APIRouter

from app.routers.dev_router import audit_logs, companies, trials, users

router = APIRouter(prefix="/api/dev", tags=["dev"])

# 등록 순서가 곧 openapi 경로 순서다 — 나누기 전 한 파일일 때의 순서를 그대로 둔다.
router.include_router(companies.router)
router.include_router(users.router)
router.include_router(trials.router)
router.include_router(audit_logs.router)
