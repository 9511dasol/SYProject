"""순위 × 매출 연동 — 순위와 같은 날짜로 성과(광고비·전환수·전환매출액)를 쌓는다.

이 기능의 약속:
- 성과 컬럼은 선택이다. 없는 보고서도 순위는 그대로 적재되고, 성과는 0 이 아니라 None 이다.
- 없는 값으로 있는 값을 지우지 않는다(같은 날짜를 성과 없는 보고서로 다시 올려도 유지).
- 최근 성과는 오늘이 아니라 그 감시의 최신 기록 날짜 기준 7일이다.
- 하락 알림은 매출이 큰 키워드부터 싣는다.
"""

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.company_model import Company
from app.models.keyword_watch_model import KeywordRankSnapshot, KeywordWatch
from app.models.rank_alert_log_model import RankAlertLog
from app.models.user_model import User
from app.services.rank.alert_engine import collect_alerts
from app.services.rank.alert_mail import RankAlertMailBuilder
from app.services.rank.base import RankObservation
from app.services.rank.naver_provider import NaverRankProvider
from app.services.rank.report_parser import parse_rank_report
from app.services.rank_monitor_service import (
    PERF_WINDOW_DAYS,
    ingest_observations,
    summarize_performance,
)

D0 = date(2026, 11, 17)


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    # users.company_id → companies, keyword_watch.created_by → users 순서로 만든다.
    Company.__table__.create(engine)
    User.__table__.create(engine)
    KeywordWatch.__table__.create(engine)
    KeywordRankSnapshot.__table__.create(engine)
    RankAlertLog.__table__.create(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _watch(db, keyword="마케팅자동화", **kwargs) -> KeywordWatch:
    defaults = dict(
        keyword=keyword, device="all", target_rank=3.0, tolerance=0.5,
        breaches_required=1, cooldown_hours=24, alert_on_no_impression=True,
        status="active", breach_streak=0, alerted=False,
    )
    defaults.update(kwargs)
    watch = KeywordWatch(company_id=1, **defaults)
    db.add(watch)
    db.commit()
    return watch


def _snap(db, watch, stat_date, avg_rank=5.0, **perf):
    db.add(KeywordRankSnapshot(
        company_id=1, watch_id=watch.id, stat_date=stat_date, avg_rank=avg_rank,
        impressions=100, clicks=5, source="upload", **perf,
    ))
    db.commit()


def _csv(text: str) -> bytes:
    return text.encode("utf-8-sig")


# ── 보고서 파서 ───────────────────────────────────────────────────────────────


def test_parser_reads_performance_columns():
    content = _csv(
        "키워드,노출수,클릭수,평균노출순위,\"총비용(VAT포함,원)\",전환수,전환매출액\n"
        "마케팅자동화,1000,50,2.0,\"12,000\",3,\"150,000\"\n"
    )
    (obs,) = parse_rank_report(content, "report.csv", D0)
    assert (obs.cost, obs.conversions, obs.conv_amount) == (12000, 3.0, 150000)


def test_parser_sums_performance_across_split_rows():
    """캠페인·그룹별로 쪼개진 같은 키워드는 성과도 합친다."""
    content = _csv(
        "키워드,노출수,평균노출순위,총비용,전환수,전환매출액\n"
        "마케팅자동화,100,2.0,1000,1,50000\n"
        "마케팅 자동화,300,4.0,3000,2,70000\n"
    )
    (obs,) = parse_rank_report(content, "report.csv", D0)
    assert (obs.cost, obs.conversions, obs.conv_amount) == (4000, 3.0, 120000)


def test_parser_without_performance_columns_leaves_none():
    """컬럼이 없으면 0 이 아니라 None — "0원"과 "모름"은 다르다."""
    content = _csv("키워드,노출수,클릭수,평균노출순위\n마케팅자동화,1000,50,2.0\n")
    (obs,) = parse_rank_report(content, "report.csv", D0)
    assert obs.avg_rank == 2.0
    assert (obs.cost, obs.conversions, obs.conv_amount) == (None, None, None)


# ── 네이버 수집 ───────────────────────────────────────────────────────────────


class _StatsClient:
    is_configured = True

    def __init__(self, rows):
        self._rows = rows
        self.fields = None

    def stats(self, ids, fields, since, until, breakdown=None):
        self.fields = fields
        return [r for r in self._rows if r["id"] in ids]


def test_provider_requests_and_merges_performance_fields():
    client = _StatsClient([
        {"id": "a", "impCnt": 100, "clkCnt": 5, "avgRnk": 2.0,
         "salesAmt": 1000, "ccnt": 1, "convAmt": 50000},
        {"id": "b", "impCnt": 300, "clkCnt": 9, "avgRnk": 4.0,
         "salesAmt": 3000, "ccnt": 2, "convAmt": 70000},
    ])
    # 디바이스 분리 창 밖의 날짜 — 합산 행만 오는 단순한 경로로 고정한다.
    old = date.today() - timedelta(days=30)
    (obs,) = NaverRankProvider(client=client).observations_for({"마케팅자동화": ["a", "b"]}, old)

    assert {"salesAmt", "ccnt", "convAmt"} <= set(client.fields)
    assert (obs.cost, obs.conversions, obs.conv_amount) == (4000, 3.0, 120000)


def test_provider_records_zero_performance_when_no_stats_row():
    """콕 집어 물었는데 답이 없으면 그날 성과는 0 으로 확정이다(모름이 아니다)."""
    old = date.today() - timedelta(days=30)
    (obs,) = NaverRankProvider(client=_StatsClient([])).observations_for(
        {"마케팅자동화": ["a"]}, old
    )
    assert obs.avg_rank is None
    assert (obs.cost, obs.conversions, obs.conv_amount) == (0, 0.0, 0)


# ── 적재 ──────────────────────────────────────────────────────────────────────


def _obs(device="all", **kwargs):
    defaults = dict(
        keyword="마케팅자동화", device=device, stat_date=D0, avg_rank=2.0,
        impressions=100, clicks=5,
    )
    defaults.update(kwargs)
    return RankObservation(**defaults)


def test_ingest_stores_performance_summed_across_devices(db):
    watch = _watch(db)
    ingest_observations(
        db,
        [
            _obs("pc", cost=1000, conversions=1.0, conv_amount=50000),
            _obs("mobile", cost=3000, conversions=2.0, conv_amount=70000),
        ],
        stat_date=D0, company_id=1,
    )
    db.commit()
    snap = db.query(KeywordRankSnapshot).filter_by(watch_id=watch.id).one()
    assert (snap.cost, snap.conversions, snap.conv_amount) == (4000, 3.0, 120000)


def test_reupload_without_performance_keeps_existing_values(db):
    watch = _watch(db)
    ingest_observations(
        db, [_obs(cost=1000, conversions=1.0, conv_amount=50000)],
        stat_date=D0, company_id=1,
    )
    db.commit()
    # 같은 날짜를 비용·전환 컬럼이 없는 보고서로 다시 올린다.
    ingest_observations(db, [_obs(avg_rank=4.0)], stat_date=D0, company_id=1)
    db.commit()

    snap = db.query(KeywordRankSnapshot).filter_by(watch_id=watch.id).one()
    assert snap.avg_rank == 4.0  # 순위는 갱신
    assert (snap.cost, snap.conversions, snap.conv_amount) == (1000, 1.0, 50000)


# ── 최근 성과 요약 ────────────────────────────────────────────────────────────


def _desc(db, watch):
    return (
        db.query(KeywordRankSnapshot)
        .filter_by(watch_id=watch.id)
        .order_by(KeywordRankSnapshot.stat_date.desc())
        .all()
    )


def test_summary_sums_window_anchored_on_latest_record(db):
    watch = _watch(db)
    _snap(db, watch, D0, cost=1000, conversions=1.0, conv_amount=50000)
    _snap(db, watch, D0 - timedelta(days=3), cost=2000, conversions=2.0, conv_amount=30000)
    # 창 밖(정확히 7일 전)은 빠진다.
    _snap(db, watch, D0 - timedelta(days=PERF_WINDOW_DAYS), cost=9, conversions=9.0, conv_amount=9)

    perf = summarize_performance(_desc(db, watch))
    assert (perf.cost, perf.conversions, perf.conv_amount) == (3000, 3.0, 80000)
    assert perf.days == 2
    assert (perf.since, perf.until) == (D0 - timedelta(days=3), D0)
    assert perf.roas == pytest.approx(80000 / 3000 * 100)


def test_summary_is_none_without_any_performance_data(db):
    watch = _watch(db)
    _snap(db, watch, D0)
    assert summarize_performance(_desc(db, watch)) is None
    assert summarize_performance([]) is None


def test_roas_is_none_when_cost_is_zero(db):
    watch = _watch(db)
    _snap(db, watch, D0, cost=0, conversions=1.0, conv_amount=50000)
    assert summarize_performance(_desc(db, watch)).roas is None


# ── 알림: 매출 큰 순 ──────────────────────────────────────────────────────────


def test_drop_alerts_are_ordered_by_recent_revenue(db):
    small = _watch(db, "작은키워드", breach_streak=1)
    unknown = _watch(db, "성과모름", breach_streak=1)
    big = _watch(db, "큰키워드", breach_streak=1)
    _snap(db, small, D0, conv_amount=10000)
    _snap(db, unknown, D0)
    _snap(db, big, D0, conv_amount=900000)
    _snap(db, big, D0 - timedelta(days=1), conv_amount=100000)

    items = collect_alerts(db, datetime(2026, 11, 18, tzinfo=timezone.utc))

    assert [i.watch.keyword for i in items] == ["큰키워드", "작은키워드", "성과모름"]
    assert [i.recent_conv_amount for i in items] == [1000000, 10000, None]


def test_alert_mail_shows_revenue_only_when_available(db):
    watch = _watch(db, breach_streak=1)
    _snap(db, watch, D0, conv_amount=1234000)
    now = datetime(2026, 11, 18, tzinfo=timezone.utc)

    html = RankAlertMailBuilder().build(collect_alerts(db, now))
    assert "최근 7일 매출" in html and "1,234,000원" in html

    # 성과가 없는 계정의 메일에는 열 자체가 없다.
    db.query(KeywordRankSnapshot).update({KeywordRankSnapshot.conv_amount: None})
    db.commit()
    html = RankAlertMailBuilder().build(collect_alerts(db, now))
    assert "최근 7일 매출" not in html
