"""리포트 조회 API·PeriodComparison 의 기여도 분해(A3) — 계산 함수 한 곳의 결과가 그대로 실린다.

- /api/marketing/summary 의 compare_mom·compare_yoy 블록에 분해 결과가 붙는다.
- "평소 매출 매체" 목록을 DB 전 기간에서 읽어 넘기므로, 매출 열이 빠진 달(A9)은
  전환수 기준 분해로 바뀌고, 원래 매출이 없는 매체는 미수집으로 오판하지 않는다.
- 리포트 메일·코멘트가 쓰는 PeriodComparison 에도 같은 분해가 실린다.
"""

from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.security import get_current_user
from app.models.marketing_model import MarketingData, MarketingPeriodMeta
from app.models.system_setting_model import SystemSetting
from app.models.user_model import User
from app.routers import marketing_router
from app.services.analysis_service import AnalysisService
from app.services.insight.decomposition import Target, TargetReason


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


def _add(
    session_factory,
    year: int,
    month: int,
    media: str = "네이버SA",
    *,
    cost: float = 1_000_000,
    imp: int = 200_000,
    clk: int = 4_000,
    purchase: float = 80,
    revenue: float = 8_000_000,
    company_id: int = 1,
) -> None:
    db = session_factory()
    db.add(
        MarketingData(
            company_id=company_id,
            report_date=date(year, month, 1),
            campaign_type=media,
            impressions=imp,
            clicks=clk,
            cost=cost,
            conversions=0,
            conversion_revenue=revenue,
            signup=0.0,
            purchase=purchase,
            apply=0.0,
        )
    )
    db.commit()
    db.close()


def _summary(client, year=2026, month=10) -> dict:
    res = client.get("/api/marketing/summary", params={"year": year, "month": month})
    assert res.status_code == 200, res.text
    return res.json()


def test_summary_mom_block_carries_decomposition_that_sums_to_change(
    client, session_factory
):
    _add(session_factory, 2026, 9)
    _add(
        session_factory,
        2026,
        10,
        cost=1_200_000,
        clk=3_000,
        revenue=6_000_000,
        purchase=60,
    )
    _add(
        session_factory, 2026, 9, "구글DA", revenue=2_000_000, purchase=20
    )  # 10월 중단

    d = _summary(client)["compare_mom"]["decomposition"]

    assert d["target"] == "revenue"
    assert d["reason"] is None and d["notice"] is None
    assert (d["prev_total"], d["curr_total"]) == (10_000_000, 6_000_000)
    assert d["change"] == -4_000_000
    assert sum(c["amount"] for c in d["cells"]) == pytest.approx(d["change"], abs=1)
    assert d["inflow"] + d["click_value"] + d["other"] == pytest.approx(
        d["change"], abs=1
    )
    stopped = [c for c in d["cells"] if c["factor"] == "stopped_media"]
    assert stopped == [
        {
            "media": "구글DA",
            "factor": "stopped_media",
            "label": "중단 매체",
            "amount": -2_000_000,
            "small_sample": False,
            "change_start": None,  # 중단 매체는 일별 계단을 찾지 않는다
        }
    ]
    assert d["drags"] and all(c["amount"] < 0 for c in d["drags"])
    assert d["roas"]["prev_roas"] == pytest.approx(10.0 / 2.0)


def test_summary_without_comparison_month_has_no_block(client, session_factory):
    _add(session_factory, 2026, 10)

    body = _summary(client)

    assert body["compare_mom"] is None
    assert body["compare_yoy"] is None


def test_summary_yoy_block_is_decomposed_separately(client, session_factory):
    _add(session_factory, 2026, 10)
    _add(session_factory, 2025, 10, revenue=4_000_000, purchase=40)

    body = _summary(client)

    assert body["compare_mom"] is None
    assert body["compare_yoy"]["decomposition"]["change"] == 4_000_000


def test_month_without_revenue_column_switches_to_conversions(client, session_factory):
    """평소 매출이 잡히는 매체의 9월 매출이 0(전환은 있음) → 미수집, 전환수 기준 분해."""
    _add(session_factory, 2026, 7)
    _add(session_factory, 2026, 8)
    _add(session_factory, 2026, 9, revenue=0)
    _add(session_factory, 2026, 10, purchase=100)

    d = _summary(client)["compare_mom"]["decomposition"]

    assert d["target"] == "conversions"
    assert d["reason"] == "revenue_not_collected"
    assert d["not_collected_media"] == ["네이버SA"]
    assert d["notice"]
    assert (d["prev_total"], d["curr_total"]) == (80, 100)
    assert d["roas"] is None  # 미수집 0원을 'ROAS 급락'으로 보이지 않게
    assert {c["factor"] for c in d["cells"]} >= {"cvr"}


def test_media_that_never_records_revenue_is_not_called_uncollected(
    client, session_factory
):
    """카카오DA처럼 가입 전환만 잡히는 매체는 매출 0·전환 > 0이어도 미수집이 아니다."""
    for m in (9, 10):
        _add(session_factory, 2026, m, revenue=8_000_000 + m)
        _add(session_factory, 2026, m, "카카오DA", revenue=0, purchase=30 + m)

    d = _summary(client)["compare_mom"]["decomposition"]

    assert d["target"] == "revenue"
    assert d["not_collected_media"] == []
    assert all(c["media"] == "네이버SA" for c in d["cells"])


