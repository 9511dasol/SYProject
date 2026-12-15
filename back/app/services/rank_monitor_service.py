"""키워드 순위 모니터링 — 관측값 적재와 목표 이탈 판정.

판정이 이 기능의 심장이라 순수 함수로 분리해 두었다(is_breached / compute_streak).
적재(ingest_observations)는 어떤 공급자가 와도 같은 경로를 지난다: 관측값을
감시 키워드에 매칭 → 스냅샷 upsert(멱등) → 이력 기준으로 연속 이탈 재계산.

연속 이탈을 "+1 누적"이 아니라 이력에서 매번 재계산하는 이유: 같은 날짜 보고서를
다시 올리거나 지난 날짜를 늦게 올려도 숫자가 틀어지지 않는다 — 업로드가 몇 번이든
결과는 이력이 말하는 그대로다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.models.keyword_watch_model import KeywordRankSnapshot, KeywordWatch
from app.repositories.keyword_watch_repo import KeywordWatchRepository
from app.services.insight.baseline import auto_tolerance
from app.services.rank.base import RankObservation
from app.services.rank.report_parser import normalize_keyword

# 연속 이탈 재계산 때 보는 최근 이력 수. breaches_required 상한(10)보다 넉넉하면 된다.
_STREAK_WINDOW = 30

# "이 키워드가 얼마짜리인가"를 말할 때 보는 기간. 하루치는 요일을 타고, 한 달은
# 지금 상태를 흐린다 — 주 단위가 광고 운영에서 가장 흔히 비교하는 단위다.
PERF_WINDOW_DAYS = 7

# 목록의 미니 추이(스파크라인)·직전 대비 변화가 보는 기간. 2주면 요일 효과 두 바퀴와
# "언제부터 빠지기 시작했나"가 함께 보이고, 목록 응답도 감시당 14점으로 가볍다.
TREND_WINDOW_DAYS = 14

# 목록 응답 하나가 이력을 한 번 읽어 성과 요약과 추이를 같이 만든다 — 둘 중 긴 쪽.
LIST_HISTORY_DAYS = max(PERF_WINDOW_DAYS, TREND_WINDOW_DAYS)

# ── 허용 오차 자동 모드 (기능 B · B7) ────────────────────────────────────────
# 최근 몇 건의 순위로 평소 변동폭을 재는지 (기획 4-4: 최근 30건)
AUTO_TOLERANCE_WINDOW = 30
# 순위가 있는 기록이 이보다 적으면 자동을 골라도 AUTO_FALLBACK_TOLERANCE 로 동작한다 —
# 열흘치로 잰 변동폭은 우연에 가깝다. 화면은 "기록이 쌓이면 자동으로 전환됩니다"로 안내한다.
AUTO_TOLERANCE_MIN_RECORDS = 14
AUTO_FALLBACK_TOLERANCE = 0.5

# 목록 응답이 읽는 이력 건수 — 자동 허용 오차까지 같은 이력에서 계산한다.
# 성과 요약·추이는 날짜로 다시 자르므로 더 읽어도 결과가 같다.
LIST_HISTORY_RECORDS = max(LIST_HISTORY_DAYS, AUTO_TOLERANCE_WINDOW)


@dataclass
class PerformanceSummary:
    """최근 PERF_WINDOW_DAYS 일의 성과 합계 — 순위 옆에 붙는 "얼마짜리" 정보."""

    since: date
    until: date
    days: int  # 성과 값이 있던 기록 수 (7일 중 3일만 올렸다면 3)
    cost: int | None
    conversions: float | None
    conv_amount: int | None

    @property
    def roas(self) -> float | None:
        """광고비 대비 매출(%). 광고비가 0 이면 비율을 말할 수 없다."""
        if not self.cost or self.conv_amount is None:
            return None
        return self.conv_amount / self.cost * 100


def summarize_performance(
    snapshots_desc: list[KeywordRankSnapshot],
) -> PerformanceSummary | None:
    """날짜 내림차순(날짜당 1건) 이력에서 최근 성과를 합친다.

    기준은 오늘이 아니라 **그 감시의 가장 최근 기록 날짜**다. 업로드가 매일이라는
    보장이 없어서, 오늘 기준으로 자르면 지난주에 올린 사람은 전부 "성과 없음"이 된다.
    성과 값이 한 건도 없으면 None — 0원으로 보여 주지 않는다.
    """
    if not snapshots_desc:
        return None
    until = snapshots_desc[0].stat_date
    floor = until - timedelta(days=PERF_WINDOW_DAYS)
    window = [
        s
        for s in snapshots_desc
        if s.stat_date > floor
        and (s.cost is not None or s.conversions is not None or s.conv_amount is not None)
    ]
    if not window:
        return None
    cost = _sum_optional([s.cost for s in window])
    conv_amount = _sum_optional([s.conv_amount for s in window])
    return PerformanceSummary(
        since=min(s.stat_date for s in window),
        until=until,
        days=len(window),
        cost=int(cost) if cost is not None else None,
        conversions=_sum_optional([s.conversions for s in window]),
        conv_amount=int(conv_amount) if conv_amount is not None else None,
    )


def rank_trend(
    snapshots_desc: list[KeywordRankSnapshot],
) -> list[KeywordRankSnapshot]:
    """날짜 내림차순(날짜당 1건) 이력에서 최근 TREND_WINDOW_DAYS 일을 오름차순으로.

    성과 요약과 같은 이유로 기준은 오늘이 아니라 **그 감시의 최신 기록 날짜**다.
    빠진 날짜는 채우지 않는다 — 화면이 날짜 간격대로 그려 빈 구간을 드러낸다.
    """
    if not snapshots_desc:
        return []
    floor = snapshots_desc[0].stat_date - timedelta(days=TREND_WINDOW_DAYS)
    return [s for s in reversed(snapshots_desc) if s.stat_date > floor]


def ranked_history(snapshots_desc: list[KeywordRankSnapshot]) -> list[float]:
    """자동 허용 오차를 잴 순위들 — 최근 AUTO_TOLERANCE_WINDOW 건 중 순위가 있는 날만.

    노출이 없던 날(순위 None)은 변동폭에 넣지 않는다 — 순위가 아니라 "없음"이다.
    """
    return [
        s.avg_rank
        for s in snapshots_desc[:AUTO_TOLERANCE_WINDOW]
        if s.avg_rank is not None and s.impressions > 0
    ]


def effective_tolerance(watch: KeywordWatch, snapshots_desc: list[KeywordRankSnapshot]) -> float:
    """이 감시가 지금 쓰는 허용 오차.

    - 직접 입력(manual): watch.tolerance 그대로 — 자동을 켜지 않은 감시는 예전과 완전히 같다.
    - 자동(auto): 최근 30건 순위의 평소 변동폭. 순위 기록이 14건 미만이면 0.5.
    """
    if watch.tolerance_mode != "auto":
        return watch.tolerance
    ranks = ranked_history(snapshots_desc)
    if len(ranks) < AUTO_TOLERANCE_MIN_RECORDS:
        return AUTO_FALLBACK_TOLERANCE
    return auto_tolerance(ranks)


def is_breached(
    watch: KeywordWatch,
    avg_rank: float | None,
    impressions: int,
    tolerance: float | None = None,
) -> bool:
    """하루치 관측이 목표 이탈인지 — 알림(M3)도 이 판정 하나를 쓴다.

    tolerance 를 주지 않으면 watch.tolerance(직접 입력값). 자동 모드는 이력이 있어야
    값이 나오므로 호출부(compute_streak)가 effective_tolerance 로 구해 넘긴다.
    """
    if avg_rank is None or impressions <= 0:
        return watch.alert_on_no_impression
    return avg_rank > watch.target_rank + (watch.tolerance if tolerance is None else tolerance)


def compute_streak(
    watch: KeywordWatch, snapshots_desc: list[KeywordRankSnapshot]
) -> int:
    """최신 날짜부터 거슬러 세는 연속 이탈 횟수. 이탈 아닌 날을 만나면 멈춘다.

    허용 오차는 같은 이력으로 한 번 정한다 — 자동 모드에서 날짜마다 기준이 바뀌면
    "어제는 이탈, 오늘 다시 보니 아님"처럼 판정이 흔들린다.
    """
    tolerance = effective_tolerance(watch, snapshots_desc)
    streak = 0
    for snap in snapshots_desc:
        if not is_breached(watch, snap.avg_rank, snap.impressions, tolerance):
            break
        streak += 1
    return streak


def recompute_streak(db: Session, watch: KeywordWatch) -> None:
    """저장된 이력으로 연속 이탈을 다시 센다.

    breach_streak 은 target_rank·tolerance·alert_on_no_impression 으로부터 만들어진
    값이라, 그 설정을 고치면 같이 다시 계산해야 한다. 그러지 않으면 목표를 3위에서
    50위로 늘려도 "하락" 뱃지가 그대로 남고, 반대로 목표를 조여도 다음 업로드
    전까지는 아무 일도 일어나지 않는다.
    """
    repo = KeywordWatchRepository(db)
    watch.breach_streak = (
        compute_streak(watch, repo.recent_desc(watch.id, _STREAK_WINDOW))
        if watch.status == "active"
        else watch.breach_streak
    )


@dataclass
class IngestSummary:
    stat_date: date
    matched_watches: int = 0
    inserted: int = 0
    updated: int = 0
    unmatched_keywords: list[str] = field(default_factory=list)
    watches_no_data: list[str] = field(default_factory=list)


def _sum_optional(values: list) -> float | None:
    """있는 값만 더한다. 전부 None 이면 None — "모름"을 0 으로 바꾸지 않는다."""
    present = [v for v in values if v is not None]
    return sum(present) if present else None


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

    matched_keywords: set[str] = set()
    now = datetime.now(timezone.utc)

    # 1단계 — 매칭만 먼저 끝낸다. 스냅샷 조회·이력 조회를 감시마다 반복하지 않고
    # 매칭된 것들에 대해 한 번씩만 날리기 위해서다.
    # (예전에는 감시 하나마다 get_snapshot 1쿼리 + recent_desc 1쿼리가 돌아,
    #  감시 N건이면 업로드마다 1+2N 쿼리였다.)
    matched: list[tuple[KeywordWatch, list[RankObservation]]] = []
    for watch in watches:
        key = normalize_keyword(watch.keyword)
        rows = _rows_for_watch(watch, by_keyword.get(key, []))
        if not rows:
            if watch.status == "active":
                summary.watches_no_data.append(watch.keyword)
                # 확인은 했다 — 이 줄이 없으면 매번 평가를 돌려도 "한 번도 확인 안 함"으로 남는다.
                watch.last_checked_at = now
            continue
        matched_keywords.add(key)
        summary.matched_watches += 1
        matched.append((watch, rows))

    # 2단계 — 같은 날짜·출처의 기존 스냅샷을 한 쿼리로 가져와 upsert 한다.
    existing_by_watch = repo.get_snapshots_bulk(
        [w.id for w, _ in matched], stat_date, source
    )
    for watch, rows in matched:
        avg_rank, impressions, clicks = _merge_observations(rows)
        cost, conversions, conv_amount = _merge_performance(rows)
        existing = existing_by_watch.get(watch.id)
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
            summary.inserted += 1
        else:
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
            summary.updated += 1

        watch.last_checked_at = now

    # 3단계 — 새 스냅샷이 조회에 보이도록 한 번만 flush 하고, 감시별 최근 이력을
    # 한 쿼리로 끌어와 연속 이탈을 재계산한다.
    if matched:
        db.flush()
        history_by_watch = repo.recent_desc_bulk(
            [w.id for w, _ in matched], _STREAK_WINDOW
        )
        for watch, _ in matched:
            if watch.status == "active":
                watch.breach_streak = compute_streak(
                    watch, history_by_watch.get(watch.id, [])
                )

    summary.unmatched_keywords = sorted(
        {
            rows[0].keyword
            for key, rows in by_keyword.items()
            if key not in matched_keywords
        }
    )
    return summary
