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

    ranges = _by_metric(_summary(client))
    assert ranges["roas"]["status"] == "insufficient"  # 11월 창은 판정하지 않는다
    # 매출 합계도 같다 — 구글SA 매출이 빠져 계정 매출이 줄었지만 "평소보다 낮음"이 아니다
    assert ranges["revenue"]["status"] == "insufficient"


def test_revenue_baseline_skips_an_earlier_uncollected_month(client, session_factory):
    """9월에만 구글SA 매출이 빠졌다. 그 달이 기준선에 섞이면 10~11월이 "평소보다 높음"으로
    잡힌다 — 9월 이후 기록만 쓰므로 11월 매출은 "밖"이 아니다(기준선이 모자라 기록 부족)."""
    _seed_ratio_days(session_factory, clicks=4_000)
    db = session_factory()
    d = date(2026, 6, 1)
    while d < date(2026, 12, 1):
        revenue = 0 if date(2026, 9, 1) <= d < date(2026, 10, 1) else 30_000_000
        db.add(_row(d, 3_000_000, 4_000, revenue, media="구글SA"))
        d += timedelta(days=1)
    db.commit()
    db.close()

    revenue = _by_metric(_summary(client))["revenue"]
    assert revenue["status"] != "out"


# ── 기록이 한 달을 다 덮지 못한 달 ────────────────────────────────────────────


def test_no_seasonal_for_a_month_still_in_progress(client, session_factory):
    """11월 16일치만 있다 — 한 달 전체인 10월과 비교하면 변화가 없어도 "-48%"가 된다."""
    _seed_daily(session_factory, end=date(2026, 11, 17))
    _seed_past_seasons(session_factory)
    assert _summary(client)["compare_mom"]["seasonal"] == []


def test_partial_first_month_is_not_a_seasonal_sample(client, session_factory):
    """2024-10 은 20일부터 기록이 있다 — 그 달 합계로 만든 2024년 10→11월 변화율은 표본이 아니다."""
    _seed_daily(session_factory)
    db = session_factory()
    db.add(_row(date(2024, 10, 20), 30e6, 120_000, 240e6))
    db.add(_row(date(2024, 11, 1), 33e6, 120_000, 240e6))
    db.add(_row(date(2025, 10, 1), 30e6, 120_000, 240e6))
    db.add(_row(date(2025, 11, 1), 36e6, 120_000, 240e6))
    db.commit()
    db.close()

    cost = {s["metric"]: s for s in _summary(client)["compare_mom"]["seasonal"]}["cost"]
    assert cost["samples"] == 1
    assert cost["expected"] == pytest.approx(0.20)  # 2025 표본만


# ── 한 매체만 늦게 올라온 경우 ───────────────────────────────────────────────


def test_late_media_upload_does_not_look_like_a_drop(client, session_factory):
    """구글SA 11월 25~30일 파일이 아직 안 올라왔다. 그 며칠의 계정 합계는 네이버SA 만의 합이라
    작게 잡힌다 — 자르지 않으면 광고비·클릭·매출이 "11월 25일부터 평소보다 낮음"이 된다."""
    _seed_ratio_days(session_factory, clicks=4_000)
    db = session_factory()
    d = date(2026, 6, 1)
    while d < date(2026, 11, 25):
        db.add(_row(d, 1_100_000, 4_000, 8_000_000, media="구글SA"))
        d += timedelta(days=1)
    db.commit()
    db.close()
    _seed_past_seasons(session_factory)  # 표본이 있어야 아래 계절 보정 확인이 의미가 있다

    ranges = _by_metric(_summary(client))
    for metric in ("cost", "clicks", "revenue"):
        assert ranges[metric]["status"] != "out", (metric, ranges[metric]["text"])
    # 11월은 24일까지만 믿을 수 있다 — 진행 중인 달처럼 계절 보정을 내지 않는다
    assert _summary(client)["compare_mom"]["seasonal"] == []


def _daily(first: date, last: date, step: int = 1) -> set[date]:
    return {first + timedelta(days=k) for k in range(0, (last - first).days + 1, step)}


def test_a_media_that_stopped_long_ago_does_not_hold_back_the_account():
    from app.services.usual_range_service import common_data_end

    days = {
        "네이버SA": _daily(date(2026, 11, 17), date(2026, 11, 30)),
        "구글SA": _daily(date(2026, 11, 17), date(2026, 11, 27)),
        "카카오": _daily(date(2026, 8, 20), date(2026, 9, 3)),  # 석 달 전에 그만뒀다
    }
    assert common_data_end(days) == date(2026, 11, 27)
    assert common_data_end({}) is None


