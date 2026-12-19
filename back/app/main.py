import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from app.core.bff_auth import EXEMPT_PATHS as BFF_EXEMPT_PATHS
from app.core.bff_auth import bff_secret_required, has_valid_bff_secret
from app.core.errors import GENERIC_SERVER_ERROR, UserFacingError
from app.core.logging_config import configure_logging
from app.core.rate_limit import limiter
from app.core.settings import settings
from app.core.startup import init_db
from app.jobs import purge_expired_tasks, register_jobs, scheduler
from app.models.ai_tool_usage_log_model import AIToolUsageLog as _ATUL  # noqa: F401
from app.models.ai_usage_budget_model import AIUsageBudget as _AUB  # noqa: F401
from app.models.audit_log_model import AuditLog as _AL  # noqa: F401
from app.models.background_task_model import BackgroundTask as _BT  # noqa: F401
from app.models.company_model import Company as _CO  # noqa: F401
from app.models.keyword_watch_model import (  # noqa: F401
    KeywordRankSnapshot as _KRS,
    KeywordWatch as _KW,
)
from app.models.marketing_model import MarketingData as _MD, MarketingPeriodMeta as _MPM  # noqa: F401
from app.models.rank_alert_log_model import RankAlertLog as _RAL  # noqa: F401
from app.models.report_log_model import ReportLog as _RL  # noqa: F401,W0611
from app.models.system_setting_model import SystemSetting as _SS  # noqa: F401
from app.models.undo_snapshot_model import UndoSnapshot as _US  # noqa: F401
from app.models.user_model import User as _User  # noqa: F401
from app.routers import (
    admin_ai_usage_log_router,
    admin_period_router,
    admin_report_log_router,
    ai_status_router,
    auth_router,
    dev_router,
    health_router,
    heading_router,
    image_filter_router,
    image_resize_router,
    keyword_compare_router,
    marketing_router,
    rank_monitor_router,
    system_setting_router,
    upload_router,
    user_admin_router,
)

configure_logging(settings.LOG_LEVEL)  # 아래 기동 로그가 실제로 남으려면 먼저 호출돼야 한다

logger = logging.getLogger(__name__)


def _align_worker_threads_with_db_pool() -> None:
    """워커 스레드 수를 DB 커넥션 풀 크기에 맞춘다.

    블로킹 엔드포인트를 스레드풀로 옮기면서 동시에 DB 를 때리는 요청 수가 워커 스레드
    수만큼 늘었다. anyio 기본값은 40 인데 커넥션 풀은 그보다 작아, 스레드는 남는데
    커넥션이 없어 pool_timeout(30초)을 기다리다 500 이 나는 조합이 된다.

    스레드를 풀 크기까지만 허용하면 초과분은 커넥션 대기 대신 스레드 대기로 줄을 선다 —
    같은 양의 일을 하지만 실패 대신 지연으로 나타난다.
    """
    import anyio.to_thread  # noqa: PLC0415 — 이벤트 루프 안에서만 불러야 한다

    allowed = settings.DB_POOL_SIZE + settings.DB_MAX_OVERFLOW
    limiter = anyio.to_thread.current_default_thread_limiter()
    if limiter.total_tokens > allowed:
        limiter.total_tokens = allowed
        logger.info("worker threads capped at %d (DB pool size)", allowed)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    _align_worker_threads_with_db_pool()
    # 리포트 템플릿은 여기서 선로드하지 않는다.
    # 선로드하면 export를 한 번도 쓰지 않는 인스턴스까지 그 메모리를 상시 점유한다.
    # excel_service._template_bytes()가 첫 호출 때 읽고 mtime 기준으로 캐시하므로,
    # 첫 export만 파일 읽기만큼 느려지고 이후는 동일하다.
    purge_expired_tasks()  # 재시작 시 남아 있던 만료 행 먼저 정리

    register_jobs()
    scheduler.start()
    logger.info("APScheduler started")

    yield

    scheduler.shutdown(wait=False)
    logger.info("APScheduler stopped")


