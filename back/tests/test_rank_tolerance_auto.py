"""순위 알림 허용 오차 자동화 (기능 B · B7).

- 자동값 = 2 × 1.4826 × MAD(최근 30건 순위), 0.3 ~ 2.0 — 기획 4-4 가상 수치 그대로
- 순위 기록 14건 미만이면 자동을 골라도 0.5
- 직접 입력(기본)인 감시는 지금과 완전히 같게 동작 (기획 4-6 수용 기준)
- 판정·연속 이탈·API 응답이 같은 값을 쓴다
"""

from datetime import date, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.security import get_current_user, get_db
from app.models.keyword_watch_model import KeywordRankSnapshot, KeywordWatch
from app.models.rank_alert_log_model import RankAlertLog
from app.models.system_setting_model import SystemSetting
from app.models.user_model import User
from app.routers import rank_monitor_router
from app.services.insight.tolerance import AUTO_TOLERANCE_MAX, AUTO_TOLERANCE_MIN, auto_tolerance
from app.services.rank.base import RankObservation
from app.services.rank_monitor_service import (
    AUTO_FALLBACK_TOLERANCE,
    AUTO_TOLERANCE_MIN_RECORDS,
    AUTO_TOLERANCE_WINDOW,
    compute_streak,
    effective_tolerance,
    ingest_observations,
)

