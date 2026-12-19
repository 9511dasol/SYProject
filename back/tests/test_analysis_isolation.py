"""분석(기능 A·B)이 실패해도 대시보드·코멘트·메일은 나가야 한다.

기여도 분해·변화 시작일·평소 범위·계절 보정은 KPI 위에 얹는 부가 정보다. 예전에는 그중
하나만 예외를 던져도 /summary 전체가 500 이 되어 대시보드가 통째로 비었고, 같은 계산을
쓰는 AI 코멘트·월간 메일도 함께 실패했다. 지금은 실패한 부분만 빼고(기능이 꺼진 것과
같은 모양) 나머지를 그대로 낸다.
"""

import dataclasses
from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.security import get_current_user
from app.models.marketing_model import MarketingData, MarketingPeriodMeta
from app.models.system_setting_model import SystemSetting
from app.models.user_model import User
from app.routers import marketing_router
from app.services import analysis_service, marketing_summary
from app.services.analysis_service import (
    AnalysisService,
    MediaKPI,
    PeriodComparison,
    build_breakdown,
)
from app.services.comment_service import CommentService
from app.services.report_builder_service import ReportBuilderService


@pytest.fixture
def session_factory():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    MarketingData.__table__.create(engine)
    MarketingPeriodMeta.__table__.create(engine)
    SystemSetting.__table__.create(engine)  # 기능 플래그 — 키가 없으면 켜진 것으로 본다
    factory = sessionmaker(bind=engine)
    try:
        yield factory
    finally:
        engine.dispose()


@pytest.fixture
def client(session_factory, monkeypatch):
    monkeypatch.setattr(marketing_router, "SessionLocal", session_factory)
    app = FastAPI()
    app.include_router(marketing_router.router)
    app.dependency_overrides[get_current_user] = lambda: User(
        id=1, email="user@example.com", role="member", company_id=1
    )
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def _seed(session_factory) -> None:
    """9·10월 일별 실적 — 10월에 광고비가 올라 기여도 분해·평소 범위가 모두 나온다."""
    db = session_factory()
    for month, cost in ((9, 100_000), (10, 150_000)):
        for day in range(1, 31):
            db.add(
                MarketingData(
                    company_id=1,
                    report_date=date(2026, month, day),
                    campaign_type="네이버SA",
                    impressions=20_000,
                    clicks=400,
                    cost=cost,
                    conversions=0,
                    conversion_revenue=800_000,
                    signup=0.0,
                    purchase=8,
                    apply=0.0,
                )
            )
    db.commit()
    db.close()


def _summary(client) -> dict:
    res = client.get("/api/marketing/summary", params={"year": 2026, "month": 10})
    assert res.status_code == 200, res.text
    return res.json()


def _boom(*_args, **_kwargs):
    raise RuntimeError("분석 계산 실패")


def test_summary_survives_breakdown_failure(
    client, session_factory, monkeypatch, caplog
):
    _seed(session_factory)
    assert _summary(client)["compare_mom"]["decomposition"] is not None  # 평소엔 나온다

    monkeypatch.setattr(analysis_service, "build_breakdown", _boom)
    body = _summary(client)

    mom = body["compare_mom"]
    assert mom is not None and mom["decomposition"] is None
    assert mom["total"]["cost"] == 3_000_000  # 기간 비교 자체는 그대로
    assert body["total"]["cost"] == 4_500_000
    assert body["usual_range"]  # 기능 B 는 영향받지 않는다
    assert "기여도 분해 계산 실패" in caplog.text


def test_summary_survives_decomposition_shaping_failure(
    client, session_factory, monkeypatch
):
    """분해 결과를 응답 모양으로 바꾸다 실패해도 그 블록만 분해 없이 나간다."""
    _seed(session_factory)
    monkeypatch.setattr(marketing_summary.Decomposition, "from_breakdown", _boom)

    mom = _summary(client)["compare_mom"]
    assert mom is not None and mom["decomposition"] is None


