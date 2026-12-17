"""총 전환수 규칙(resolve_total_conv)을 행마다 적용한 뒤 더하는지.

규칙은 "세부 전환(회원가입·구매·신청) 합이 0이 아니면 그 합, 0이면 conversions"다.
합계를 먼저 내고 규칙을 한 번 적용하면, 세부가 있는 행과 총합만 있는 행(엑셀에서 불러온
매체)이 섞인 달에 총합만 있는 행이 통째로 빠진다. 당월 리포트는 행마다 적용하므로
기간 비교 블록·엑셀 전월 행·기여도 분해·평소 범위가 모두 같은 값을 내야 한다.
"""

from datetime import date

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models.company_model  # noqa: F401 — marketing_data.company_id 외래 키 대상 테이블 등록
from app.models.marketing_model import MarketingData, resolve_total_conv
from app.repositories.marketing_repo import MarketingRepository
from app.services.analysis_service import _query_daily, _query_kpis
from app.services.usual_range_service import query_daily_totals

DAYS = [date(2026, 5, d) for d in range(1, 32)]


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    MarketingData.__table__.create(engine)
    session = sessionmaker(bind=engine)()
    for d in DAYS:
        # A: 엑셀에서 불러온 매체 — 총합(conversions)만 있다
        session.add(MarketingData(company_id=1, report_date=d, campaign_type="A", conversions=10))
        # B: 세부 전환이 있는 매체 — conversions 는 정수로 잘린 값
        session.add(MarketingData(company_id=1, report_date=d, campaign_type="B", conversions=4, purchase=5.0))
    # B 의 하루는 세부가 비어 총합만 있다 (같은 매체 안에서 섞인 날)
    session.add(MarketingData(company_id=1, report_date=date(2026, 6, 1), campaign_type="B", conversions=7))
    session.add(MarketingData(company_id=1, report_date=date(2026, 6, 2), campaign_type="B", conversions=0, purchase=3.0))
    session.commit()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _per_row(db, start: date, end: date) -> float:
    rows = db.query(MarketingData).filter(MarketingData.report_date >= start, MarketingData.report_date < end)
    return sum(resolve_total_conv(r.conversions, r.signup, r.purchase, r.apply) for r in rows)


def test_period_totals_match_the_per_row_rule(db):
    repo = MarketingRepository(db, 1)
    assert _per_row(db, date(2026, 5, 1), date(2026, 6, 1)) == 31 * 10 + 31 * 5  # 465
    assert repo.get_period_totals(2026, 5)["conversions"] == 465
    media = repo.get_media_totals(2026, 5)
    assert media["A"]["conversions"] == 310 and media["B"]["conversions"] == 155


def test_media_month_with_mixed_days_keeps_total_only_days(db):
    kpis = _query_kpis(db, 2026, 6, 1)
    assert kpis["B"].conversions == 7 + 3  # 예전 규칙은 3 (총합만 있는 날 7건이 빠짐)


def test_daily_queries_use_the_same_rule(db):
    daily = {t.day: t.total_conv for t in query_daily_totals(db, 1, date(2026, 6, 1))}
    assert daily[date(2026, 5, 1)] == 15
    assert sum(daily.values()) == 465
    by_media = _query_daily(db, 1, {"A", "B"}, date(2026, 5, 1), date(2026, 6, 1))
    assert sum(d.conv for d in by_media["B"]) == 155