# 운영에서는 API 문서를 열지 않는다 — 운영자 전용(/api/dev/*) 경로까지 전체 구조가
# 인터넷에 그대로 보였다. 프런트 타입 생성은 scripts/export_openapi.py 가 app.openapi()
# 를 직접 호출하므로 영향이 없다.
_docs_enabled = not settings.is_production
app = FastAPI(
    title="Marketing AI Pipeline API",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs" if _docs_enabled else None,
    redoc_url="/redoc" if _docs_enabled else None,
    openapi_url="/openapi.json" if _docs_enabled else None,
)

# slowapi: 데코레이터가 app.state.limiter를 찾고, 초과 시 429를 응답한다.
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """처리되지 않은 예외를 로그로 남기고 일반화된 500 을 돌려준다.

    이게 없으면 각 라우터가 제각각 `detail=f"...: {exc}"` 로 원본 메시지를 노출하거나
    (정보 노출), 아무도 잡지 않아 어떤 요청이 왜 깨졌는지 로그에 남지 않았다.
    """
    if isinstance(exc, UserFacingError):
        logger.warning("%s %s → %d: %s", request.method, request.url.path, exc.status_code, exc)
        return JSONResponse({"detail": str(exc)}, status_code=exc.status_code)
    logger.exception("처리되지 않은 예외: %s %s", request.method, request.url.path)
    return JSONResponse({"detail": GENERIC_SERVER_ERROR}, status_code=500)


_MAX_REQUEST_BYTES = settings.MAX_REQUEST_MB * 1_024 * 1_024


@app.middleware("http")
async def limit_request_size(request: Request, call_next):
    """본문이 지나치게 큰 요청을 라우터에 닿기 전에 거른다.

    엔드포인트별 검증은 각자의 상한을 따로 두지만, 그 코드가 실행되려면
    Starlette이 본문을 먼저 버퍼링해야 한다. 여기서 Content-Length만 보고
    미리 끊으면 그 비용 자체를 피할 수 있다.
    (Content-Length는 없거나 거짓일 수 있으므로 엔드포인트 검증을 대체하지 않는다.)
    """
    raw = request.headers.get("content-length")
    if raw and raw.isdigit() and int(raw) > _MAX_REQUEST_BYTES:
        return JSONResponse(
            {"detail": f"요청 본문이 너무 큽니다 (최대 {settings.MAX_REQUEST_MB}MB)."},
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
        )
    return await call_next(request)


@app.middleware("http")
async def require_bff_secret(request: Request, call_next):
    """BFF_SHARED_SECRET 이 설정돼 있으면 BFF 를 거치지 않은 요청을 거절한다.

    인증·본문 파싱보다 먼저 끊어서, 직접 접근한 요청이 로그인 시도나 업로드 파싱
    비용을 만들지 못하게 한다. 설정 전에는 아무것도 하지 않는다(bff_auth 모듈 설명).
    """
    if (
        bff_secret_required()
        and request.url.path not in BFF_EXEMPT_PATHS
        and not has_valid_bff_secret(request)
    ):
        return JSONResponse({"detail": "허용되지 않은 접근입니다."}, status_code=status.HTTP_403_FORBIDDEN)
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition", "X-AI-Provider", "X-AI-Upscale-Used"],
)

app.include_router(health_router.router)
app.include_router(auth_router.router)
app.include_router(marketing_router.router)
app.include_router(keyword_compare_router.router)
app.include_router(rank_monitor_router.router)
app.include_router(image_resize_router.router)
app.include_router(image_filter_router.router)
app.include_router(heading_router.router)
app.include_router(system_setting_router.router)
app.include_router(user_admin_router.router)
app.include_router(ai_status_router.router)
app.include_router(admin_ai_usage_log_router.router)
# 발송 이력 조회는 MAIL_ENABLED와 무관하게 열어 둔다 — 메일을 꺼도 과거 기록은 봐야 한다.
# (재발송만 라우터 안에서 MAIL_ENABLED를 확인한다)
app.include_router(admin_report_log_router.router)
app.include_router(admin_period_router.router)
app.include_router(dev_router.router)
app.include_router(upload_router.router)

if settings.MAIL_ENABLED:
    from app.routers import report_mail_router
    app.include_router(report_mail_router.router)


@app.get("/")
def read_root():
    return {"message": "FastAPI 서버가 정상적으로 실행 중입니다."}
