"""정해진 시각에 도는 작업(크론)과 그 스케줄러.

app/main.py 의 lifespan 이 기동 때 register_jobs() 로 등록하고 scheduler 를 켠다.
잡은 전부 동기 함수이고, 실패해도 서버를 멈추지 않도록 예외를 로그로만 남긴다.
"""

import logging

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.core import chunked_upload
from app.core.clock import local_today
from app.core.database import SessionLocal
from app.core.periods import previous_month
from app.core.settings import settings
from app.services import task_store, trial_service
from app.services.image_edit_retention import purge_expired_edit_images
from app.services.rank.alert_factory import run_rank_alerts
from app.services.rank.collector import collect_ranks
from app.services.rank.credentials import naver_scope_company_id
from app.services.report_factory import build_orchestrator

logger = logging.getLogger(__name__)

# 시간대를 명시한다 — 생략하면 APScheduler 가 프로세스 로컬 시간대를 쓴다. 운영
# 컨테이너는 python:3.14-slim 기본값인 UTC 라(호스트 VM 은 KST 인데도) 아래 크론들이
# 9시간씩 밀려 돌았다: "아침 알림"(hour=9)이 한국시간 18시, "새벽 정리"(hour=4)가 13시.
#
# job_defaults — APScheduler 기본값은 misfire_grace_time=1초다. 정각에 실행 스레드가
# 잠깐만 밀려도(다건 이미지 생성, 무거운 요청) "missed by" 로그만 남기고 그 회차를
# 건너뛴다. 월간 리포트라면 그 달은 발송되지 않는다. 1시간까지는 늦게라도 실행하고,
# 밀린 회차가 여럿이면 한 번만(coalesce) 돌린다.
#
# executors — 기본값은 이벤트 루프의 기본 스레드 풀(2 vCPU 에서 6개)을 쓰는데, 이미지
# 생성의 asyncio.to_thread 도 같은 풀을 쓴다. 요청이 풀을 다 차지하면 크론이 정각에
# 시작하지 못하므로 크론 전용 풀을 따로 둔다(잡은 전부 동기 함수다).
scheduler = AsyncIOScheduler(
    timezone=settings.SCHEDULER_TIMEZONE,
    executors={"default": ThreadPoolExecutor(max_workers=4)},
    job_defaults={"misfire_grace_time": 3600, "coalesce": True, "max_instances": 1},
)


# ── 잡 ───────────────────────────────────────────────────────────────────────


def auto_send_report() -> None:
    """자동 월간 리포트 발송."""
    recipients_raw = settings.REPORT_AUTO_RECIPIENTS
    if not recipients_raw.strip():
        logger.info("REPORT_AUTO_RECIPIENTS 미설정 — 자동 발송 건너뜀")
        return

    recipients = [r.strip() for r in recipients_raw.split(",") if r.strip()]
    # "지난달"은 한국 날짜 기준이어야 한다. date.today() 는 컨테이너(UTC) 날짜라,
    # 발송 시각을 9시 이전으로 당기면 1일 아침에 전전달 리포트가 나간다.
    today = local_today()
    curr_year, curr_month = previous_month(today.year, today.month)
    prev_year, prev_month = previous_month(curr_year, curr_month)

    db = SessionLocal()
    try:
        orchestrator = build_orchestrator(db)
        orchestrator.run(
            curr_year=curr_year,
            curr_month=curr_month,
            prev_year=prev_year,
            prev_month=prev_month,
            recipients=recipients,
        )
        logger.info("Auto report sent for %d/%d", curr_year, curr_month)
    except Exception:
        logger.exception("Auto report failed")
    finally:
        db.close()


def purge_expired_tasks() -> None:
    """만료된 background_tasks / undo_snapshots 행을 정리한다."""
    tasks, undos = task_store.purge_expired()
    if tasks or undos:
        logger.info("만료 정리 — 작업 %d건, 되돌리기 스냅샷 %d건 삭제", tasks, undos)
    # 끝나지 않은 조각 업로드(화면을 닫는 등)도 같은 주기로 비운다.
    stale = chunked_upload.purge_stale()
    if stale:
        logger.info("만료 정리 — 미완성 조각 업로드 %d건 삭제", stale)


def purge_expired_trials() -> None:
    """만료된 체험(trial) 기업을 기업째 물리 삭제한다.

    로그인 차단은 ensure_company_access 가 만료 즉시 하고 있으므로, 이 잡은
    데이터를 실제로 비우는 2차 정리다 — 하루 늦어도 보안 문제는 없다.
    """
    db = SessionLocal()
    try:
        deleted = trial_service.purge_expired_trials(db)
        if deleted:
            logger.info("만료 체험 정리 — 기업 %d곳 삭제", deleted)
    except Exception:
        db.rollback()
        logger.exception("만료 체험 정리 실패")
    finally:
        db.close()


def purge_expired_images() -> None:
    """보관 기간이 지난 이미지 편집 결과의 이미지만 지운다 (규칙은 image_edit_retention)."""
    db = SessionLocal()
    try:
        cleared = purge_expired_edit_images(db, settings.IMAGE_EDIT_RETENTION_DAYS)
        if cleared:
            logger.info("만료 이미지 정리 — 레코드 %d건의 이미지 삭제 (보관 %d일)",
                        cleared, settings.IMAGE_EDIT_RETENTION_DAYS)
    except Exception:
        db.rollback()
        logger.exception("만료 이미지 정리 실패")
    finally:
        db.close()


