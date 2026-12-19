"""키워드 순위 모니터링 — 관측값 적재.

적재(ingest_observations)는 어떤 공급자가 와도 같은 경로를 지난다: 관측값을
감시 키워드에 매칭 → 스냅샷 upsert(멱등) → 이력 기준으로 연속 이탈 재계산.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from sqlalchemy.orm import Session

from app.models.keyword_watch_model import KeywordRankSnapshot, KeywordWatch
from app.repositories.keyword_watch_repo import KeywordWatchRepository
from app.services.rank.base import RankObservation, normalize_keyword
from app.services.rank.judgement import STREAK_WINDOW, compute_streak
from app.services.rank.performance import _sum_optional


@dataclass
class IngestSummary:
    stat_date: date
    matched_watches: int = 0
    inserted: int = 0
    updated: int = 0
    unmatched_keywords: list[str] = field(default_factory=list)
    watches_no_data: list[str] = field(default_factory=list)


def _merge_performance(
    rows: list[RankObservation],
) -> tuple[int | None, float | None, int | None]:
    """관측값 여러 건의 (광고비, 전환수, 전환매출액) 합."""
    cost = _sum_optional([r.cost for r in rows])
    conversions = _sum_optional([r.conversions for r in rows])
    conv_amount = _sum_optional([r.conv_amount for r in rows])
    return (
        int(cost) if cost is not None else None,
        conversions,
        int(conv_amount) if conv_amount is not None else None,
    )


def _merge_observations(
    rows: list[RankObservation],
) -> tuple[float | None, int, int]:
    """한 감시 키워드에 매칭된 관측값 여러 건(PC+모바일 등)을 하나로 합친다."""
    imp = sum(r.impressions for r in rows)
    clk = sum(r.clicks for r in rows)
    weighted = [(r.avg_rank, r.impressions) for r in rows if r.avg_rank is not None]
    if not weighted:
        return None, imp, clk
    w_imp = sum(w for _, w in weighted)
    if w_imp > 0:
        return sum(rank * w for rank, w in weighted) / w_imp, imp, clk
    return sum(rank for rank, _ in weighted) / len(weighted), imp, clk


def _rows_for_watch(
    watch: KeywordWatch, rows: list[RankObservation]
) -> list[RankObservation]:
    """디바이스 매칭 — 'all' 감시는 전부, pc/mobile 감시는 해당 디바이스만.

    보고서에 디바이스 컬럼이 없으면 행이 "all"로 오는데, 이때는 pc/mobile 감시에도
    쓴다 — 구분할 수 없는 데이터라도 없는 것보다는 낫고, 출처가 기록에 남는다.
    """
    if watch.device == "all":
        return rows
    matched = [r for r in rows if r.device == watch.device]
    return matched or [r for r in rows if r.device == "all"]


def _match_watches(
    watches: list[KeywordWatch],
    by_keyword: dict[str, list[RankObservation]],
    now: datetime,
) -> tuple[list[tuple[KeywordWatch, list[RankObservation]]], list[str]]:
    """감시마다 관측값을 매칭한다 — (매칭된 감시와 관측값 목록, 데이터 없는 활성 감시 키워드)."""
    matched: list[tuple[KeywordWatch, list[RankObservation]]] = []
    no_data: list[str] = []
    for watch in watches:
        key = normalize_keyword(watch.keyword)
        rows = _rows_for_watch(watch, by_keyword.get(key, []))
        if not rows:
            if watch.status == "active":
                no_data.append(watch.keyword)
                # 확인은 했다 — 이 줄이 없으면 매번 평가를 돌려도 "한 번도 확인 안 함"으로 남는다.
                watch.last_checked_at = now
            continue
        matched.append((watch, rows))
    return matched, no_data


def _upsert_snapshot(
    db: Session,
    watch: KeywordWatch,
    rows: list[RankObservation],
    existing: KeywordRankSnapshot | None,
    *,
    stat_date: date,
    source: str,
    now: datetime,
) -> bool:
    """감시 하나의 스냅샷을 새로 넣거나 기존 것을 고친다. 새로 넣었으면 True."""
    avg_rank, impressions, clicks = _merge_observations(rows)
    cost, conversions, conv_amount = _merge_performance(rows)
    if existing is None:
        db.add(
            KeywordRankSnapshot(
                company_id=watch.company_id,
                watch_id=watch.id,
                stat_date=stat_date,
                avg_rank=avg_rank,
                impressions=impressions,
                clicks=clicks,
                cost=cost,
                conversions=conversions,
                conv_amount=conv_amount,
                source=source,
            )
        )
        return True
    existing.avg_rank = avg_rank
    existing.impressions = impressions
    existing.clicks = clicks
    # 성과는 "없는 값으로 있는 값을 지우지 않는다". 같은 날짜를 비용·전환
    # 컬럼이 빠진 보고서로 다시 올렸다고 이미 쌓인 매출이 사라지면 안 된다.
    if cost is not None:
        existing.cost = cost
    if conversions is not None:
        existing.conversions = conversions
    if conv_amount is not None:
        existing.conv_amount = conv_amount
    existing.collected_at = now
    return False


def _recompute_streaks(
    db: Session,
    repo: KeywordWatchRepository,
    matched: list[tuple[KeywordWatch, list[RankObservation]]],
) -> None:
    """flush 한 번 뒤 감시별 최근 이력을 한 쿼리로 가져와 활성 감시의 연속 이탈을 다시 센다."""
    db.flush()
    history_by_watch = repo.recent_desc_bulk(
        [w.id for w, _ in matched], STREAK_WINDOW
    )
    for watch, _ in matched:
        if watch.status == "active":
            watch.breach_streak = compute_streak(
                watch, history_by_watch.get(watch.id, [])
            )


def ingest_observations(
    db: Session,
    observations: list[RankObservation],
    *,
    stat_date: date,
    source: str = "upload",
    company_id: int | None = None,
) -> IngestSummary:
    """관측값을 스냅샷으로 적재하고 감시 행의 연속 이탈을 갱신한다. commit 은 호출부가 한다.

    company_id 가 있으면(업로드 등 요청 경로) 그 기업의 감시에만 매칭한다 — 없으면
    A기업 보고서의 키워드가 B기업 감시에 꽂히는 교차 오염이 생긴다. 크론(전 기업
    수집)은 None 으로 전체를 돌되, 스냅샷 소속은 각 감시의 company_id 를 따른다.
    """
    repo = KeywordWatchRepository(db, company_id)
    watches = repo.list_all()
    summary = IngestSummary(stat_date=stat_date)

    by_keyword: dict[str, list[RankObservation]] = {}
    for obs in observations:
        by_keyword.setdefault(normalize_keyword(obs.keyword), []).append(obs)

    now = datetime.now(timezone.utc)

    # 1단계 — 매칭만 먼저 끝낸다. 스냅샷 조회·이력 조회를 감시마다 반복하지 않고
    # 매칭된 것들에 대해 한 번씩만 날리기 위해서다.
    # (예전에는 감시 하나마다 get_snapshot 1쿼리 + recent_desc 1쿼리가 돌아,
    #  감시 N건이면 업로드마다 1+2N 쿼리였다.)
    matched, summary.watches_no_data = _match_watches(watches, by_keyword, now)
    summary.matched_watches = len(matched)
    matched_keywords = {normalize_keyword(w.keyword) for w, _ in matched}

    # 2단계 — 같은 날짜·출처의 기존 스냅샷을 한 쿼리로 가져와 upsert 한다.
    existing_by_watch = repo.get_snapshots_bulk(
        [w.id for w, _ in matched], stat_date, source
    )
    for watch, rows in matched:
        inserted = _upsert_snapshot(
            db,
            watch,
            rows,
            existing_by_watch.get(watch.id),
            stat_date=stat_date,
            source=source,
            now=now,
        )
        if inserted:
            summary.inserted += 1
        else:
            summary.updated += 1

        watch.last_checked_at = now

    # 3단계 — 새 스냅샷이 조회에 보이도록 한 번만 flush 하고, 감시별 최근 이력을
    # 한 쿼리로 끌어와 연속 이탈을 재계산한다.
    if matched:
        _recompute_streaks(db, repo, matched)

    summary.unmatched_keywords = sorted(
        {
            rows[0].keyword
            for key, rows in by_keyword.items()
            if key not in matched_keywords
        }
    )
    return summary
