"""이미지 편집 결과의 보관 기간 정리 (2026-11-27 확정 정책).

보관 기간이 지나면 **이미지만** 지운다. 레코드(프롬프트)는 남긴다 — 화면이 "만료됨"으로
표시하고 지시 재사용을 제공하기 위해서다. 매일 정리 크론(app/jobs.py)이 부른다.
"""

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.repositories.image_edit_record_repo import ImageEditRecordRepository
from app.services import storage_service

logger = logging.getLogger(__name__)


def purge_expired_edit_images(db: Session, retention_days: int) -> int:
    """보관 기간이 지난 레코드의 이미지를 지우고, 비운 레코드 수를 돌려준다.

    스토리지 객체 삭제가 하나라도 실패한 레코드는 만료 처리하지 않고 다음 날 다시
    시도한다 — 경로를 비워 버리면 그 객체는 영영 고아가 된다.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    repo = ImageEditRecordRepository(db)
    cleared = 0
    for record in repo.list_expired(cutoff):
        try:
            for path in record.image_paths:
                storage_service.delete_object(path)
        except Exception:
            logger.exception("만료 이미지 삭제 실패 — 다음 정리에서 재시도 (record=%s)", record.id)
            continue
        repo.clear_images(record)
        cleared += 1
    return cleared