def test_change_start_failure_keeps_the_breakdown(client, session_factory, monkeypatch):
    """변화 시작일 찾기가 실패하면 시작일만 빠지고 분해는 남는다."""
    _seed(session_factory)
    monkeypatch.setattr(analysis_service, "attach_change_starts", _boom)

    d = _summary(client)["compare_mom"]["decomposition"]
    assert d is not None and d["cells"]
    assert all(c["change_start"] is None for c in d["cells"])


def test_summary_survives_usual_range_failure(
    client, session_factory, monkeypatch, caplog
):
    _seed(session_factory)
    before = _summary(client)
    assert before["usual_range"] and before["compare_mom"]["seasonal"] is not None

    monkeypatch.setattr(marketing_summary, "seasonal_adjustments", _boom)
    body = _summary(client)

    # 평소 범위는 계산까지 끝났어도 같이 비운다 — 반쪽짜리 기능 B 를 보여 주지 않는다
    assert body["usual_range"] == []
    assert body["compare_mom"]["seasonal"] == []
    assert body["compare_mom"]["decomposition"] is not None  # 기능 A 는 그대로
    assert "평소 범위·계절 보정 계산 실패" in caplog.text


def test_db_error_in_analysis_rolls_back_and_keeps_going(
    client, session_factory, monkeypatch
):
    """분석 중 DB 오류 — 세션을 되돌려야 뒤따르는 조회가 실패하지 않는다(PostgreSQL)."""
    _seed(session_factory)
    rolled_back = []

    def db_error(db, *_args, **_kwargs):
        orig = db.rollback
        db.rollback = lambda: (rolled_back.append(True), orig())[1]
        raise OperationalError("SELECT 1", {}, Exception("connection reset"))

    monkeypatch.setattr(marketing_summary, "account_data_end", db_error)
    body = _summary(client)

    assert rolled_back
    assert body["usual_range"] == []
    assert body["total"]["cost"] == 4_500_000


def test_summary_error_detail_does_not_leak_exception_text(
    client, session_factory, monkeypatch
):
    """분석 밖(필수 집계)의 실패는 여전히 500 — 다만 예외 문구는 응답에 싣지 않는다."""
    _seed(session_factory)

    def leak(*_a, **_k):
        raise RuntimeError("password=secret")

    monkeypatch.setattr(marketing_summary, "build_report", leak)
    res = client.get("/api/marketing/summary", params={"year": 2026, "month": 10})
    assert res.status_code == 500
    assert "secret" not in res.text


# ── 서비스: 코멘트·메일이 쓰는 compare() ────────────────────────────────────


def test_compare_drops_only_the_failed_breakdown(session_factory, monkeypatch):
    _seed(session_factory)
    db = session_factory()
    try:
        monkeypatch.setattr(analysis_service, "build_breakdown", _boom)
        c = AnalysisService(db, 1, breakdown_enabled=True).compare(2026, 10, 2026, 9)
    finally:
        db.close()

    assert c.breakdown is None and c.yoy_breakdown is None
    assert (c.curr_cost, c.prev_cost) == (4_500_000, 3_000_000)


# ── 프롬프트·메일: 분해 표를 그리다 실패하면 분해 없이 ─────────────────────


class _BrokenStarts(dict):
    def get(self, *_args, **_kwargs):
        raise RuntimeError("표기 실패")

    def __bool__(self) -> bool:
        return True


class _NoLLM:
    def generate_with_usage(self, prompt):
        raise AssertionError("LLM 을 부르면 안 된다")


