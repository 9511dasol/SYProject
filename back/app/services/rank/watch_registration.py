"""키워드 순위 모니터링 — 감시 키워드 대량 등록.

중복 판정(정규화 키워드·디바이스 기준)과 행 생성을 맡는다. flush·commit 과 HTTP 응답은 라우터가 한다.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.keyword_watch_model import KeywordWatch
from app.repositories.keyword_watch_repo import KeywordWatchRepository
from app.schemas.rank_monitor_schema import WatchCreateItem
from app.services.rank.base import normalize_keyword


def register_watches(
    db: Session,
    items: list[WatchCreateItem],
    *,
    company_id: int,
    created_by: int,
) -> list[KeywordWatch | None]:
    """요청 항목마다 감시를 추가한다 — 항목 순서 그대로, 중복이면 None.

    세션에 add 만 한다. flush·commit(그리고 실패 시 rollback)은 호출부가 try 안에서 한다.
    """
    repo = KeywordWatchRepository(db, company_id)
    existing = repo.existing_pairs()
    watches: list[KeywordWatch | None] = []

    for item in items:
        # 띄어쓰기·대소문자만 다른 키워드는 적재 때 같은 것으로 매칭되므로 같은 것으로 센다.
        pair = (normalize_keyword(item.keyword), item.device)
        if pair in existing:
            watches.append(None)
            continue
        watch = repo.add(
            KeywordWatch(
                company_id=company_id,
                keyword=item.keyword,
                device=item.device,
                target_rank=item.target_rank,
                tolerance=item.tolerance,
                tolerance_mode=item.tolerance_mode,
                breaches_required=item.breaches_required,
                cooldown_hours=item.cooldown_hours,
                alert_on_no_impression=item.alert_on_no_impression,
                color_tag=item.color_tag,
                created_by=created_by,
            )
        )
        existing.add(pair)  # 같은 요청 안의 중복도 걸러야 한다
        watches.append(watch)

    return watches