def test_other_company_history_does_not_change_usual_revenue_media(
    client, session_factory
):
    """평소 매출 매체 판정은 조회하는 기업의 이력만 본다."""
    _add(session_factory, 2026, 9, revenue=0)
    _add(session_factory, 2026, 10)
    for m in range(1, 9):  # 다른 기업에서는 같은 이름 매체가 매달 매출을 올렸다
        _add(session_factory, 2026, m, company_id=2)

    d = _summary(client)["compare_mom"]["decomposition"]

    # 1기업 기준 네이버SA는 2달 중 1달(50%)만 매출 → 평소 매출 매체 → 미수집 판정
    assert d["reason"] == "revenue_not_collected"
    db = session_factory()
    try:
        assert AnalysisService(db, 2).usual_revenue_media(2026, 12) == {"네이버SA"}
        assert AnalysisService(db, 3).usual_revenue_media(2026, 12) == frozenset()
    finally:
        db.close()


def test_period_comparison_carries_mom_and_yoy_breakdowns(session_factory):
    _add(session_factory, 2025, 10, revenue=5_000_000, purchase=50)
    _add(session_factory, 2026, 9)
    _add(session_factory, 2026, 10, revenue=6_000_000, purchase=60)
    db = session_factory()
    try:
        cmp = AnalysisService(db, 1).compare(
            2026, 10, 2026, 9, yoy_year=2025, yoy_month=10
        )
    finally:
        db.close()

    assert cmp.breakdown.decomposition.target is Target.REVENUE
    assert cmp.breakdown.decomposition.change == -2_000_000
    assert cmp.yoy_breakdown.decomposition.change == 1_000_000
    assert cmp.breakdown.decomposition.reason is not TargetReason.REVENUE_NOT_COLLECTED


def test_summary_top_factor_carries_change_start_and_question(client, session_factory):
    """구글DA 클릭률이 9월 28일 하루 사이 내려앉은 실사례 모양 — 날짜·질문·메뉴가 실린다(A13·A14)."""
    from datetime import timedelta

    day = date(2026, 9, 1)
    db = session_factory()
    while day < date(2026, 11, 1):
        ctr = 0.045 if day < date(2026, 9, 28) else 0.008
        clk = round(20_000 * ctr)
        db.add(
            MarketingData(
                company_id=1,
                report_date=day,
                campaign_type="구글DA",
                impressions=20_000,
                clicks=clk,
                cost=200_000,
                conversions=0,
                conversion_revenue=clk * 0.05 * 100_000,
                signup=0.0,
                purchase=clk * 0.05,
                apply=0.0,
            )
        )
        day += timedelta(days=1)
    _add(session_factory, 2025, 10, "구글DA")  # 전년 동월 — 이쪽에는 날짜가 없어야 한다
    db.commit()
    db.close()

    body = _summary(client)
    top = body["compare_mom"]["decomposition"]["drags"][0]

    assert (top["media"], top["factor"]) == ("구글DA", "ctr")
    st = top["change_start"]
    assert st["day"] == "2026-09-28"
    assert st["text"] == "9월 28일부터 약 4.5% → 0.80%"
    assert (
        st["question"]
        == "9월 28일 전후로 구글DA 캠페인의 소재·타겟·노출 위치를 바꾸셨나요?"
    )
    assert st["history_hint"] == "Google Ads › 캠페인 › 변경 내역"
    yoy = body["compare_yoy"]["decomposition"]
    assert all(c["change_start"] is None for c in yoy["drags"] + yoy["supports"])


# ── 기능 플래그 (A8) ─────────────────────────────────────────────────────────


def _set_flag(session_factory, value: str) -> None:
    db = session_factory()
    db.add(SystemSetting(key="is_change_factor_enabled", value=value, description="기능 A"))
    db.commit()
    db.close()


def test_flag_off_leaves_summary_without_decomposition(client, session_factory):
    """꺼 두면 비교 블록은 예전 그대로이고 분해만 빠진다 — 화면 카드가 그려지지 않는다."""
    _set_flag(session_factory, "false")
    _add(session_factory, 2026, 9)
    _add(session_factory, 2026, 10, revenue=6_000_000)

    mom = _summary(client)["compare_mom"]

    assert mom["total"]["revenue"] == 8_000_000
    assert mom["decomposition"] is None


def test_flag_on_keeps_decomposition(client, session_factory):
    _set_flag(session_factory, "true")
    _add(session_factory, 2026, 9)
    _add(session_factory, 2026, 10, revenue=6_000_000)

    assert _summary(client)["compare_mom"]["decomposition"]["change"] == -2_000_000


