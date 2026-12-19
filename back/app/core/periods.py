"""연·월 기간 다루는 공통 규칙 — 기간 라벨('26년 7월'), 전월, 월 일수.

같은 식이 라우터·엑셀·주간 RAW 리더에 따로 있던 것을 한곳에 모았다.
표준 라이브러리만 쓴다(어디서든 import 해도 순환이 생기지 않게).
"""

from __future__ import annotations

import calendar
import re

_PERIOD_RE = re.compile(r"(\d{2,4})\s*년\s*(\d{1,2})\s*월")


def period_label(year: int, month: int) -> str:
    """(2026, 11) → '26년 11월' — 업로드 모달·라우터·주간 RAW 가 함께 쓰는 표기."""
    return f"{year % 100}년 {month}월"


def parse_period_label(label: str) -> tuple[int, int] | None:
    """'26년 11월' → (2026, 11). 읽을 수 없으면 None."""
    m = _PERIOD_RE.search(str(label))
    if not m:
        return None
    year = int(m.group(1))
    return (year + 2000 if year < 100 else year, int(m.group(2)))


def previous_month(year: int, month: int) -> tuple[int, int]:
    """해당 연월의 직전 달 (연, 월) — 1월이면 전년 12월."""
    return (year - 1, 12) if month == 1 else (year, month - 1)


def days_in_month(year: int, month: int) -> int:
    """그 달의 일수."""
    return calendar.monthrange(year, month)[1]