def test_a_media_that_runs_once_a_week_does_not_hold_back_the_account():
    """월요일에만 집행하는 매체는 마지막 기록일이 늘 며칠 앞 — 늦게 올라온 것이 아니다."""
    from app.services.usual_range_service import common_data_end

    days = {
        "네이버SA": _daily(date(2026, 11, 17), date(2026, 11, 30)),
        "주간매체": _daily(date(2026, 11, 16), date(2026, 11, 23), step=7),  # 11-16·11-23 월요일
    }
    assert common_data_end(days) == date(2026, 11, 30)


def test_a_past_month_is_not_cut_once_later_data_arrives(client, session_factory):
    """구글SA 가 11-26 에 집행을 멈췄고 12월 데이터(네이버SA)가 이미 올라왔다 — 11월 리포트는
    11-30 까지 모두 쓴다. 리포트 달 안의 기록만 보고 자르면 11월이 영영 "진행 중인 달"이 된다."""
    from app.services.usual_range_service import account_data_end, query_daily_totals

    _seed_daily(session_factory, end=date(2026, 12, 16))
    db = session_factory()
    d = date(2026, 6, 1)
    while d <= date(2026, 11, 26):
        db.add(_row(d, 1_100_000, 4_000, 8_000_000, media="구글SA"))
        d += timedelta(days=1)
    db.commit()
    try:
        assert account_data_end(db, 1) == date(2026, 12, 15)
        nov = query_daily_totals(db, 1, date(2026, 12, 1))
        assert nov[-1].day == date(2026, 11, 30)
    finally:
        db.close()


def test_weekday_only_media_does_not_lag_on_weekends():
    """평일에만 집행하는 매체 — 가장 최근 기록이 일요일이어도 금요일에서 자르지 않는다."""
    from app.services.usual_range_service import common_data_end

    daily = _daily(date(2026, 10, 19), date(2026, 11, 1))  # 11-01 일요일
    weekdays = {d for d in daily if d.weekday() < 5}
    assert common_data_end({"네이버SA": daily, "B2B매체": weekdays}) == date(2026, 11, 1)
    # 같은 매체가 월요일(11-02) 기록을 빠뜨리면 그건 늦은 것이다
    daily2 = daily | {date(2026, 11, 2)}
    assert common_data_end({"네이버SA": daily2, "B2B매체": weekdays}) == date(2026, 10, 30)


def test_a_finished_month_without_rows_on_its_last_day_is_not_in_progress():
    """주말에 쉬는 계정의 11월(30일이 일요일)은 12월 데이터가 있으면 끝난 달이다."""
    from app.services.usual_range_service import DailyTotal, partial_months

    nov = [DailyTotal(d, 1, 1, 1, 0, 0) for d in sorted(_daily(date(2026, 11, 1), date(2026, 11, 27)))]
    assert partial_months(nov, data_end=date(2026, 12, 11)) == frozenset()
    assert partial_months(nov, data_end=date(2026, 11, 27)) == {(2026, 11)}
    assert partial_months(nov) == {(2026, 11)}  # data_end 를 모르면 마지막 행으로 본다


def test_a_weekday_account_month_ending_on_a_weekend_is_finished():
    """평일에만 집행하는 계정 — 10월 31일이 토요일이라 10-30(금)이 마지막 기록이어도 끝난 달이다.
    매일 집행하는 계정이 10-30 에서 끊겼으면 일주일 전 토요일 기록이 있으므로 진행 중이다."""
    from app.services.usual_range_service import DailyTotal, partial_months

    oct_days = _daily(date(2026, 10, 1), date(2026, 10, 30))
    weekday = [DailyTotal(d, 1, 1, 1, 0, 0) for d in sorted(oct_days) if d.weekday() < 5]
    every = [DailyTotal(d, 1, 1, 1, 0, 0) for d in sorted(oct_days)]
    assert partial_months(weekday, data_end=date(2026, 10, 30)) == frozenset()
    assert partial_months(every, data_end=date(2026, 10, 30)) == {(2026, 10)}


def _totals(days) -> list:
    from app.services.usual_range_service import DailyTotal

    return [DailyTotal(d, 1, 1, 1, 0, 0) for d in sorted(days)]


