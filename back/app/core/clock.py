"""서비스 기준 시간대의 "오늘".

운영 컨테이너는 UTC 라 `date.today()` 는 한국 날짜보다 하루 늦을 수 있다 — 한국 시간
0시~9시(UTC 전날 15시~24시)에는 UTC 날짜가 아직 어제다. 순위 수집 크론은 한국 시간
08시에 돌기 때문에, `date.today() - 1일`로 "전일"을 구하면 그저께 순위를 받아 알림이
하루 늦었다.

날짜 경계가 제품의 뜻을 갖는 곳(전일 수집, 리포트 기준일, 체험 샘플의 마지막 날)은
모두 이 함수를 쓴다. 기준 시간대는 크론과 같은 설정값(SCHEDULER_TIMEZONE)이다.
"""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.core.settings import settings


def local_today() -> date:
    """서비스 기준 시간대(기본 Asia/Seoul)의 오늘 날짜."""
    return datetime.now(ZoneInfo(settings.SCHEDULER_TIMEZONE)).date()
