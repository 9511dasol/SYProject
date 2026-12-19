"""순위 기능의 공통 어휘 — 관측값·공급자 오류·키워드 정규화.

순위를 어디서 얻든(보고서 업로드, 네이버 검색광고 API) 상위 로직
(적재·이탈 판정·알림)은 같아야 한다. 출처는 RankObservation 목록만 내놓고,
그 뒤는 rank_monitor_service 가 공통으로 처리한다.

"같은 키워드"의 기준(normalize_keyword)도 여기 둔다 — 저장소·수집기·파서가
모두 같은 규칙으로 비교해야 하고, 파일 파서(pandas)에 묶일 이유가 없다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class RankObservation:
    """키워드 하루치 관측값 — 공급자가 무엇이든 이 모양으로 수렴한다."""

    keyword: str
    device: str  # "all" | "pc" | "mobile"
    stat_date: date
    avg_rank: float | None  # None = 노출 없음
    impressions: int = 0
    clicks: int = 0
    # 성과 지표 — None 은 "출처가 주지 않음"이다(0 과 구분한다).
    cost: int | None = None  # 광고비(원)
    conversions: float | None = None  # 전환수
    conv_amount: int | None = None  # 전환매출액(원)


class RankProviderError(Exception):
    """공급자 실패 — 원인 코드를 함께 담아 감시 행에 그대로 기록할 수 있게 한다.

    코드 체계(예: AUTH_ERROR / KEYWORD_NOT_FOUND / QUOTA_EXCEEDED / PROVIDER_DOWN)는
    M2 API 공급자에서 채워진다. "오류"로 뭉뚱그리면 사용자가 스스로 해결할 수 없다.
    """

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def safe_text(v) -> str:
    """셀 값을 사람이 읽는 문자열로. pandas 의 결측값 표기는 빈 문자열로 떨군다."""
    s = "" if v is None else str(v).strip()
    return "" if s in ("nan", "None", "NaN") else s


def normalize_keyword(v) -> str:
    """키워드 매칭용: 공백 제거 + 소문자화. 네이버는 키워드 내 공백을 구분하지 않는다."""
    return re.sub(r"\s+", "", safe_text(v)).lower()
