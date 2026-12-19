"""서버가 포트를 열기 전에 끝나야 하는 준비 — DB 스키마 확인(또는 적용)과 기능 플래그 기본값.

app/main.py 의 lifespan 이 init_db() 를 부른다.
"""

import logging
import time

from app.core.database import SessionLocal
from app.core.migrations import schema_state, upgrade_to_head
from app.core.settings import settings
from app.repositories.system_setting_repo import SystemSettingRepository

logger = logging.getLogger(__name__)


# 관리자 페이지 "기능 플래그" 기본값 — key: (기본값, 설명)
DEFAULT_FEATURE_FLAGS: dict[str, tuple[str, str]] = {
    "is_dashboard_enabled":      ("true", "SA 광고 대시보드 (/dashboard)"),
    "is_report_email_enabled":   ("true", "코멘트 & 리포트 메일 (/report-email)"),
    "is_keyword_compare_enabled": ("true", "키워드 성과 비교 (/keyword-compare)"),
    "is_image_filter_enabled":   ("true", "이미지 정제 (/image-filter)"),
    "is_image_resize_enabled":   ("true", "이미지 리사이저 (/image-resize)"),
    "is_heading_suggest_enabled": ("true", "헤딩 문구 추천 (/heading-suggest)"),
    "is_rank_monitor_enabled":   ("true", "키워드 순위 모니터링 (/rank-monitor)"),
    # 기본 꺼짐 — 켜는 순간 코멘트 프롬프트가 바뀌어 저장된 코멘트가 다시 생성되고(AI 비용),
    # 실데이터 화면 확인 뒤 관리자가 켜도록 둔다 (docs/분석알고리즘-개발할일.md A8).
    "is_change_factor_enabled":  (
        "false",
        "성과 변동 요인 분석 — 대시보드 '매출이 왜 변했나' 카드 · AI 코멘트 변동 요인 표 · 리포트 메일 구역",
    ),
    # 기본 꺼짐 — 판정 규칙(D8)은 확정, 실데이터 소급(B4)도 통과했다(2026-12-16).
    # 켜는 시점은 배포 순서(D5)에 따른다 — 운영에서 관리자 설정으로 켠다.
    "is_usual_range_enabled":    (
        "false",
        "평소 범위·계절 보정 — 대시보드 KPI '평소 범위 안/밖' 배지 · 일별 추이 띠 · 기간 비교 표 '계절 보정' 열",
    ),
}


def _apply_migrations() -> None:
    """개발 편의용 자동 적용 (RUN_MIGRATIONS_ON_STARTUP=true)."""
    logger.info("기동 1/2: DB 마이그레이션 적용 (alembic upgrade head)")
    started = time.monotonic()
    try:
        upgrade_to_head()
    except Exception:
        logger.exception(
            "기동 실패: DB 마이그레이션 (%.1fs 경과). DATABASE_URL 접속 가능 여부를 확인하세요.",
            time.monotonic() - started,
        )
        raise
    logger.info("기동 1/2 완료: 마이그레이션 적용됨 (%.1fs)", time.monotonic() - started)


def _verify_schema() -> None:
    """운영 기본 동작 — 적용하지 않고 상태만 확인한다.

    스키마가 어긋나 있어도 기동을 막지 않는다. 여기서 예외를 던지면 포트가 열리지
    않아 Cloud Run에는 원인 불명의 전면 장애로 보이기 때문이다. 대신 무엇이
    어긋났는지 ERROR 로그로 분명히 남긴다 — 적용 책임은 배포 단계에 있다.
    """
    logger.info("기동 1/2: DB 스키마 상태 확인 (자동 적용 꺼짐)")
    try:
        state, detail = schema_state()
    except Exception:
        logger.exception("기동 1/2: 스키마 상태를 확인하지 못했습니다 (DB 접속 실패).")
        return

    if state == "ok":
        logger.info("기동 1/2 완료: %s", detail)
    else:
        logger.error("스키마 불일치 [%s] — %s", state, detail)


def init_db() -> None:
    """기동 전에 반드시 끝나야 하는 준비 작업.

    이 함수가 끝나야 서버가 포트를 연다. 그래서 여기서 막히면 Cloud Run에는
    "컨테이너가 PORT에서 리슨하지 못했다"로만 보이고 원인이 드러나지 않는다.
    단계마다 로그를 남겨, 실패했을 때 어디까지 갔는지 로그만 보고 알 수 있게 한다.
    """
    if settings.RUN_MIGRATIONS_ON_STARTUP:
        _apply_migrations()
    else:
        _verify_schema()

    logger.info("기동 2/2: 기능 플래그 기본값 확인")
    db = SessionLocal()
    try:
        SystemSettingRepository(db).ensure_defaults(DEFAULT_FEATURE_FLAGS)
    except Exception:
        logger.exception("기동 실패: 기능 플래그 기본값 저장")
        raise
    finally:
        db.close()
    logger.info("기동 2/2 완료 — 이제 포트를 엽니다")
