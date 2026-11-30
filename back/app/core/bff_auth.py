"""BFF(Next.js 서버) ↔ 백엔드 사이의 공유 비밀 헤더.

브라우저는 백엔드를 직접 부르지 않는다 — 모든 요청이 Vercel 의 BFF 를 거친다. 그런데
백엔드 포트가 인터넷에 열려 있으면 누구나 BFF 를 건너뛰고 직접 붙을 수 있다. 그러면
X-Forwarded-For 를 마음대로 바꿔 로그인 IP 제한을 피하고, 계정 잠금을 악용할 수 있다.

BFF_SHARED_SECRET 을 설정하면 백엔드는 이 헤더가 맞는 요청만 받는다. 설정하지 않으면
지금까지와 똑같이 동작한다 — 코드 배포와 비밀값 설정을 따로 할 수 있게 하기 위해서다
(Vercel 에 먼저 넣고, 그다음 백엔드에 넣으면 끊기는 구간이 없다).
"""

import hmac

from fastapi import Request

from app.core.settings import settings

BFF_SECRET_HEADER = "X-BFF-Secret"
#: BFF 가 실제 브라우저 IP 를 실어 보내는 헤더. 비밀 헤더가 맞을 때만 믿는다.
CLIENT_IP_HEADER = "X-Client-IP"

#: 비밀 헤더 없이도 받는 경로 — 컨테이너 헬스체크·배포 확인·외부 가동 감시용.
EXEMPT_PATHS = frozenset({"/healthz"})


def bff_secret_required() -> bool:
    return bool(settings.BFF_SHARED_SECRET)


def has_valid_bff_secret(request: Request) -> bool:
    expected = settings.BFF_SHARED_SECRET
    if not expected:
        return False
    given = request.headers.get(BFF_SECRET_HEADER, "")
    # 길이·내용에 따른 응답 시간 차이로 값을 추측하지 못하게 상수 시간 비교를 쓴다.
    return hmac.compare_digest(given.encode(), expected.encode())
