"""키워드 순위 모니터링 — 예전 import 경로를 지키는 재수출 모듈.

본체는 app/services/rank/ 아래 세 모듈로 나뉘었다: 목록 화면의 성과 요약·추이
(performance), 목표 이탈 판정(judgement), 관측값 적재(ingest). 라우터·체험 데모·
테스트가 쓰던 이름을 여기서 그대로 다시 내보낸다.
"""

from __future__ import annotations

from app.services.rank.ingest import ingest_observations
from app.services.rank.judgement import (
    AUTO_FALLBACK_TOLERANCE,
    AUTO_TOLERANCE_MIN_RECORDS,
    AUTO_TOLERANCE_WINDOW,
    compute_streak,
    effective_tolerance,
    is_breached,
    ranked_history,
    recompute_streak,
)
from app.services.rank.performance import (
    LIST_HISTORY_RECORDS,
    PERF_WINDOW_DAYS,
    rank_trend,
    summarize_performance,
)

__all__ = [
    "AUTO_FALLBACK_TOLERANCE",
    "AUTO_TOLERANCE_MIN_RECORDS",
    "AUTO_TOLERANCE_WINDOW",
    "LIST_HISTORY_RECORDS",
    "PERF_WINDOW_DAYS",
    "compute_streak",
    "effective_tolerance",
    "ingest_observations",
    "is_breached",
    "rank_trend",
    "ranked_history",
    "recompute_streak",
    "summarize_performance",
]
