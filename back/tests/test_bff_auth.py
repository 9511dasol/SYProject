"""BFF ↔ 백엔드 공유 비밀 헤더와 클라이언트 IP 판별.

백엔드 포트가 인터넷에 열려 있으면 누구나 BFF 를 건너뛰고 직접 붙을 수 있다. 그때
X-Forwarded-For 를 바꿔 가며 로그인 IP 제한을 피하고 계정 잠금을 악용할 수 있었다.
BFF_SHARED_SECRET 을 설정하면 BFF 를 거친 요청만 받고, 실제 브라우저 IP 는 비밀이
맞는 요청의 X-Client-IP 로만 믿는다. 설정 전에는 아무것도 바뀌지 않아야 한다.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

import app.main as main
from app.core import rate_limit
from app.core.settings import settings

_SECRET = "s3cret-for-tests-only"


@pytest.fixture
def client():
    app = FastAPI()
    app.middleware("http")(main.require_bff_secret)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/api/ping")
    def ping():
        return {"pong": True}

    return TestClient(app)


def test_without_a_configured_secret_nothing_changes(client, monkeypatch):
    monkeypatch.setattr(settings, "BFF_SHARED_SECRET", "")
    assert client.get("/api/ping").status_code == 200


def test_configured_secret_rejects_direct_access(client, monkeypatch):
    monkeypatch.setattr(settings, "BFF_SHARED_SECRET", _SECRET)
    assert client.get("/api/ping").status_code == 403
    assert client.get("/api/ping", headers={"X-BFF-Secret": "wrong"}).status_code == 403


def test_configured_secret_accepts_the_bff(client, monkeypatch):
    monkeypatch.setattr(settings, "BFF_SHARED_SECRET", _SECRET)
    assert client.get("/api/ping", headers={"X-BFF-Secret": _SECRET}).status_code == 200


def test_healthz_stays_open_for_monitoring(client, monkeypatch):
    monkeypatch.setattr(settings, "BFF_SHARED_SECRET", _SECRET)
    assert client.get("/healthz").status_code == 200


# ── 클라이언트 IP ────────────────────────────────────────────────────────────

def _request(headers: dict[str, str], client_host: str = "198.51.100.1") -> Request:
    return Request({
        "type": "http",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": (client_host, 1234),
    })


def test_client_ip_comes_from_the_bff_when_the_secret_matches(monkeypatch):
    monkeypatch.setattr(settings, "BFF_SHARED_SECRET", _SECRET)
    req = _request({"X-BFF-Secret": _SECRET, "X-Client-IP": "203.0.113.9"})
    assert rate_limit.client_ip(req) == "203.0.113.9"


def test_client_ip_header_is_ignored_without_the_secret(monkeypatch):
    """직접 붙은 요청이 IP 를 골라 쓸 수 있으면 IP 제한이 무의미해진다."""
    monkeypatch.setattr(settings, "BFF_SHARED_SECRET", _SECRET)
    req = _request({"X-Client-IP": "203.0.113.9", "X-Forwarded-For": "203.0.113.10"})
    assert rate_limit.client_ip(req) == "198.51.100.1"


def test_forwarded_for_is_not_trusted_by_default():
    assert settings.model_fields["TRUST_PROXY_HEADERS"].default is False