def collect_daily_ranks() -> None:
    """일일 순위 자동 수집 (M2).

    전일 확정치를 받아 적재하고, 이어서 바로 알림을 평가한다 — 받아온 그 순간이
    하락이 확정되는 시점이라 다음 크론까지 기다릴 이유가 없다.
    """
    # 키가 전역 1벌이라 "전 기업"으로 돌리면 남의 기업 키워드를 소유 기업 계정으로
    # 조회하게 된다. 범위를 소유 기업으로 못박는다 — 기업별 자격증명이 생기면
    # 이 한 줄이 "자격증명을 가진 기업 목록 순회"로 바뀐다.
    scope = naver_scope_company_id()
    if scope is None:
        logger.info("일일 순위 수집 건너뜀 — 네이버 검색광고 API 미설정")
        return

    db = SessionLocal()
    try:
        result = collect_ranks(db, company_id=scope)
        db.commit()
        if result.skipped_reason:
            logger.info("일일 순위 수집 건너뜀 — %s", result.skipped_reason)
            return
        logger.info(
            "일일 순위 수집 완료 — %s, 적재 %d건 (ID 해석 %d, 미발견 %d)",
            result.stat_date, result.collected, result.resolved, len(result.not_found),
        )
        alerts = run_rank_alerts(db, scope)
        db.commit()
        if alerts.drops or alerts.recoveries:
            logger.info(
                "수집 직후 알림 — 하락 %d · 회복 %d (발송 %s)",
                alerts.drops, alerts.recoveries, alerts.sent,
            )
    except Exception:
        db.rollback()
        logger.exception("일일 순위 수집 실패")
    finally:
        db.close()


def evaluate_rank_alerts() -> None:
    """일일 순위 알림 평가.

    업로드 직후에도 평가하지만, 그 경로만 두면 "하루 종일 아무도 올리지 않아
    하락을 아무도 모르는" 날이 생긴다. API 수집(M2)이 붙으면 이 경로가 주 경로가 된다.
    """
    # 수집 크론과 같은 이유로 범위를 고정한다 — 전역 수신자에게 남의 기업
    # 키워드가 담긴 메일이 나가지 않게.
    scope = naver_scope_company_id()
    if scope is None:
        return

    db = SessionLocal()
    try:
        result = run_rank_alerts(db, scope)
        db.commit()
        if result.drops or result.recoveries:
            logger.info(
                "일일 순위 알림 — 하락 %d · 회복 %d (발송 %s, 사유 %s)",
                result.drops, result.recoveries, result.sent, result.skipped_reason,
            )
    except Exception:
        db.rollback()
        logger.exception("일일 순위 알림 실패")
    finally:
        db.close()


# ── 등록 ─────────────────────────────────────────────────────────────────────


def register_jobs() -> None:
    """설정에 맞춰 잡을 스케줄러에 등록한다 (켜는 것은 호출부가 scheduler.start())."""
    # 작업 상태를 DB에 두면서 생긴 정리 책임 — 인스턴스가 살아 있는 동안 주기적으로 비운다.
    scheduler.add_job(
        purge_expired_tasks,
        trigger="interval",
        hours=1,
        id="purge_expired_tasks",
        replace_existing=True,
    )

    # 만료된 체험 기업 물리 삭제 — 즉시 차단은 인증 경로가 하므로 하루 1회면 충분하다.
    scheduler.add_job(
        purge_expired_trials,
        trigger="cron",
        hour=int(settings.TRIAL_PURGE_CRON_HOUR),
        id="trial_purge",
        replace_existing=True,
    )

    # 보관 기간(기본 14일)이 지난 이미지 편집 결과 정리 — 체험 정리와 같은 시각.
    # 기획(4-8장 ②-B)대로 새 스케줄러를 만들지 않고 기존 일일 크론 시각에 붙인다.
    scheduler.add_job(
        purge_expired_images,
        trigger="cron",
        hour=int(settings.TRIAL_PURGE_CRON_HOUR),
        id="image_edit_purge",
        replace_existing=True,
    )

    if settings.MAIL_ENABLED:
        # 매월 1일 오전 9시 자동 리포트 (환경변수로 재설정 가능)
        scheduler.add_job(
            auto_send_report,
            trigger="cron",
            hour=int(settings.REPORT_CRON_HOUR),
            day=settings.REPORT_CRON_DAY,
            id="monthly_report",
            replace_existing=True,
        )
        logger.info("monthly report cron active")

        # 순위 알림은 매일 평가한다. 수신자가 비어 있으면 엔진이 보내지 않고
        # 상태도 바꾸지 않으므로, 설정을 나중에 채워도 그 하락은 그대로 알려진다.
        scheduler.add_job(
            evaluate_rank_alerts,
            trigger="cron",
            hour=int(settings.RANK_ALERT_CRON_HOUR),
            id="rank_alerts",
            replace_existing=True,
        )
        logger.info("daily rank alert cron active")
    else:
        logger.info("MAIL_ENABLED=false — 메일 발송 기능 비활성화")

    # 순위 자동 수집은 메일 설정과 무관하다 — 알림을 못 보내도 순위는 쌓여야 한다.
    if settings.is_naver_searchad_configured:
        scheduler.add_job(
            collect_daily_ranks,
            trigger="cron",
            hour=int(settings.RANK_COLLECT_CRON_HOUR),
            id="rank_collect",
            replace_existing=True,
        )
        logger.info("daily rank collect cron active")
    else:
        logger.info("네이버 검색광고 API 미설정 — 순위 자동 수집 꺼짐 (업로드로만 적재)")