def test_partial_month_rule_reads_several_weeks_not_one_day():
    from app.services.usual_range_service import partial_months

    dec = _daily(date(2025, 11, 1), date(2025, 12, 30))
    # 매일 집행하는 계정에 휴일(12-24) 하루가 비었다 — 12-31 이 아직 없으니 진행 중인 달이다
    assert partial_months(_totals(dec - {date(2025, 12, 24)}), date(2025, 12, 30)) == {(2025, 12)}
    # 평일만 집행하는 계정에 토요일(11-22) 행이 하나 섞였다 — 11-29·30 주말은 원래 쉬는 날이다
    wk = {d for d in _daily(date(2025, 10, 1), date(2025, 11, 28)) if d.weekday() < 5}
    assert partial_months(_totals(wk | {date(2025, 11, 22)}), date(2025, 11, 28)) == frozenset()


def test_a_weekday_account_starting_after_a_weekend_has_a_full_first_month():
    """2025-02-01·02 은 주말 — 평일만 집행하는 계정이 2-03(월)부터 기록하면 2월은 다 덮은 달이다."""
    from app.services.usual_range_service import partial_months

    wk = {d for d in _daily(date(2025, 2, 3), date(2025, 5, 30)) if d.weekday() < 5}
    assert partial_months(_totals(wk), date(2025, 5, 30)) == frozenset()
    daily = _daily(date(2025, 2, 10), date(2025, 5, 31))
    assert partial_months(_totals(daily), date(2025, 5, 31)) == {(2025, 2)}


# ── 비교 기준 달이 평소 범위 밖 (A12) ────────────────────────────────────────


def _seed_bump(
    session_factory,
    bump_from: date | None = date(2026, 9, 1),
    bump_to: date | None = date(2026, 9, 10),
    *,
    start: date = date(2026, 4, 1),
    end: date = date(2026, 11, 1),
    factor: float = 1.8,
    revenue: bool = True,
) -> None:
    """일별 기록. [bump_from, bump_to] 동안만 매출(revenue=False 면 클릭 → 전환수)을 factor 배.

    기본값은 2026-10 카드의 9월 모양 — 9월 첫 열흘만 높았던 달.
    """
    rng = random.Random(2)
    db = session_factory()
    d = start
    while d < end:
        w = WEEKLY[d.weekday()]
        bump = factor if bump_from and bump_from <= d <= bump_to else 1
        db.add(
            _row(
                d,
                1_100_000 * w * rng.gauss(1, 0.05),
                4_000 * w * rng.gauss(1, 0.05) * (1 if revenue else bump),
                8_000_000 * w * rng.gauss(1, 0.05) * bump if revenue else 0,
            )
        )
        d += timedelta(days=1)
    db.commit()
    db.close()


def _enable_both(session_factory, usual_range: str = "true") -> None:
    db = session_factory()
    db.add(SystemSetting(key="is_usual_range_enabled", value=usual_range, description="기능 B"))
    db.add(SystemSetting(key="is_change_factor_enabled", value="true", description="기능 A"))
    db.commit()
    db.close()


def _decomp(client, key: str = "compare_mom", year: int = 2026, month: int = 10) -> dict:
    return _summary(client, year, month)[key]["decomposition"]


def test_card_says_when_the_base_month_was_above_its_usual_range(client, session_factory):
    _seed_bump(session_factory)
    _enable_both(session_factory)
    d = _decomp(client)

    assert d["change"] < 0  # 9월이 높았으니 10월은 "하락"으로 나온다
    note = d["base_note"]
    assert note.startswith("비교 기준 달(26년 9월)은 9월 1일 ~ 9월 ")
    assert "매출이 평소보다 높았습니다" in note
    assert note.endswith("이번 하락의 일부는 기준 달이 평소보다 높았던 탓일 수 있습니다.")


def test_no_base_note_when_the_base_month_was_usual(client, session_factory):
    _seed_bump(session_factory, None, None)
    _enable_both(session_factory)
    assert _decomp(client)["base_note"] is None


def test_no_base_note_when_usual_range_is_off(client, session_factory):
    _seed_bump(session_factory)
    _enable_both(session_factory, usual_range="false")
    d = _decomp(client)
    assert d is not None and d["base_note"] is None


