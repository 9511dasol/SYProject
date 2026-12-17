"""같은 기업·날짜·매체 실적이 두 행으로 저장되지 않아야 한다.

저장(_upsert)은 "기존 행 읽기 → 스냅샷 → 삭제 → 삽입"을 여러 트랜잭션에 나눠 한다. 예전에는
엑셀 저장만 기업별 잠금을 잡아서, CSV 업로드·미리보기·행 수정이 겹치면 둘 다 "기존 행 없음"
을 읽고 둘 다 삽입해 같은 날짜·매체 행이 두 개가 됐다 — 모든 합계가 두 배로 잡힌다.

지금은
- 모든 쓰기 경로가 저장소의 기업별 잠금 하나를 같이 쓴다(기다림에는 끝이 있고 넘기면 409)
- DB 에 (company_id, report_date, campaign_type) 유일 제약이 있다(마이그레이션 0021)
- 삽입은 이미 있는 키를 건너뛰고, 건너뛴 값이 다르면 알린다 — 잠금 밖 쓰기와 겹쳐도 남의 행을
  지우지 않는다
- 한 입력 안의 같은 날짜·매체 행은 화면이 보여 주던 숫자 그대로 한 행으로 만든다(못 하면 거절)
"""

import importlib.util
import threading
import time
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.pool import StaticPool
from tenacity import wait_none

from app.models.company_model import Company
from app.models.marketing_model import MarketingData
from app.repositories import marketing_repo
from app.repositories.marketing_repo import (
    CompanyBusyError,
    DuplicateRowsError,
    MarketingRepository,
    SaveConflictError,
)
from app.routers import marketing_router

_MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "versions"
    / "20261217_0000_0021_marketing_unique_key.py"
)

_ROW = {
    "impressions": 100,
    "clicks": 10,
    "cost": 1_000.0,
    "conversions": 1,
    "conversion_revenue": 5_000.0,
    "signup": 0.0,
    "purchase": 1.0,
    "apply": 0.0,
}


@pytest.fixture
def engine(monkeypatch):
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Company.__table__.create(eng)
    MarketingData.__table__.create(eng)
    monkeypatch.setattr(marketing_repo, "engine", eng)
    saved: dict[str, list[dict]] = {}
    monkeypatch.setattr(
        marketing_repo,
        "_save_undo_snapshot",
        lambda undo_id, rows, company_id: saved.__setitem__(undo_id, rows),
    )
    eng.snapshots = saved
    try:
        yield eng
    finally:
        eng.dispose()


def _rows(eng) -> list[dict]:
    with eng.begin() as conn:
        result = conn.execute(
            text(
                "SELECT company_id, report_date, campaign_type, impressions, clicks, cost, "
                "conversion_revenue FROM marketing_data ORDER BY report_date, campaign_type"
            )
        ).fetchall()
    return [dict(r._mapping) for r in result]


def _frame(*rows: dict) -> pd.DataFrame:
    return pd.DataFrame([{**_ROW, **r} for r in rows])


# ── 잠금 ────────────────────────────────────────────────────────────────────


def test_every_write_path_shares_one_company_lock():
    """라우터의 엑셀 저장 잠금과 저장소 잠금이 같은 것 — 경로끼리도 서로 기다린다."""
    lock = marketing_repo.company_write_lock(7)
    assert marketing_router._company_save_lock(7) is lock
    assert marketing_repo.company_write_lock(8) is not lock
    # 라우터가 잠근 채 저장소를 부르므로 같은 스레드에서 다시 잡을 수 있어야 한다
    with lock, lock:
        pass


