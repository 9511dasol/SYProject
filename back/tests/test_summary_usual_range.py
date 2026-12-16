"""리포트 조회 API의 평소 범위·계절 보정 (기능 B · B5).

/api/marketing/summary 에
- usual_range: 계정 전체 광고비·클릭·매출의 이 달 판정 · 사건 · 일별 띠
- compare_mom.seasonal: 전월 대비 변화의 계절 보정
이 실리고, 기능 플래그(is_usual_range_enabled)가 꺼져 있으면 둘 다 빈 목록이다.
"""

import random
from datetime import date, timedelta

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

WEEKLY = [1.0, 1.05, 1.05, 1.0, 0.95, 0.6, 0.55]
STEP_DAY = date(2026, 11, 11)  # 광고비 증액일 (기획 (2) 3-4 실사례 모양)


@pytest.fixture
def session_factory():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    MarketingData.__table__.create(engine)
    MarketingPeriodMeta.__table__.create(engine)
    SystemSetting.__table__.create(engine)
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


def _row(
    day: date, cost: float, clicks: float, revenue: float, media: str = "네이버SA"
) -> MarketingData:
    return MarketingData(
        company_id=1,
        report_date=day,
        campaign_type=media,
        impressions=int(clicks * 50),
        clicks=int(clicks),
        cost=cost,
        conversions=0,
        conversion_revenue=revenue,
        signup=0.0,
        purchase=clicks / 50,
        apply=0.0,
    )


def _seed_daily(
    session_factory, start: date = date(2026, 6, 1), end: date = date(2026, 12, 1)
) -> None:
    """요일 패턴 + 잡음 ±5%. 광고비만 11-11부터 60% 늘린다 — 클릭·매출은 그대로."""
    rng = random.Random(1)
    db = session_factory()
    d = start
    while d < end:
        w = WEEKLY[d.weekday()]
        cost = 1_100_000 * w * rng.gauss(1, 0.05) * (1.6 if d >= STEP_DAY else 1)
        db.add(
            _row(
                d,
                cost,
                4_000 * w * rng.gauss(1, 0.05),
                8_000_000 * w * rng.gauss(1, 0.05),
            )
        )
        d += timedelta(days=1)
    db.commit()
    db.close()


def _seed_past_seasons(session_factory) -> None:
    """지난 2년의 10월·11월 월 합계 — 10월 → 11월 광고비가 해마다 +10%·+20%."""
    db = session_factory()
    for year, (oct_cost, nov_cost) in {2024: (30e6, 33e6), 2025: (30e6, 36e6)}.items():
        db.add(_row(date(year, 10, 1), oct_cost, 120_000, 240e6))
        db.add(_row(date(year, 11, 1), nov_cost, 120_000, 240e6))
    db.commit()
    db.close()


def _set_flag(session_factory, value: str) -> None:
    db = session_factory()
    db.add(
        SystemSetting(key="is_usual_range_enabled", value=value, description="기능 B")
    )
    db.commit()
    db.close()


def _summary(client, year=2026, month=11) -> dict:
    res = client.get("/api/marketing/summary", params={"year": year, "month": month})
    assert res.status_code == 200, res.text
    return res.json()


def _by_metric(body: dict) -> dict[str, dict]:
    return {r["metric"]: r for r in body["usual_range"]}


def test_cost_step_is_out_of_usual_range_from_the_day_it_rose(client, session_factory):
    _seed_daily(session_factory)
    ranges = _by_metric(_summary(client))

    assert set(ranges) == {"cost", "clicks", "revenue", "cvr", "roas"}
    cost = ranges["cost"]
    assert cost["status"] == "out"
    event = cost["events"][-1]
    assert event["direction"] == 1 and event["ongoing"] is True
    assert abs((date.fromisoformat(event["start"]) - STEP_DAY).days) <= 1
    assert cost["text"].endswith("부터 평소보다 높음")

    # 광고비만 늘렸다 — 클릭·매출은 평소 범위 안
    assert (
        ranges["clicks"]["status"] == "in"
        and ranges["clicks"]["text"] == "평소 범위 안"
    )
    assert ranges["revenue"]["status"] == "in"


def test_band_covers_every_day_and_marks_days_above_it(client, session_factory):
    _seed_daily(session_factory)
    band = _by_metric(_summary(client))["cost"]["band"]

    assert [b["day"] for b in band] == [
        str(date(2026, 11, 1) + timedelta(d)) for d in range(30)
    ]
    assert all(b["low"] is not None and b["low"] < b["high"] for b in band)
    # 증액 첫 주는 직전 56일 기준선 위로 튄다 — 점으로 찍힌다
    first_days = [
        b
        for b in band
        if STEP_DAY <= date.fromisoformat(b["day"]) < STEP_DAY + timedelta(5)
    ]
    assert all(b["outlier"] for b in first_days)
    assert not any(
        b["outlier"] for b in band if date.fromisoformat(b["day"]) < STEP_DAY
    )