def test_a_rise_that_ended_before_the_base_month_is_not_blamed_on_it(client, session_factory):
    """8월 말에 끝난 상승은 7일 평균 때문에 9월 첫 며칠까지 사건으로 이어진다 — 그 꼬리로
    "9월이 높았다"고 하지 않는다 (9월 배지는 그 꼬리를 그대로 보여 준다)."""
    _seed_bump(session_factory, date(2026, 8, 10), date(2026, 8, 31))
    _enable_both(session_factory)

    sep = _by_metric(_summary(client, 2026, 9))["revenue"]
    assert sep["status"] == "out"  # 사건은 9월과 겹친다
    assert date.fromisoformat(sep["events"][-1]["end"]) >= date(2026, 9, 1)
    assert _decomp(client)["base_note"] is None


def test_a_lower_tail_from_the_month_before_does_not_set_the_direction(client, session_factory):
    _seed_bump(session_factory, date(2026, 8, 10), date(2026, 8, 31), factor=0.4)
    _enable_both(session_factory)
    assert _decomp(client)["base_note"] is None


def test_no_causal_sentence_while_the_report_month_is_in_progress(client, session_factory):
    """10월이 15일치뿐이면 "하락"은 대부분 아직 안 지난 날 때문이다 — 기준 달 탓이라고 하지 않는다."""
    _seed_bump(session_factory, end=date(2026, 10, 16))
    _enable_both(session_factory)
    d = _decomp(client)

    assert d["change"] < 0
    assert d["base_note"].startswith("비교 기준 달(26년 9월)은 9월 1일")
    assert d["base_note"].endswith("기준 달이 평소와 달랐다는 점을 함께 보세요.")


def test_yoy_card_judges_the_same_month_last_year(client, session_factory):
    """전년 동월(25년 10월)만 높았던 경우 — 전년 동월 비교에만 안내, 전월 비교에는 없다."""
    _seed_bump(
        session_factory,
        date(2025, 10, 1),
        date(2025, 10, 12),
        start=date(2025, 6, 1),
    )
    _enable_both(session_factory)
    body = _summary(client, 2026, 10)

    assert body["compare_mom"]["decomposition"]["base_note"] is None
    note = body["compare_yoy"]["decomposition"]["base_note"]
    assert note.startswith("비교 기준 달(25년 10월)은 10월 1일 ~ 10월 ")
    assert "매출이 평소보다 높았습니다" in note


def test_conversion_based_card_judges_conversions(client, session_factory):
    """매출을 모으지 않는 계정은 전환수로 분해한다 — 기준 달도 전환수로 판정한다."""
    _seed_bump(session_factory, revenue=False)
    _enable_both(session_factory)
    d = _decomp(client)

    assert d["target"] == "conversions"
    assert "전환수가 평소보다 높았습니다" in d["base_note"]


def test_base_note_wording():
    from app.services.insight.wording import base_month_text
    from app.services.usual_range_service import BaseMonthSpan

    up = BaseMonthSpan(date(2026, 9, 1), date(2026, 9, 9), 1)
    down = BaseMonthSpan(date(2026, 9, 20), date(2026, 9, 25), -1)

    # 방향이 맞으면 "일부는 그 탓" — 높았던 달에서 하락, 낮았던 달에서 상승
    assert base_month_text("revenue", "26년 9월", [up], -1) == (
        "비교 기준 달(26년 9월)은 9월 1일 ~ 9월 9일 매출이 평소보다 높았습니다. "
        "이번 하락의 일부는 기준 달이 평소보다 높았던 탓일 수 있습니다."
    )
    assert base_month_text("total_conv", "26년 9월", [down], 1) == (
        "비교 기준 달(26년 9월)은 9월 20일 ~ 9월 25일 전환수가 평소보다 낮았습니다. "
        "이번 상승의 일부는 기준 달이 평소보다 낮았던 탓일 수 있습니다."
    )
    # 방향이 맞지 않거나 섞이거나 이번 달이 진행 중이면 설명하지 않고 사실만
    neutral = "기준 달이 평소와 달랐다는 점을 함께 보세요."
    assert base_month_text("revenue", "26년 9월", [up], 1).endswith(neutral)
    assert base_month_text("revenue", "26년 9월", [up], -1, in_progress=True).endswith(neutral)
    both = base_month_text("revenue", "26년 9월", [up, down], -1)
    assert "9월 1일 ~ 9월 9일 매출이 평소보다 높았고, 9월 20일 ~ 9월 25일 매출이 평소보다 낮았습니다" in both
    assert both.endswith(neutral)
    assert "(그 밖에 1건)" in base_month_text("revenue", "26년 9월", [up, down, up], -1)