D0 = date(2026, 11, 1)
STABLE = [2.1, 2.0, 2.2, 2.1, 2.0, 2.1, 2.2, 2.0, 2.1, 2.1, 2.0, 2.2, 2.1, 2.0]
JUMPY = [2.1, 3.4, 2.6, 4.0, 2.2, 3.1, 3.8, 2.4, 2.9, 3.6, 2.0, 3.3, 2.7, 3.9]


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    User.__table__.create(engine)
    KeywordWatch.__table__.create(engine)
    KeywordRankSnapshot.__table__.create(engine)
    RankAlertLog.__table__.create(engine)
    SystemSetting.__table__.create(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _watch(db, mode="manual", **kwargs) -> KeywordWatch:
    defaults = dict(
        keyword="마케팅자동화", device="all", target_rank=2.0, tolerance=0.5,
        breaches_required=2, alert_on_no_impression=True, status="active",
        tolerance_mode=mode,
    )  # fmt: skip
    defaults.update(kwargs)
    watch = KeywordWatch(company_id=1, **defaults)
    db.add(watch)
    db.commit()
    return watch


def _history_desc(ranks: list[float | None]) -> list[KeywordRankSnapshot]:
    """오래된 순 순위 → 날짜 내림차순 스냅샷 (compute_streak 입력 모양)."""
    snaps = [
        KeywordRankSnapshot(
            stat_date=D0 + timedelta(days=i),
            avg_rank=r,
            impressions=0 if r is None else 100,
            clicks=0,
            source="upload",
        )
        for i, r in enumerate(ranks)
    ]
    return list(reversed(snaps))


# ── 자동값 ───────────────────────────────────────────────────────────────────


def test_auto_tolerance_matches_plan_numbers():
    """기획 4-4 가상 수치: 안정 키워드 0.30, 출렁이는 키워드 1.78 (지금은 둘 다 0.5)."""
    assert auto_tolerance(STABLE) == pytest.approx(0.30)
    assert auto_tolerance(JUMPY) == pytest.approx(1.78, abs=0.01)


def test_auto_tolerance_is_clamped():
    assert auto_tolerance([5.0] * 20) == pytest.approx(0.3)  # 변동 0 → 하한
    assert auto_tolerance([1, 9, 2, 8, 1, 9, 2, 8] * 3) == pytest.approx(
        2.0
    )  # 큰 변동 → 상한


# ── 모드별 실제 허용 오차 ─────────────────────────────────────────────────────


def test_manual_watch_ignores_history(db):
    watch = _watch(db, tolerance=0.8)
    assert effective_tolerance(watch, _history_desc(JUMPY * 2)) == 0.8


def test_auto_watch_falls_back_until_fourteen_ranked_records(db):
    """순위 기록이 14건 미만이면 0.5 — 노출 없던 날(순위 None)은 세지 않는다."""
    watch = _watch(db, mode="auto", tolerance=1.5)
    assert (
        effective_tolerance(watch, _history_desc(JUMPY[:13])) == AUTO_FALLBACK_TOLERANCE
    )
    assert (
        effective_tolerance(watch, _history_desc(JUMPY[:13] + [None] * 5))
        == AUTO_FALLBACK_TOLERANCE
    )
    assert effective_tolerance(watch, _history_desc(JUMPY)) == pytest.approx(
        1.78, abs=0.01
    )


def test_auto_uses_only_the_latest_thirty_records(db):
    """오래전 출렁임은 잊는다 — 최근 30건이 안정적이면 좁아진다."""
    watch = _watch(db, mode="auto")
    old_jumpy_then_stable = JUMPY * 3 + STABLE * 3  # 42 + 42
    assert effective_tolerance(
        watch, _history_desc(old_jumpy_then_stable)
    ) == pytest.approx(0.30)


# ── 판정 ─────────────────────────────────────────────────────────────────────


def test_stable_keyword_catches_a_small_slip_that_manual_missed(db):
    """늘 2.0~2.2위인 키워드가 2.45위로 이틀 — 고정 0.5면 못 잡고, 자동(0.3)은 잡는다."""
    ranks = STABLE + [2.45, 2.45]
    assert compute_streak(_watch(db, keyword="a"), _history_desc(ranks)) == 0
    assert (
        compute_streak(_watch(db, keyword="b", mode="auto"), _history_desc(ranks)) == 2
    )


def test_jumpy_keyword_stops_crying_wolf(db):
    """늘 2~4위를 오가는 키워드의 3.5위는 평소 흔들림 — 고정 0.5는 매번 이탈, 자동은 아님."""
    ranks = JUMPY + [3.5, 3.6]
    assert (
        compute_streak(_watch(db, keyword="a"), _history_desc(ranks)) >= 2
    )  # 알림 기준 도달
    assert (
        compute_streak(_watch(db, keyword="b", mode="auto"), _history_desc(ranks)) == 0
    )


def test_ingest_uses_auto_tolerance(db):
    """업로드 적재 경로도 같은 값으로 연속 이탈을 센다."""
    manual = _watch(db, keyword="수동키워드")
    auto = _watch(db, keyword="자동키워드", mode="auto")
    ranks = STABLE + [2.45, 2.45]
    for i, r in enumerate(ranks):
        day = D0 + timedelta(days=i)
        ingest_observations(
            db,
            [
                RankObservation(
                    keyword=k,
                    device="all",
                    stat_date=day,
                    avg_rank=r,
                    impressions=100,
                    clicks=5,
                )
                for k in ("수동키워드", "자동키워드")
            ],
            stat_date=day,
            company_id=1,
        )
        db.commit()
    assert (manual.breach_streak, auto.breach_streak) == (0, 2)


# ── API ──────────────────────────────────────────────────────────────────────


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(rank_monitor_router.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: User(
        id=1, email="user@example.com", role="member", company_id=1
    )
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def _seed_snapshots(db, watch_id: int, ranks: list[float]) -> None:
    for i, r in enumerate(ranks):
        db.add(
            KeywordRankSnapshot(
                company_id=1,
                watch_id=watch_id,
                stat_date=D0 + timedelta(days=i),
                avg_rank=r,
                impressions=100,
                clicks=5,
                source="upload",
            )  # fmt: skip
        )
    db.commit()


def test_api_defaults_to_manual_and_reports_effective_tolerance(client):
    res = client.post(
        "/api/rank-monitor/watches", json={"items": [{"keyword": "마케팅자동화"}]}
    )
    assert res.status_code == 200, res.text
    body = client.get("/api/rank-monitor/watches").json()
    watch = body["items"][0]
    assert watch["tolerance_mode"] == "manual"
    assert watch["effective_tolerance"] == 0.5
    assert watch["tolerance_records"] == 0
    assert watch["tolerance_auto_ready"] is False
    # 화면 안내 문구가 쓰는 규칙 — 서버 상수 그대로 (화면에 숫자를 따로 박지 않는다)
    assert body["auto_tolerance"] == {
        "window": AUTO_TOLERANCE_WINDOW,
        "min_records": AUTO_TOLERANCE_MIN_RECORDS,
        "fallback": AUTO_FALLBACK_TOLERANCE,
        "min": AUTO_TOLERANCE_MIN,
        "max": AUTO_TOLERANCE_MAX,
    }


def test_switching_to_auto_recomputes_the_streak(client, db):
    """모드를 바꾸면 연속 이탈을 다시 센다 — 그대로 두면 "자동으로 바꿨는데 하락 표시가 그대로"."""
    res = client.post(
        "/api/rank-monitor/watches",
        json={
            "items": [{"keyword": "마케팅자동화", "target_rank": 2.0, "tolerance": 0.5}]
        },
    )
    watch_id = res.json()["results"][0]["id"]
    _seed_snapshots(db, watch_id, JUMPY + [3.5, 3.6])
    db.get(KeywordWatch, watch_id).breach_streak = 2
    db.commit()

    body = client.patch(
        f"/api/rank-monitor/watches/{watch_id}", json={"tolerance_mode": "auto"}
    ).json()

    assert body["tolerance_mode"] == "auto"
    assert body["effective_tolerance"] == pytest.approx(
        auto_tolerance(JUMPY + [3.5, 3.6])
    )
    assert body["tolerance_records"] == 16
    assert body["tolerance_auto_ready"] is True
    assert body["breach_streak"] == 0 and body["is_breached"] is False


def test_api_rejects_unknown_mode(client):
    res = client.post(
        "/api/rank-monitor/watches",
        json={"items": [{"keyword": "마케팅자동화", "tolerance_mode": "smart"}]},
    )
    assert res.status_code == 422


def test_history_is_one_point_per_date(db):
    """같은 날 업로드와 자동 수집이 모두 있으면 행이 둘 — "90일" 보기는 행이 아니라 날짜로 센다."""
    from app.repositories.keyword_watch_repo import KeywordWatchRepository

    watch = _watch(db)
    _seed_snapshots(db, watch.id, [3.0] * 100)
    for i in range(100):
        db.add(
            KeywordRankSnapshot(
                company_id=1, watch_id=watch.id, stat_date=D0 + timedelta(days=i),
                avg_rank=2.0, impressions=100, clicks=5, source="api",
            )  # fmt: skip
        )
    db.commit()

    items = KeywordWatchRepository(db, 1).history(watch.id, limit=90)
    days = [s.stat_date for s in items]
    assert len(days) == 90 and len(set(days)) == 90
    assert days == sorted(days) and days[-1] == D0 + timedelta(days=99)