def _broken_comparison() -> PeriodComparison:
    prev = {
        "네이버SA": MediaKPI(
            "네이버SA",
            impressions=900,
            clicks=400,
            cost=1_000_000,
            conversions=40,
            revenue=9_000_000,
        )
    }
    curr = {
        "네이버SA": MediaKPI(
            "네이버SA",
            impressions=800,
            clicks=300,
            cost=1_200_000,
            conversions=30,
            revenue=6_000_000,
        )
    }
    breakdown = build_breakdown(prev, curr, frozenset({"네이버SA"}))
    assert breakdown is not None and breakdown.decomposition.cells
    broken = dataclasses.replace(breakdown, change_starts=_BrokenStarts())
    return PeriodComparison(
        curr_year=2026,
        curr_month=10,
        prev_year=2026,
        prev_month=9,
        curr_cost=1_200_000,
        prev_cost=1_000_000,
        curr_conversions=30,
        prev_conversions=40,
        curr_revenue=6_000_000,
        prev_revenue=9_000_000,
        breakdown=broken,
    )


def test_prompt_falls_back_to_no_breakdown_when_rendering_fails(caplog):
    c = _broken_comparison()
    prompt = CommentService(_NoLLM()).build_prompt(c)

    assert prompt == CommentService(_NoLLM()).build_prompt(c.without_breakdown())
    assert "기여도 분해 표를 그리지 못했습니다" in caplog.text


def test_mail_falls_back_to_no_breakdown_when_rendering_fails(caplog):
    c = _broken_comparison()
    html = ReportBuilderService().build(c, comment="코멘트")

    assert html == ReportBuilderService().build(c.without_breakdown(), comment="코멘트")
    assert "기여도 분해 구역을 그리지 못했습니다" in caplog.text


def test_render_failure_without_breakdown_still_raises(monkeypatch):
    """분해와 상관없는 실패는 감추지 않는다 — 대체할 것이 없다."""
    c = dataclasses.replace(_broken_comparison(), breakdown=None)
    svc = CommentService(_NoLLM())
    monkeypatch.setattr(
        svc._env, "get_template", lambda _n: type("T", (), {"render": _boom})()
    )
    with pytest.raises(RuntimeError):
        svc.build_prompt(c)


# ── DB 오류: 대시보드는 격리, 코멘트·메일은 예전처럼 실패 ───────────────────


def _db_timeout(*_args, **_kwargs):
    raise OperationalError("SELECT ...", {}, Exception("statement timeout"))


def test_db_error_in_breakdown_fails_compare_so_reviewed_comment_is_not_swapped(
    session_factory, monkeypatch
):
    """일시적인 DB 오류로 분해가 빠진 프롬프트를 만들면 코멘트 캐시가 빗나가 미리보기에서 검토한
    코멘트가 새 AI 코멘트로 바뀐 채 발송된다. 그래서 코멘트·메일이 쓰는 compare() 는 DB 오류를
    삼키지 않는다(발송 중단·재시도 — 기능 A 이전과 같은 동작)."""
    _seed(session_factory)
    db = session_factory()
    try:
        monkeypatch.setattr(AnalysisService, "usual_revenue_media", _db_timeout)
        with pytest.raises(OperationalError):
            AnalysisService(db, 1, breakdown_enabled=True).compare(2026, 10, 2026, 9)
    finally:
        db.close()


def test_db_error_in_change_starts_also_fails_compare(session_factory, monkeypatch):
    _seed(session_factory)
    db = session_factory()
    try:
        monkeypatch.setattr(analysis_service, "account_data_end", _db_timeout)
        with pytest.raises(OperationalError):
            AnalysisService(db, 1, breakdown_enabled=True).compare(2026, 10, 2026, 9)
    finally:
        db.close()


def test_db_error_in_breakdown_is_isolated_on_the_dashboard(
    client, session_factory, monkeypatch
):
    """대시보드는 DB 오류도 격리한다 — 분해만 빠지고 나머지는 나간다."""
    _seed(session_factory)
    monkeypatch.setattr(AnalysisService, "usual_revenue_media", _db_timeout)

    body = _summary(client)
    assert body["compare_mom"]["decomposition"] is None
    assert body["compare_mom"]["total"]["cost"] == 3_000_000