def test_flag_off_keeps_comparison_without_breakdown(session_factory):
    """꺼 두면 코멘트·메일이 쓰는 PeriodComparison 에 분해가 없다 → 프롬프트가 예전과 같다."""
    _add(session_factory, 2026, 9)
    _add(session_factory, 2026, 10, revenue=6_000_000)
    db = session_factory()
    try:
        svc = AnalysisService(db, 1, breakdown_enabled=False)
        cmp = svc.compare(2026, 10, 2026, 9)
        assert cmp.breakdown is None and cmp.yoy_breakdown is None
        assert svc.breakdown(2026, 10, 2026, 9) is None
    finally:
        db.close()


def test_usual_revenue_media_only_looks_up_to_the_report_month(session_factory):
    """나중 달을 올려도 지난 리포트의 '매출 미수집' 판정이 바뀌지 않는다 (기능 B 와 같은 범위).

    네이버SA: 1~3월 매출 0·전환 있음, 4~9월 매출 있음. 3월 리포트 기준으로는 평소 매출 매체가
    아니다(3달 중 0달). 전 기간으로 보면 9달 중 6달이라 평소 매출 매체가 돼 3월이 미수집으로 바뀐다.
    """
    for m in range(1, 10):
        _add(session_factory, 2026, m, revenue=0 if m <= 3 else 5_000_000)
    db = session_factory()
    try:
        svc = AnalysisService(db, 1)
        assert svc.usual_revenue_media(2026, 3) == frozenset()
        assert svc.usual_revenue_media(2026, 9) == {"네이버SA"}
    finally:
        db.close()



# ── 변화 시작일: 서비스가 일별 기록을 채우는 범위 (DB 경유) ─────────────────────


def _add_days(session_factory, media: str, first: date, last: date, cost) -> None:
    """first~last 매일 한 행. cost 는 날짜 → 광고비 함수(None 이면 행 없음)."""
    from datetime import timedelta

    db = session_factory()
    d = first
    while d <= last:
        c = cost(d)
        if c is not None:
            db.add(
                MarketingData(
                    company_id=1, report_date=d, campaign_type=media, impressions=int(c / 5),
                    clicks=int(c / 250), cost=c, conversions=0, conversion_revenue=c * 8,
                    signup=0.0, purchase=c / 12_500, apply=0.0,
                )  # fmt: skip
            )
        d += timedelta(days=1)
    db.commit()
    db.close()


def _budget_starts(session_factory, year=2026, month=11, base=(2026, 10)) -> dict:
    db = session_factory()
    try:
        b = AnalysisService(db, 1).breakdown(year, month, *base)
        return {media: s.day for (media, f), s in b.change_starts.items() if f.value == "budget"}
    finally:
        db.close()


def test_a_media_that_stopped_mid_month_gets_its_pause_date(session_factory):
    """구글DA 가 11-16 부터 광고를 멈춰 행이 아예 없다 — 빈 날을 0으로 채워야 그날이 잡힌다."""
    _add_days(session_factory, "네이버SA", date(2026, 10, 1), date(2026, 11, 30), lambda d: 1_000_000)
    _add_days(
        session_factory, "구글DA", date(2026, 10, 1), date(2026, 11, 30),
        lambda d: 2_000_000 if d < date(2026, 11, 16) else None,
    )  # fmt: skip
    assert _budget_starts(session_factory).get("구글DA") == date(2026, 11, 16)


def test_a_late_upload_is_not_a_pause(session_factory):
    """구글DA 11-26~30 파일이 아직 안 올라왔다 — "11월 26일부터 0원"이 아니다."""
    _add_days(session_factory, "네이버SA", date(2026, 10, 1), date(2026, 11, 30), lambda d: 1_000_000)
    _add_days(session_factory, "구글DA", date(2026, 10, 1), date(2026, 11, 25), lambda d: 2_000_000)
    assert "구글DA" not in _budget_starts(session_factory)


def test_onboarding_mid_base_month_is_not_a_budget_start(session_factory):
    """11-15 에 처음 올린 계정 — 그 전 날을 0으로 채우면 "11월 15일부터 0원 → X"가 된다."""
    _add_days(session_factory, "네이버SA", date(2026, 11, 15), date(2026, 12, 31), lambda d: 1_000_000)
    _add_days(session_factory, "구글DA", date(2026, 11, 15), date(2026, 12, 31), lambda d: 500_000)
    assert _budget_starts(session_factory, 2026, 12, (2026, 11)) == {}


def test_weekday_only_media_keeps_its_budget_start(session_factory):
    """평일에만 집행하는 매체가 11-16(월)부터 예산을 두 배로 — 주말을 0으로 채우면 매주 두 번의
    0이 계단을 덮어 날짜를 못 찾는다."""
    weekday = lambda c: (lambda d: (c(d) if d.weekday() < 5 else None))  # noqa: E731
    _add_days(
        session_factory, "네이버SA", date(2026, 10, 1), date(2026, 11, 30),
        weekday(lambda d: 1_000_000 if d < date(2026, 11, 16) else 2_000_000),
    )  # fmt: skip
    _add_days(session_factory, "구글DA", date(2026, 10, 1), date(2026, 11, 30), weekday(lambda d: 300_000))
    assert _budget_starts(session_factory).get("네이버SA") == date(2026, 11, 16)
