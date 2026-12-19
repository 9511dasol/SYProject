"""키워드 순위 모니터링 — 목록 화면의 성과 요약과 순위 추이.

감시 목록과 알림 메일이 "이 키워드가 얼마짜리인가"(최근 성과 합계)와 최근 순위 흐름을
보여 줄 때 쓰는 계산을 모아 둔다. 모두 날짜 내림차순 이력을 받는 순수 함수다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from app.models.keyword_watch_model import KeywordRankSnapshot
from app.services.rank.judgement import AUTO_TOLERANCE_WINDOW

# "이 키워드가 얼마짜리인가"를 말할 때 보는 기간. 하루치는 요일을 타고, 한 달은
# 지금 상태를 흐린다 — 주 단위가 광고 운영에서 가장 흔히 비교하는 단위다.
PERF_WINDOW_DAYS = 7

# 목록의 미니 추이(스파크라인)·직전 대비 변화가 보는 기간. 2주면 요일 효과 두 바퀴와
# "언제부터 빠지기 시작했나"가 함께 보이고, 목록 응답도 감시당 14점으로 가볍다.
TREND_WINDOW_DAYS = 14

# 목록 응답 하나가 이력을 한 번 읽어 성과 요약과 추이를 같이 만든다 — 둘 중 긴 쪽.
LIST_HISTORY_DAYS = max(PERF_WINDOW_DAYS, TREND_WINDOW_DAYS)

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


def _sum_optional(values: list) -> float | None:
    """있는 값만 더한다. 전부 None 이면 None — "모름"을 0 으로 바꾸지 않는다."""
    present = [v for v in values if v is not None]
    return sum(present) if present else None
