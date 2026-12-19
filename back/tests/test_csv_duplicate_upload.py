"""CSV 업로드 — 내용이 똑같은 파일이 두 번 들어오면 파싱·저장 전에 400 으로 막는다.

같은 매체 CSV 를 'report.csv'·'report (1).csv' 처럼 이름만 바꿔 두 번 올리면 매체 수치는
두 파일을 더해 두 배로 저장되고, 전환은 행 중복 제거로 한 번만 잡혀 ROAS 가 반으로 보였다.
화면(fileKind.ts)이 먼저 빼지만, 서버도 세 CSV 엔드포인트(/upload·/preview·/export)에서
같은 규칙으로 거른다.

이름·크기가 같아도 내용이 다르면 다른 파일이다 — 그런 파일과 평범한 여러 파일 업로드는
예전처럼 받아야 한다.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.core.security import get_current_user, get_db
from app.models.company_model import Company
from app.models.marketing_model import MarketingData
from app.models.user_model import User
from app.routers import marketing_router
from app.services import task_store
from app.services.marketing_service import MarketingService
from tests.test_marketing_google_upload import CAMPAIGN_HEADER, CONVERSION_HEADER, _google_csv

_TABLES = [
    "companies", "users", "marketing_data", "marketing_period_meta",
    "undo_snapshots", "background_tasks", "audit_logs", "system_settings",
]

_DUPLICATE_DETAIL = (
    "같은 내용의 파일이 두 번 들어 있습니다: report.csv, report (1).csv — 하나만 올려 주세요."
)


def _campaign_csv(impressions: str = "797") -> bytes:
    return _google_csv(
        "(HM) weekly_캠페인데이터",
        CAMPAIGN_HEADER,
        [["2026-07-01", "검색", "PC_아이비김영", "B_자사브랜드", "컴퓨터", impressions, "613", "54312.07"]],
    )


def _conversion_csv() -> bytes:
    return _google_csv(
        "(HM) weekly_전환데이터",
        CONVERSION_HEADER,
        [["2026-07-01", "검색", "PC_아이비김영", "B_자사브랜드", "컴퓨터", "인강구매완료", "2.00", "100000.00"]],
    )


@pytest.fixture
def session_factory(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    for name in _TABLES:
        Base.metadata.tables[name].create(engine)
    factory = sessionmaker(bind=engine)

    from app.repositories import marketing_repo as repo_module

    monkeypatch.setattr(marketing_router, "SessionLocal", factory)
    monkeypatch.setattr(task_store, "SessionLocal", factory)
    monkeypatch.setattr(repo_module, "SessionLocal", factory)
    monkeypatch.setattr(repo_module, "engine", engine)

    db = factory()
    db.add(Company(id=1, name="sy"))
    db.add(User(id=1, email="admin@a.com", hashed_password="x", role="admin", company_id=1))
    db.commit()
    db.close()
    try:
        yield factory
    finally:
        engine.dispose()


@pytest.fixture
def client(session_factory):
    app = FastAPI()
    app.include_router(marketing_router.router)
    db = session_factory()
    user = db.query(User).filter(User.id == 1).one()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
        db.close()


@pytest.fixture
def classified(monkeypatch) -> list[list[str]]:
    """서비스가 파일을 읽기 시작했는지(분류에 넘어온 파일 이름) 기록한다."""
    calls: list[list[str]] = []
    real = MarketingService._classify

    def spy(self, files):
        calls.append([name for _, name in files])
        return real(self, files)

    monkeypatch.setattr(MarketingService, "_classify", spy)
    return calls


def _post(client, path: str, *files: tuple[str, bytes]):
    return client.post(
        f"/api/marketing{path}",
        files=[("files", (name, content, "text/csv")) for name, content in files],
    )


def _saved_rows(session_factory) -> list[tuple]:
    db = session_factory()
    try:
        return [
            (r.campaign_type, r.impressions, r.clicks)
            for r in db.query(MarketingData).order_by(MarketingData.campaign_type)
        ]
    finally:
        db.close()


def _task_count(session_factory) -> int:
    db = session_factory()
    try:
        return len(db.execute(Base.metadata.tables["background_tasks"].select()).fetchall())
    finally:
        db.close()


# ── 같은 내용이 두 번 → 400, 아무것도 읽거나 저장하지 않는다 ────────────────────


@pytest.mark.parametrize("path", ["/upload", "/preview", "/export"])
def test_same_media_file_twice_under_other_name_is_rejected(
    client, session_factory, classified, path
):
    media = _campaign_csv()
    res = _post(client, path, ("report.csv", media), ("report (1).csv", media))

    assert res.status_code == 400
    assert res.json()["detail"] == _DUPLICATE_DETAIL
    assert classified == []  # 파싱 전에 막혔다
    assert _saved_rows(session_factory) == []
    assert _task_count(session_factory) == 0  # /upload 도 작업을 만들지 않는다


def test_same_conversion_file_twice_is_rejected_too(client, session_factory, classified):
    """전환 파일은 행 중복 제거로 결과가 안 바뀌지만, 규칙을 하나로 두려고 똑같이 막는다."""
    media, conv = _campaign_csv(), _conversion_csv()
    res = _post(
        client, "/preview",
        ("캠페인.csv", media), ("report.csv", conv), ("report (1).csv", conv),
    )

    assert res.status_code == 400
    assert res.json()["detail"] == _DUPLICATE_DETAIL
    assert classified == []
    assert _saved_rows(session_factory) == []


# ── 받아야 하는 업로드는 예전 그대로 ──────────────────────────────────────────


def test_same_name_and_size_but_different_content_is_accepted(client, session_factory):
    """이름·크기가 같아도 내용이 다르면 둘 다 받는다 — 숫자는 두 파일을 더한다."""
    first, second = _campaign_csv("797"), _campaign_csv("798")
    assert len(first) == len(second)

    res = _post(client, "/preview", ("report.csv", first), ("report.csv", second))

    assert res.status_code == 200
    assert _saved_rows(session_factory) == [("구글SA", 797 + 798, 613 * 2)]


def test_single_file_upload_is_unchanged(client, session_factory):
    res = _post(client, "/preview", ("report.csv", _campaign_csv()))

    assert res.status_code == 200
    assert _saved_rows(session_factory) == [("구글SA", 797, 613)]


@pytest.mark.parametrize("path", ["/upload", "/preview", "/export"])
def test_media_and_conversion_together_are_accepted(client, session_factory, classified, path):
    res = _post(
        client, path, ("캠페인.csv", _campaign_csv()), ("전환.csv", _conversion_csv())
    )

    assert res.status_code == 200
    assert classified == [["캠페인.csv", "전환.csv"]]