def test_overlapping_saves_run_one_at_a_time_and_leave_one_row(engine, monkeypatch):
    """같은 기업의 저장 둘이 동시에 와도 읽기~삽입 구간이 겹치지 않는다."""
    active = 0
    max_active = 0
    guard = threading.Lock()
    real_insert = marketing_repo._insert_in_chunks

    def slow_snapshot(undo_id, rows, company_id):
        nonlocal active, max_active
        with guard:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.05)  # 읽기와 삽입 사이를 벌려 겹침을 일부러 만든다

    def insert_and_leave(df):
        nonlocal active
        try:
            real_insert(df)
        finally:
            with guard:
                active -= 1

    monkeypatch.setattr(marketing_repo, "_save_undo_snapshot", slow_snapshot)
    monkeypatch.setattr(marketing_repo, "_insert_in_chunks", insert_and_leave)

    errors: list[BaseException] = []

    def save(cost: float) -> None:
        try:
            MarketingRepository(None, 1).save_mapped_dataframe(
                _frame(
                    {
                        "report_date": "2026-10-01",
                        "campaign_type": "네이버SA",
                        "cost": cost,
                    }
                )
            )
        except BaseException as exc:  # noqa: BLE001 — 스레드 예외를 본 스레드로 넘긴다
            errors.append(exc)

    threads = [
        threading.Thread(target=save, args=(c,)) for c in (1_000.0, 2_000.0, 3_000.0)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert max_active == 1
    rows = _rows(engine)
    assert len(rows) == 1 and rows[0]["cost"] in (1_000.0, 2_000.0, 3_000.0)


def test_other_companies_do_not_wait_for_each_other():
    """잠금은 기업별 — 다른 기업의 저장은 막지 않는다."""
    held = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with marketing_repo.company_write_lock(101):
            held.set()
            release.wait(2)

    t = threading.Thread(target=hold)
    t.start()
    held.wait(2)
    try:
        marketing_repo.company_write_lock(102).acquire(
            timeout=0.2
        )  # 기다리지 않고 잡힌다
        marketing_repo.company_write_lock(102).release()
        # 같은 기업은 기다리다 시간이 지나면 "다른 저장 진행 중" 으로 포기한다
        with pytest.raises(CompanyBusyError) as busy:
            marketing_repo.company_write_lock(101).acquire(timeout=0.05)
        assert "다른 저장이 진행 중" in str(busy.value)
    finally:
        release.set()
        t.join()


# ── 같은 키 행 합치기 ──────────────────────────────────────────────────────


def test_same_date_and_media_in_one_file_is_saved_as_one_summed_row(engine):
    """값이 다른 두 행은 더한다 — 예전에 두 행으로 넣고 화면이 더해 보여 주던 숫자 그대로."""
    MarketingRepository(None, 1).save_mapped_dataframe(
        _frame(
            {"report_date": "2026-10-01", "campaign_type": "네이버SA", "cost": 1_000.0},
            {
                "report_date": "2026-10-01",
                "campaign_type": "네이버SA",
                "cost": 500.0,
                "clicks": 5,
            },
            {"report_date": "2026-10-01", "campaign_type": "카카오SA"},
        )
    )
    rows = _rows(engine)
    assert [(r["campaign_type"], r["cost"], r["clicks"]) for r in rows] == [
        ("네이버SA", 1_500.0, 15),
        ("카카오SA", 1_000.0, 10),
    ]


def test_identical_copies_in_one_input_count_once(engine):
    """같은 줄이 두 번 들어간 사본은 한 번만 — 더하면 두 배가 된다."""
    row = {"report_date": "2026-10-01", "campaign_type": "네이버SA"}
    MarketingRepository(None, 1).save_mapped_dataframe(_frame(row, row))
    rows = _rows(engine)
    assert len(rows) == 1 and rows[0]["cost"] == 1_000.0


def test_mixed_conversion_rows_are_rejected_without_touching_the_db(engine):
    """세부 전환이 있는 행과 전환수만 있는 행은 더하면 총 전환수가 달라진다(규칙이 행마다
    적용되던 것) — 추측하지 않고 거절하며, 기존 데이터는 그대로 둔다."""
    repo = MarketingRepository(None, 1)
    repo.save_mapped_dataframe(
        _frame({"report_date": "2026-10-01", "campaign_type": "네이버SA"})
    )
    with pytest.raises(DuplicateRowsError) as err:
        repo.save_mapped_dataframe(
            _frame(
                {"report_date": "2026-10-01", "campaign_type": "네이버SA", "conversions": 10,
                 "purchase": 0.0},
                {"report_date": "2026-10-01", "campaign_type": "네이버SA", "conversions": 3,
                 "signup": 3.0, "purchase": 0.0},
            )
        )  # fmt: skip
    assert err.value.status_code == 400 and "2026-10-01 네이버SA" in str(err.value)
    rows = _rows(engine)
    assert len(rows) == 1 and rows[0]["cost"] == 1_000.0


def test_restoring_an_old_snapshot_with_duplicate_rows_matches_what_was_shown(engine):
    """제약 이전에 뜬 되돌리기 스냅샷에는 같은 키 행이 둘일 수 있다 — 업로드와 같은 규칙."""
    copy = {"report_date": "2026-10-01", "campaign_type": "네이버SA", **_ROW}
    half = {
        "report_date": "2026-10-02",
        "campaign_type": "네이버SA",
        **_ROW,
        "cost": 200.0,
    }
    marketing_repo.restore_rows(
        [copy, copy, half, {**half, "cost": 300.0}], company_id=1
    )
    rows = _rows(engine)
    assert [(str(r["report_date"]), r["cost"]) for r in rows] == [
        ("2026-10-01", 1_000.0),  # 사본은 한 번
        ("2026-10-02", 500.0),  # 값이 다르면 더한다(화면이 보여 주던 합)
    ]


def test_kpi_upload_keeps_merging_with_existing_values(engine):
    """CSV 업로드(save_from_kpis) 경로 — 잠금·합치기를 거쳐도 매체/전환 따로 올리기는 그대로."""
    repo = MarketingRepository(None, 1)
    media = pd.DataFrame(
        [{"date": "2026-10-01", "impressions": 100, "clicks": 10, "cost": 1_000.0}]
    )
    repo.save_from_kpis(
        {"네이버SA": media},
        media_authority={"네이버SA": True},
        conv_authority={"네이버SA": False},
    )
    conv = pd.DataFrame([{"date": "2026-10-01", "total_conv": 3, "revenue": 9_000.0}])
    repo.save_from_kpis(
        {"네이버SA": conv},
        media_authority={"네이버SA": False},
        conv_authority={"네이버SA": True},
    )

    rows = _rows(engine)
    assert len(rows) == 1
    assert (rows[0]["cost"], rows[0]["conversion_revenue"]) == (1_000.0, 9_000.0)


def test_database_rejects_a_second_row_for_the_same_key(engine):
    """잠금을 비껴간 쓰기(다른 프로세스 등)도 DB 가 막는다."""
    row = {
        "company_id": 1,
        "report_date": date(2026, 10, 1),
        "campaign_type": "네이버SA",
        **_ROW,
    }
    with engine.begin() as conn:
        conn.execute(MarketingData.__table__.insert(), row)
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(MarketingData.__table__.insert(), row)
    # 다른 기업이면 같은 날짜·매체여도 된다
    with engine.begin() as conn:
        conn.execute(MarketingData.__table__.insert(), {**row, "company_id": 2})


# ── 마이그레이션 0021 ──────────────────────────────────────────────────────


def _load_migration():
    spec = importlib.util.spec_from_file_location(_MIGRATION.stem, _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _legacy_engine(rows: list[tuple]):
    """제약이 없던 예전 marketing_data — rows: (id, company, date, media, cost, clicks)."""
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    meta = sa.MetaData()
    Company.__table__.to_metadata(meta)
    legacy = MarketingData.__table__.to_metadata(meta)
    for c in [
        c for c in legacy.constraints if c.name == "uq_marketing_company_date_media"
    ]:
        legacy.constraints.discard(c)
    for col in (
        "signup",
        "purchase",
        "apply",
    ):  # 0001_baseline 이 ADD COLUMN 으로 더해 nullable
        legacy.c[col].nullable = True
    meta.create_all(eng)
    with eng.begin() as conn:
        for rid, cid, d, media, cost, clicks in rows:
            conn.execute(
                legacy.insert(),
                {
                    **_ROW,
                    "id": rid,
                    "company_id": cid,
                    "report_date": date.fromisoformat(d),
                    "campaign_type": media,
                    "cost": cost,
                    "clicks": clicks,
                },
            )
    return eng


_COPIES = [
    (1, 1, "2026-10-01", "네이버SA", 1_000.0, 10),
    (2, 1, "2026-10-01", "네이버SA", 1_000.0, 10),  # 겹친 저장이 남긴 사본
    (3, 1, "2026-10-01", "네이버SA", 1_000.0, 10),
    (4, 1, "2026-10-01", "카카오SA", 700.0, 7),
    (5, 2, "2026-10-01", "네이버SA", 1_000.0, 10),  # 다른 기업 — 중복 아님
]


@pytest.fixture
def legacy_engine():
    eng = _legacy_engine(_COPIES)
    try:
        yield eng
    finally:
        eng.dispose()


def _upgrade(eng) -> None:
    with eng.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            _load_migration().upgrade()


def test_migration_drops_identical_copies_keeping_the_latest(legacy_engine, capsys):
    """사본은 화면에서 두세 배로 더해지고 있었다 — 한 행만 남겨 바로잡는다."""
    _upgrade(legacy_engine)

    assert sorted(
        (r["company_id"], r["campaign_type"], r["cost"]) for r in _rows(legacy_engine)
    ) == [(1, "네이버SA", 1_000.0), (1, "카카오SA", 700.0), (2, "네이버SA", 1_000.0)]
    with legacy_engine.begin() as conn:
        kept = conn.execute(
            text(
                "SELECT id FROM marketing_data WHERE company_id = 1 AND campaign_type = '네이버SA'"
            )
        ).scalar()
        backup = (
            conn.execute(
                text("SELECT id FROM marketing_data_dedupe_backup ORDER BY id")
            )
            .scalars()
            .all()
        )
    assert kept == 3
    assert backup == [1, 2]  # 지운 사본은 검토용으로 남는다
    assert "키 1개를 한 행으로 정리" in capsys.readouterr().out


@pytest.mark.parametrize(
    "second",
    [
        (
            2,
            1,
            "2026-10-01",
            "네이버SA",
            0.0,
            0,
        ),  # 매체 CSV·전환 CSV 가 겹쳐 반쪽씩 들어간 행
        (2, 1, "2026-10-01", "네이버SA", 1_000.0, 11),
    ],
)
def test_migration_refuses_to_guess_for_differing_duplicates(second):
    """값이 다른 중복은 더할지 하나만 둘지 알 수 없다 — 아무것도 바꾸지 않고 실패(배포 중단)."""
    eng = _legacy_engine([(1, 1, "2026-10-01", "네이버SA", 1_000.0, 10), second])
    try:
        with pytest.raises(
            Exception, match="값이 서로 다른 같은 날짜·매체 행이 1개 키"
        ):
            _upgrade(eng)
        assert len(_rows(eng)) == 2  # 트랜잭션이 되돌려져 그대로
        assert "marketing_data_dedupe_backup" not in sa.inspect(eng).get_table_names()
        uniques = {
            c["name"] for c in sa.inspect(eng).get_unique_constraints("marketing_data")
        }
        assert "uq_marketing_company_date_media" not in uniques
    finally:
        eng.dispose()


def test_migration_treats_null_vs_value_as_differing():
    """COUNT(DISTINCT) 는 NULL 을 빼서 "같다"로 셀 수 있다 — NULL 과 값이 섞이면 다르다."""
    eng = _legacy_engine(
        [
            (1, 1, "2026-10-01", "네이버SA", 1_000.0, 10),
            (2, 1, "2026-10-01", "네이버SA", 1_000.0, 10),
        ]
    )
    try:
        with eng.begin() as conn:
            conn.execute(text("UPDATE marketing_data SET signup = NULL WHERE id = 1"))
        with pytest.raises(Exception, match="값이 서로 다른"):
            _upgrade(eng)
    finally:
        eng.dispose()


def test_migration_adds_constraint_and_is_idempotent(legacy_engine):
    _upgrade(legacy_engine)
    _upgrade(legacy_engine)  # 두 번 돌려도 그대로

    uniques = {
        c["name"]
        for c in sa.inspect(legacy_engine).get_unique_constraints("marketing_data")
    }
    assert "uq_marketing_company_date_media" in uniques
    assert len(_rows(legacy_engine)) == 3
    with pytest.raises(IntegrityError), legacy_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO marketing_data (company_id, report_date, campaign_type, impressions, "
                "clicks, cost, conversions, conversion_revenue, signup, purchase, apply) "
                "VALUES (1, '2026-10-01', '카카오SA', 0, 0, 0, 0, 0, 0, 0, 0)"
            )
        )


def test_migration_without_duplicates_makes_no_backup(engine):
    """중복이 없으면 백업 테이블을 만들지 않는다(신규 DB·이미 깨끗한 운영 DB)."""
    with engine.begin() as conn:
        conn.execute(
            MarketingData.__table__.insert(),
            {
                "company_id": 1,
                "report_date": date(2026, 10, 1),
                "campaign_type": "네이버SA",
                **_ROW,
            },
        )
    _upgrade(engine)
    assert "marketing_data_dedupe_backup" not in sa.inspect(engine).get_table_names()
    assert len(_rows(engine)) == 1


# ── 삽입은 이미 있는 키를 건너뛴다 ─────────────────────────────────────────


def test_retried_chunk_after_a_lost_commit_ack_does_not_fail_the_save(
    engine, monkeypatch
):
    """커밋은 됐는데 응답을 못 받아 청크를 다시 넣어도(@retry) 저장이 실패·되돌려지지 않는다.

    예전에는 같은 행이 두 번 들어갔고, 유일 제약만 있으면 재시도가 IntegrityError 로 저장 전체를
    되돌린다(이미 들어간 새 데이터까지 지우고 500).
    """
    attempts = {"n": 0}
    insert_once = marketing_repo._insert_chunk.__wrapped__  # 재시도 없는 실제 청크 삽입

    def chunk_with_lost_ack(df_chunk):
        attempts["n"] += 1
        inserted = insert_once(df_chunk)
        if attempts["n"] == 1:  # 첫 시도는 커밋까지 됐지만 응답 전에 연결이 끊긴 것처럼
            raise OperationalError("COMMIT", {}, Exception("connection reset"))
        return inserted

    # 실제 _insert_chunk 와 같은 재시도 정책(OperationalError 3회) — 대기만 없앤다
    policy = marketing_repo._insert_chunk.retry.copy(wait=wait_none())
    monkeypatch.setattr(
        marketing_repo, "_insert_chunk", policy.wraps(chunk_with_lost_ack)
    )

    saved, _, _ = MarketingRepository(None, 1).save_mapped_dataframe(
        _frame({"report_date": "2026-10-01", "campaign_type": "네이버SA"})
    )
    assert attempts["n"] == 2
    assert saved == 1
    assert len(_rows(engine)) == 1


def test_unlocked_writer_in_between_is_reported_not_deleted(engine, monkeypatch):
    """잠금 밖의 쓰기(운영 스크립트 등)가 읽기와 삽입 사이에 같은 키를 넣으면 — 예전처럼 그 행을
    지우고 되돌리지 않는다. 그쪽 행을 남기고(중복 없음) 409 로 "다시 저장"을 알린다."""

    def foreign_insert(undo_id, rows, company_id):
        with engine.begin() as conn:
            conn.execute(
                MarketingData.__table__.insert(),
                {"company_id": 1, "report_date": date(2026, 10, 1), "campaign_type": "네이버SA",
                 **_ROW, "cost": 777.0},
            )  # fmt: skip

    monkeypatch.setattr(marketing_repo, "_save_undo_snapshot", foreign_insert)
    with pytest.raises(SaveConflictError) as err:
        MarketingRepository(None, 1).save_mapped_dataframe(
            _frame(
                {"report_date": "2026-10-01", "campaign_type": "네이버SA"},
                {"report_date": "2026-10-01", "campaign_type": "카카오SA"},
            )
        )
    assert err.value.status_code == 409 and err.value.keys == [
        ("2026-10-01", "네이버SA")
    ]
    rows = _rows(engine)
    assert [(r["campaign_type"], r["cost"]) for r in rows] == [
        ("네이버SA", 777.0),
        ("카카오SA", 1_000.0),
    ]


def test_saves_still_work_on_a_db_without_the_constraint(monkeypatch):
    """0021 이 아직 안 된 DB — ON CONFLICT 는 맞는 제약이 없으면 문장 자체가 거부된다. 그때는
    예전처럼 그냥 넣어야 "기존 행 삭제 → 삽입 실패"로 데이터를 잃지 않는다."""
    eng = _legacy_engine([(1, 1, "2026-10-01", "네이버SA", 1_000.0, 10)])
    monkeypatch.setattr(marketing_repo, "engine", eng)
    monkeypatch.setattr(marketing_repo, "_save_undo_snapshot", lambda *_a: None)
    try:
        MarketingRepository(None, 1).save_mapped_dataframe(
            _frame(
                {
                    "report_date": "2026-10-01",
                    "campaign_type": "네이버SA",
                    "cost": 2_000.0,
                }
            )
        )
        assert [r["cost"] for r in _rows(eng)] == [2_000.0]
    finally:
        eng.dispose()


# ── 기다림의 끝 ────────────────────────────────────────────────────────────


def test_row_edit_waits_briefly_then_returns_409(engine, monkeypatch):
    """긴 저장이 잠금을 쥐고 있으면 행 수정은 잠깐만 기다리고 409 — 스레드·커넥션을 붙잡지 않는다."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.core.security import get_current_user
    from app.models.user_model import User

    monkeypatch.setattr(marketing_repo, "INTERACTIVE_WAIT_SECONDS", 0.05)
    app = FastAPI()
    app.include_router(marketing_router.router)
    app.dependency_overrides[get_current_user] = lambda: User(
        id=1, email="user@example.com", role="member", company_id=1
    )
    held, release = threading.Event(), threading.Event()

    def long_save() -> None:
        with marketing_repo.company_write_lock(1):
            held.set()
            release.wait(5)

    t = threading.Thread(target=long_save)
    t.start()
    held.wait(2)
    try:
        res = TestClient(app).post(
            "/api/marketing/rows",
            json={"report_date": "2026-10-01", "campaign_type": "네이버SA", **_ROW},
        )
    finally:
        release.set()
        t.join()
    assert res.status_code == 409
    assert "다른 저장이 진행 중" in res.json()["detail"]
    assert _rows(engine) == []


def test_user_facing_save_errors_keep_their_status_and_message():
    """server_error() 로 감싸도 겹침·중복 행 안내는 일반 500 이 아니라 그 상태·문구로 나간다."""
    from app.core.errors import server_error

    busy = server_error("저장하지 못했습니다.", CompanyBusyError(1))
    assert (busy.status_code, busy.detail) == (409, str(CompanyBusyError(1)))
    dup = server_error(
        "저장하지 못했습니다.", DuplicateRowsError("파일에서 한 행으로 정리해 주세요")
    )
    assert (dup.status_code, dup.detail) == (400, "파일에서 한 행으로 정리해 주세요")
    plain = server_error("저장하지 못했습니다.", RuntimeError("password=secret"))
    assert plain.status_code == 500 and "secret" not in plain.detail


# ── 3차 점검 ──────────────────────────────────────────────────────────────


def test_excel_replace_rejects_unmergeable_rows_before_deleting_the_month(
    engine, monkeypatch
):
    """교체 저장은 기간을 먼저 지운다 — 합칠 수 없는 행은 지우기 전에 거절해야 한 달이 비지 않는다."""
    repo = MarketingRepository(None, 1)
    repo.save_mapped_dataframe(
        _frame({"report_date": "2026-05-01", "campaign_type": "네이버SA"})
    )
    deleted = []
    monkeypatch.setattr(
        marketing_router,
        "_delete_periods",
        lambda periods, cid: deleted.append(periods) or (0, "", []),
    )
    mixed = _frame(
        {
            "report_date": "2026-05-02",
            "campaign_type": "네이버SA",
            "conversions": 10,
            "purchase": 0.0,
        },
        {"report_date": "2026-05-02", "campaign_type": "네이버SA", "signup": 2.0},
    )
    monkeypatch.setattr(marketing_router, "_excel_to_df", lambda *_a: (mixed, None, {}))
    monkeypatch.setattr(marketing_router, "_periods_in_df", lambda df: [(2026, 5)])

    with pytest.raises(marketing_router.HTTPException) as err:
        marketing_router._save_excel_sync(b"", "f.xlsx", None, True, False, 1)
    assert err.value.status_code == 400
    assert deleted == []
    assert len(_rows(engine)) == 1


def test_failed_undo_keeps_its_snapshot_for_a_retry(engine, monkeypatch):
    """되돌리기 스냅샷은 꺼내면서 지운다 — 되돌리기가 실패하면 다시 넣어 둬야 재시도가 된다."""
    store: dict[str, list[dict]] = {
        "u1": [{"report_date": "2026-10-01", "campaign_type": "네이버SA", **_ROW}]
    }
    monkeypatch.setattr(
        marketing_repo, "_pop_undo_snapshot", lambda uid, cid: store.pop(uid, None)
    )
    monkeypatch.setattr(
        marketing_repo,
        "_save_undo_snapshot",
        lambda uid, rows, cid: store.__setitem__(uid, rows),
    )
    real_rewrite = marketing_repo._rewrite_rows
    monkeypatch.setattr(
        marketing_repo,
        "_rewrite_rows",
        lambda *_a, **_k: (_ for _ in ()).throw(SaveConflictError([("k",)])),
    )
    repo = MarketingRepository(None, 1)
    with pytest.raises(SaveConflictError):
        repo.restore_undo("u1")
    assert "u1" in store  # 다시 보관됨

    monkeypatch.setattr(marketing_repo, "_rewrite_rows", real_rewrite)
    ok, _ = repo.restore_undo("u1")
    assert ok and len(_rows(engine)) == 1


def test_conflict_error_carries_the_undo_id_of_overwritten_rows(engine, monkeypatch):
    repo = MarketingRepository(None, 1)
    repo.save_mapped_dataframe(
        _frame({"report_date": "2026-10-01", "campaign_type": "카카오SA"})
    )
    monkeypatch.setattr(
        marketing_repo,
        "_check_skipped_rows",
        lambda df: (_ for _ in ()).throw(SaveConflictError([("k",)])),
    )
    monkeypatch.setattr(
        marketing_repo, "_insert_chunk", lambda df: 0
    )  # 모두 건너뛴 것처럼
    with pytest.raises(SaveConflictError) as err:
        repo.save_mapped_dataframe(
            _frame({"report_date": "2026-10-01", "campaign_type": "카카오SA"})
        )
    assert err.value.undo_id and err.value.undo_id in engine.snapshots


def test_duplicate_check_works_without_detail_columns():
    """세부 전환 열이 없는 입력에서도 합치기 규칙이 돈다(예전엔 TypeError)."""
    df = pd.DataFrame(
        [
            {
                "report_date": "2026-01-01",
                "campaign_type": "A",
                "cost": 1.0,
                "conversions": 1,
            },
            {
                "report_date": "2026-01-01",
                "campaign_type": "A",
                "cost": 2.0,
                "conversions": 1,
            },
        ]
    )
    out = marketing_repo._collapse_duplicate_keys(df)
    assert out["cost"].tolist() == [3.0]
