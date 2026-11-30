"""/edit 요청·응답 형태.

응답은 언제나 JSON(시안 N장, base64)이다. 예전에는 프런트·백엔드 배포 시차 동안
`count` 를 보내지 않는 옛 탭에 이미지 1장을 바이너리로 돌려주는 과도기 분기가
있었다. 그 분기를 지우면서 `count` 를 필수로 바꿨다 — 생략한 요청에 JSON 을 주면
옛 클라이언트가 그걸 이미지라고 믿는 깨진 결과를 **오류 없이** 만들기 때문에,
조용히 받지 말고 거절해서 새로고침하게 한다.
"""

import base64
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.ai_budget import require_ai_budget
from app.core.rate_limit import limiter
from app.core.security import get_current_user, get_db
from app.models.system_setting_model import SystemSetting
from app.models.user_model import User
from app.routers import image_filter_router
from app.services.image_filter_service import EditResult, EditVariant

_PNG = b"\x89PNG-fake"


@pytest.fixture
def client(monkeypatch):
    async def fake_edit_variants(**kwargs):
        count = kwargs["count"]
        return (
            EditResult(
                variants=[
                    EditVariant(
                        image_base64=base64.b64encode(_PNG).decode("ascii"),
                        mime="image/jpeg",
                        filename=f"edited_{i + 1}.jpg",
                    )
                    for i in range(count)
                ],
                failed=0,
                provider="Gemini (test)",
            ),
            None,
        )

    monkeypatch.setattr(image_filter_router, "edit_variants", fake_edit_variants)
    monkeypatch.setattr(image_filter_router, "log_ai_usage", lambda **kwargs: None)
    # 이 파일의 관심사는 응답 형태(JSON vs 바이너리)다 — 결과 보관은
    # test_image_filter_history 가 검증하므로 여기선 꺼서 실제 스토리지 호출을 막는다.
    monkeypatch.setattr(image_filter_router, "_persist_edit_record", lambda *a, **k: None)

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SystemSetting.__table__.create(engine)  # 기능 플래그 조회용 (비어 있으면 허용)
    session = sessionmaker(bind=engine)()

    app = FastAPI()
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    app.include_router(image_filter_router.router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_current_user] = lambda: User(
        id=1, email="user@example.com", role="member", company_id=1
    )
    app.dependency_overrides[require_ai_budget] = lambda: None
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
        session.close()
        engine.dispose()


def _post(client, data: dict):
    return client.post(
        "/api/image-filter/edit",
        files={"file": ("img.jpg", b"\xff\xd8\xff" + b"0" * 100, "image/jpeg")},
        data=data,
    )


# ── count 는 필수 ────────────────────────────────────────────────────────────

def test_without_count_the_request_is_rejected(client, monkeypatch):
    """생략하면 422 — 이미지 생성(과금)까지 가지 않아야 한다."""
    called = []

    async def spy(**kwargs):
        called.append(kwargs)
        raise AssertionError("count 없이 생성까지 가면 안 된다")

    monkeypatch.setattr(image_filter_router, "edit_variants", spy)
    res = _post(client, {"prompt": "배경을 하얗게"})

    assert res.status_code == 422
    assert called == []


# ── 응답 형태 ────────────────────────────────────────────────────────────────

def test_with_count_the_response_is_json_with_that_many_variants(client):
    res = _post(client, {"prompt": "배경을 하얗게", "count": "4"})

    assert res.status_code == 200
    assert res.headers["content-type"].startswith("application/json")
    body = json.loads(res.content)
    assert len(body["variants"]) == 4
    assert body["provider"] == "Gemini (test)"


def test_count_above_the_cap_is_rejected(client):
    """상한은 화면이 아니라 서버가 막는다 — 요청을 직접 만들면 화면을 우회한다."""
    assert _post(client, {"prompt": "x", "count": "7"}).status_code == 422


def test_count_below_one_is_rejected(client):
    assert _post(client, {"prompt": "x", "count": "0"}).status_code == 422
