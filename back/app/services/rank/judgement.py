"""키워드 순위 모니터링 — 목표 이탈 판정.

판정이 이 기능의 심장이라 순수 함수로 분리해 두었다(is_breached / compute_streak).
허용 오차(직접 입력·자동)와 연속 이탈 계산을 여기 모아 둔다.

연속 이탈을 "+1 누적"이 아니라 이력에서 매번 재계산하는 이유: 같은 날짜 보고서를
다시 올리거나 지난 날짜를 늦게 올려도 숫자가 틀어지지 않는다 — 업로드가 몇 번이든
결과는 이력이 말하는 그대로다.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.keyword_watch_model import KeywordRankSnapshot, KeywordWatch
from app.repositories.keyword_watch_repo import KeywordWatchRepository
from app.services.insight.tolerance import auto_tolerance

# 연속 이탈 재계산 때 보는 최근 이력 수. breaches_required 상한(10)보다 넉넉하면 된다.
STREAK_WINDOW = 30

# ── 허용 오차 자동 모드 (기능 B · B7) ────────────────────────────────────────
# 최근 몇 건의 순위로 평소 변동폭을 재는지 (기획 4-4: 최근 30건)
AUTO_TOLERANCE_WINDOW = 30
# 순위가 있는 기록이 이보다 적으면 자동을 골라도 AUTO_FALLBACK_TOLERANCE 로 동작한다 —
# 열흘치로 잰 변동폭은 우연에 가깝다. 화면은 "기록이 쌓이면 자동으로 전환됩니다"로 안내한다.
AUTO_TOLERANCE_MIN_RECORDS = 14
AUTO_FALLBACK_TOLERANCE = 0.5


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
        compute_streak(watch, repo.recent_desc(watch.id, STREAK_WINDOW))
        if watch.status == "active"
        else watch.breach_streak
    )