def test_month_without_enough_history_says_so(client, session_factory):
    """일별 기록이 이 달뿐이면 판정하지 않고 "기록 부족"."""
    _seed_daily(session_factory, start=date(2026, 11, 1))
    cost = _by_metric(_summary(client))["cost"]

    assert cost["status"] == "insufficient"
    assert cost["text"].startswith("기록 부족")
    assert cost["events"] == []
    assert all(b["low"] is None and not b["outlier"] for b in cost["band"])


def test_mom_block_carries_seasonal_adjustment(client, session_factory):
    _seed_daily(session_factory)
    _seed_past_seasons(session_factory)
    mom = _summary(client)["compare_mom"]
    seasonal = {s["metric"]: s for s in mom["seasonal"]}

    cost = seasonal["cost"]
    assert cost["samples"] == 2 and cost["grade"] == "reference"
    assert cost["expected"] == pytest.approx(0.15)
    assert cost["adjusted"] == pytest.approx((1 + cost["actual"]) / 1.15 - 1)
    assert cost["in_usual_range"] is None
    assert cost["text"].startswith("광고비 전월 대비 ") and cost["text"].endswith(
        "(참고 · 표본 2개)"
    )
    # 전년 동월 비교에는 계절 보정을 붙이지 않는다
    assert (
        _summary(client)["compare_yoy"] is None
        or _summary(client)["compare_yoy"]["seasonal"] == []
    )


def test_flag_off_leaves_both_empty(client, session_factory):
    _set_flag(session_factory, "false")
    _seed_daily(session_factory)
    _seed_past_seasons(session_factory)
    body = _summary(client)

    assert body["usual_range"] == []
    assert body["compare_mom"]["seasonal"] == []
    assert body["compare_mom"]["total"]["cost"] > 0  # 비교 블록 자체는 그대로


def test_flag_on_explicitly(client, session_factory):
    _set_flag(session_factory, "true")
    _seed_daily(session_factory)
    assert len(_summary(client)["usual_range"]) == 5


def test_other_company_rows_do_not_leak_into_usual_range(client, session_factory):
    """다른 기업의 일별 합계가 섞이면 평소 범위가 달라진다 — 테넌트 경계."""
    _seed_daily(session_factory)
    db = session_factory()
    for d in range(30):
        row = _row(date(2026, 11, 1) + timedelta(d), 9e9, 1, 1)
        row.company_id = 2
        db.add(row)
    db.commit()
    db.close()

    cost = _by_metric(_summary(client))["cost"]
    assert all(b["high"] < 1e8 for b in cost["band"])


def test_text_for_an_event_that_already_ended_and_for_several_events():
    from app.services.insight.baseline import Event
    from app.services.insight.wording import usual_range_text

    past = Event(
        start=date(2026, 11, 3),
        detected=date(2026, 11, 6),
        end=date(2026, 11, 12),
        direction=-1,
        mean_z=-4.2,
    )
    later = Event(
        start=date(2026, 11, 20),
        detected=date(2026, 11, 23),
        end=date(2026, 11, 30),
        direction=1,
        mean_z=3.4,
    )

    assert (
        usual_range_text("out", [past], lambda e: False)
        == "11월 3일 ~ 11월 12일 평소보다 낮았음"
    )
    assert (
        usual_range_text("out", [past, later], lambda e: e is later)
        == "11월 20일부터 평소보다 높음 (이 달 2건)"
    )


# ── 매출 미수집 달 (B10) ─────────────────────────────────────────────────────


def _seed_uncollected_2024_nov(session_factory) -> None:
    """2024-11 에 두 번째 매출 매체(구글SA)가 매출 열 없이 들어왔다 — 전환만 있고 매출 0."""
    db = session_factory()
    for year, (oct_rev, nov_rev) in {2024: (60e6, 0), 2025: (60e6, 60e6)}.items():
        db.add(_row(date(year, 10, 1), 10e6, 40_000, oct_rev, media="구글SA"))
        db.add(_row(date(year, 11, 1), 10e6, 40_000, nov_rev, media="구글SA"))
    db.commit()
    db.close()


def test_revenue_samples_skip_months_where_revenue_was_not_collected(
    client, session_factory
):
    _seed_daily(session_factory)
    _seed_past_seasons(session_factory)
    _seed_uncollected_2024_nov(session_factory)
    seasonal = {s["metric"]: s for s in _summary(client)["compare_mom"]["seasonal"]}

    # 매출은 2024 표본이 빠져 2025 하나만 — 광고비는 그 달에도 온전해 두 해 그대로
    assert seasonal["revenue"]["samples"] == 1
    assert seasonal["revenue"]["text"].endswith("(참고 · 표본 1개)")
    assert seasonal["cost"]["samples"] == 2


