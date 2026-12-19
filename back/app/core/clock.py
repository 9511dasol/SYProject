"""시간 다루는 공통 규칙 — 서비스 기준 시간대의 "오늘", 시간대 없는 값의 UTC 해석.

운영 컨테이너는 UTC 라 `date.today()` 는 한국 날짜보다 하루 늦을 수 있다 — 한국 시간
0시~9시(UTC 전날 15시~24시)에는 UTC 날짜가 아직 어제다. 순위 수집 크론은 한국 시간
08시에 돌기 때문에, `date.today() - 1일`로 "전일"을 구하면 그저께 순위를 받아 알림이
하루 늦었다.

날짜 경계가 제품의 뜻을 갖는 곳(전일 수집, 리포트 기준일, 체험 샘플의 마지막 날)은
모두 local_today 를 쓴다. 기준 시간대는 크론과 같은 설정값(SCHEDULER_TIMEZONE)이다.

aware_utc 는 DB 에서 읽은 시각을 비교하기 전에 시간대를 맞추는 데 쓴다.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from app.core.settings import settings


def local_today() -> date:
    """서비스 기준 시간대(기본 Asia/Seoul)의 오늘 날짜."""
    return datetime.now(ZoneInfo(settings.SCHEDULER_TIMEZONE)).date()


def aware_utc(dt: datetime | None) -> datetime | None:
    """시간대 없는 값을 UTC 로 본다.

    DateTime(timezone=True) 로 선언해도 SQLite 는 시간대를 잃는다. 그대로 비교하면
    "can't compare offset-naive and offset-aware datetimes" 로 터지는데, 하필
    쿨다운 계산처럼 한참 뒤에야 조건이 맞는 경로라 평소엔 드러나지 않는다.
    """
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
