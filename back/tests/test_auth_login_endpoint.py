"""/api/auth/login 통합 동작.

레포지토리 단위 테스트(test_login_lockout)가 검증하는 잠금 로직이 실제로
HTTP 429로 번역되는지, 정상 로그인은 그대로 동작하는지 확인한다.

app.main 전체를 띄우면 lifespan이 실제 DB에 마이그레이션을 걸므로,
auth_router만 얹은 최소 앱에 SQLite 세션을 주입해서 검증한다.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.rate_limit import limiter
from app.core.security import get_db
from app.core.settings import settings
from app.models.company_model import Company
from app.models.user_model import User
from app.repositories.user_repo import UserRepository
from app.routers import auth_router

_EMAIL = "login-test@example.com"
_PASSWORD = "correct-horse-battery"


@pytest.fixture
def client(monkeypatch):
    # 테스트마다 다른 X-Forwarded-For 로 IP 제한 카운터를 나눈다 — 운영 기본값은 신뢰 끔이라
    # 여기서만 켠다(IP 판별 규칙은 test_bff_auth 가 다룬다).
    monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", True)
    # TestClient는 동기 엔드포인트를 스레드풀에서 실행하므로, 같은 인메모리 DB를
    # 여러 스레드가 공유할 수 있게 StaticPool + check_same_thread=False 로 연다.
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    # 로그인이 소속 기업 상태(ensure_company_access)를 검사하므로 companies 도 만든다.
    Company.__table__.create(engine)
    User.__table__.create(engine)
    Session = sessionmaker(bind=engine)

    session = Session()
    session.add(Company(id=1, name="sy"))
    session.commit()
    UserRepository(session).create_user(email=_EMAIL, password=_PASSWORD, company_id=1)

    app = FastAPI()
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    app.include_router(auth_router.router)
    app.dependency_overrides[get_db] = lambda: session

    try:
        tc = TestClient(app)
        tc.db = session  # 계정·기업 상태를 바꿔 보는 테스트용
        yield tc
    finally:
        app.dependency_overrides.clear()
        session.close()
        engine.dispose()


def _login(client: TestClient, password: str, ip: str):
    return client.post(
        "/api/auth/login",
        json={"email": _EMAIL, "password": password},
        headers={"X-Forwarded-For": ip},  # 테스트끼리 rate limit 카운터가 섞이지 않게
    )


def test_valid_credentials_return_tokens(client):
    response = _login(client, _PASSWORD, "198.51.100.10")
    assert response.status_code == 200
    body = response.json()
    assert body["access_token"] and body["refresh_token"]
    assert body["user"]["email"] == _EMAIL


def test_wrong_password_returns_401(client):
    response = _login(client, "wrong", "198.51.100.11")
    assert response.status_code == 401


def test_repeated_failures_lock_the_account_with_429(client):
    ip = "198.51.100.12"
    for _ in range(settings.LOGIN_MAX_FAILED_ATTEMPTS - 1):
        assert _login(client, "wrong", ip).status_code == 401

    locked = _login(client, "wrong", ip)
    assert locked.status_code == 429
    assert "Retry-After" in locked.headers

    # 잠긴 뒤에는 올바른 비밀번호도 거부한다
    assert _login(client, _PASSWORD, ip).status_code == 429


# ── 비밀번호는 맞지만 들어올 수 없는 계정 ────────────────────────────────────
#
# 화면은 로그인 401 을 전부 "비밀번호 틀림"으로 안내한다. 그래서 비밀번호가 맞은 뒤의
# 거절(비활성 계정·기업 정지·체험 만료)은 403 + 원인 문구로 돌려줘야 한다. 예전에는
# 비활성 계정에 토큰을 내줘 첫 요청에서 이유 없이 튕겼고, 기업 정지·체험 만료는 401
# 이라 "비밀번호 틀림"으로 보였다.

def _user(client) -> User:
    return client.db.query(User).filter_by(email=_EMAIL).one()


def _company(client) -> Company:
    return client.db.get(Company, 1)


def test_inactive_user_is_rejected_with_403_and_reason(client):
    _user(client).is_active = False
    client.db.commit()

    response = _login(client, _PASSWORD, "198.51.100.20")

    assert response.status_code == 403
    assert "비활성화된 계정" in response.json()["detail"]
    assert "access_token" not in response.json()


def test_inactive_user_with_wrong_password_still_gets_the_generic_401(client):
    """계정 상태는 비밀번호가 맞은 뒤에만 알려 준다 — 틀린 시도에 드러나면 안 된다."""
    _user(client).is_active = False
    client.db.commit()

    response = _login(client, "wrong", "198.51.100.21")

    assert response.status_code == 401
    assert "비활성" not in response.json()["detail"]


def test_suspended_company_is_rejected_with_403_and_reason(client):
    _company(client).is_active = False
    client.db.commit()

    response = _login(client, _PASSWORD, "198.51.100.22")

    assert response.status_code == 403
    assert response.json()["detail"] == "소속 기업이 비활성화되었습니다."


def test_expired_trial_is_rejected_with_403_and_reason(client):
    from datetime import datetime, timedelta, timezone

    company = _company(client)
    company.is_trial = True
    company.expires_at = datetime.now(timezone.utc) - timedelta(days=1)
    client.db.commit()

    response = _login(client, _PASSWORD, "198.51.100.23")

    assert response.status_code == 403
    assert response.json()["detail"] == "체험 기간이 종료되었습니다."