def test_no_revenue_seasonal_when_this_comparison_month_was_not_collected(
    client, session_factory
):
    """이번 달 자체가 미수집이면 매출 변화율을 믿을 수 없다 — 매출 계절 보정을 내지 않는다."""
    _seed_daily(session_factory)
    _seed_past_seasons(session_factory)
    db = session_factory()
    db.add(_row(date(2026, 10, 1), 1e6, 4_000, 5e6, media="구글SA"))
    db.add(
        _row(date(2026, 11, 1), 1e6, 4_000, 0, media="구글SA")
    )  # 11월은 매출 열 없이
    db.commit()
    db.close()

    metrics = {s["metric"] for s in _summary(client)["compare_mom"]["seasonal"]}
    assert "revenue" not in metrics
    assert "cost" in metrics


# ── 비율 지표 — 전환율·ROAS (B9) ─────────────────────────────────────────────


def test_roas_drops_out_of_usual_range_when_spend_rises_but_revenue_does_not(
    client, session_factory
):
    """광고비만 11-11부터 60% 늘렸다 → ROAS 가 약 37% 낮아진다. 전환율(전환/클릭)은 그대로."""
    _seed_daily(session_factory)
    ranges = _by_metric(_summary(client))

    roas = ranges["roas"]
    assert roas["status"] == "out"
    event = roas["events"][-1]
    assert event["direction"] == -1 and event["ongoing"] is True
    assert abs((date.fromisoformat(event["start"]) - STEP_DAY).days) <= 1
    assert roas["text"].endswith("부터 평소보다 낮음")

    assert ranges["cvr"]["status"] == "in"
    # 하루 비율은 잡음이 커 차트 띠를 만들지 않는다
    assert roas["band"] == [] and ranges["cvr"]["band"] == []


def _seed_ratio_days(session_factory, clicks: float, cvr_after: float = 0.02) -> None:
    """광고비·클릭·매출은 그대로, 11-11부터 전환율만 cvr_after 로 — 클릭 수는 인자로."""
    rng = random.Random(2)
    db = session_factory()
    d = date(2026, 6, 1)
    while d < date(2026, 12, 1):
        w = WEEKLY[d.weekday()]
        clk = clicks * w * rng.gauss(1, 0.05)
        rate = cvr_after if d >= STEP_DAY else 0.02
        row = _row(d, 1_100_000 * w, clk, 8_000_000 * w)
        row.purchase = clk * rate * rng.gauss(1, 0.05)
        db.add(row)
        d += timedelta(days=1)
    db.commit()
    db.close()


def test_conversion_rate_drop_is_out_of_usual_range(client, session_factory):
    _seed_ratio_days(session_factory, clicks=4_000, cvr_after=0.013)  # 전환율 35% 하락
    cvr = _by_metric(_summary(client))["cvr"]

    assert cvr["status"] == "out"
    assert cvr["events"][-1]["direction"] == -1
    assert cvr["text"].endswith("부터 평소보다 낮음")


def test_ratio_is_not_judged_when_clicks_are_too_few(client, session_factory):
    """7일 클릭 210 미만이면 전환 몇 건에 비율이 널뛰어 판정하지 않는다 — 기록 부족."""
    _seed_ratio_days(session_factory, clicks=20, cvr_after=0.005)
    ranges = _by_metric(_summary(client))

    assert ranges["cvr"]["status"] == "insufficient"
    assert ranges["roas"]["status"] == "insufficient"
    assert (
        ranges["cost"]["status"] != "insufficient"
    )  # 합산 지표는 클릭 수와 상관없이 판정


def test_roas_ignores_months_where_revenue_was_not_collected(client, session_factory):
    """매출을 모으지 않은 달(B10)은 ROAS 0%가 아니라 '없던 날'로 본다 — 급락으로 잡지 않는다.

    11월에 두 번째 매출 매체(구글SA)가 매출 열 없이 들어왔다. 그 매체는 6~10월엔 매출이 있었다.
    """
    _seed_ratio_days(session_factory, clicks=4_000)
    db = session_factory()
    d = date(2026, 6, 1)
    while d < date(2026, 12, 1):
        revenue = 0 if d >= date(2026, 11, 1) else 30_000_000
        db.add(_row(d, 3_000_000, 4_000, revenue, media="구글SA"))
        d += timedelta(days=1)
    db.commit()
    db.close()

    roas = _by_metric(_summary(client))["roas"]
    assert roas["status"] == "insufficient"  # 11월 창은 판정하지 않는다
