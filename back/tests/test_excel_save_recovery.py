"""엑셀 저장 — 기간을 지운 뒤 저장이 실패하면 지운 행을 되돌린다.

replace 저장은 기간 삭제를 먼저 커밋하고 새 데이터를 따로 저장한다(커넥션 분리로 데드락을
피하려는 구조). 그래서 저장이 실패하면 지운 기간이 통째로 비는데, 백그라운드 저장과 동기
저장 두 경로 모두 이 되돌리기를 해야 한다. 두 경로가 같은 단계(_save_or_restore)를 쓰므로
여기서 경로마다 한 번씩 고정한다.
"""

import pandas as pd
import pytest
from fastapi import HTTPException

from app.repositories import marketing_repo
from app.routers import marketing_router

SNAPSHOT = [{"report_date": "2026-05-01", "campaign_type": "네이버SA", "cost": 100.0}]


@pytest.fixture
def save_env(monkeypatch):
    """파싱·삭제·저장·복구·작업 상태를 모두 대역으로 바꾸고 호출 기록을 돌려준다."""
    calls = {"restored": [], "tasks": [], "save_error": None}

    monkeypatch.setattr(
        marketing_router, "_excel_to_df",
        lambda content, period, filename: (pd.DataFrame({"report_date": ["2026-05-01"]}), None, {}),
    )
    monkeypatch.setattr(marketing_router, "_periods_in_df", lambda df: [(2026, 5)])
    monkeypatch.setattr(marketing_repo, "check_duplicate_keys", lambda df: None)
    monkeypatch.setattr(
        marketing_router, "_delete_periods", lambda periods, company_id: (1, "undo-delete", SNAPSHOT)
    )

    class _Repo:
        def __init__(self, *_):
            pass

        def save_mapped_dataframe(self, df):
            if calls["save_error"] is not None:
                raise calls["save_error"]
            return 1, None, "undo-save"

    monkeypatch.setattr(marketing_router, "MarketingRepository", _Repo)
    monkeypatch.setattr(
        marketing_repo, "restore_rows",
        lambda rows, company_id: calls["restored"].append((rows, company_id)),
    )
    monkeypatch.setattr(
        marketing_router.task_store, "update_task",
        lambda task_id, **kw: calls["tasks"].append(kw),
    )
    return calls


def _run_task(replace: bool = True) -> None:
    df = pd.DataFrame({"report_date": ["2026-05-01"]})
    marketing_router._run_save_task("t1", df, [(2026, 5)], replace, 7)


def _run_sync(replace: bool = True) -> dict:
    return marketing_router._save_excel_sync(b"x", "m.xlsx", None, replace, False, 7)


# ── 저장 실패 → 지운 행 복구 ────────────────────────────────────────────────


def test_background_save_failure_restores_the_deleted_period(save_env):
    save_env["save_error"] = RuntimeError("db down")
    _run_task()

    assert save_env["restored"] == [(SNAPSHOT, 7)]
    assert save_env["tasks"][-1]["status"] == "error"


def test_sync_save_failure_restores_the_deleted_period(save_env):
    save_env["save_error"] = RuntimeError("db down")
    with pytest.raises(HTTPException) as err:
        _run_sync()

    assert save_env["restored"] == [(SNAPSHOT, 7)]
    assert err.value.status_code == 500
    assert err.value.detail == "저장하지 못했습니다. 잠시 후 다시 시도해 주세요."


def test_a_failed_restore_still_reports_the_original_error(save_env, monkeypatch):
    save_env["save_error"] = RuntimeError("db down")

    def broken_restore(rows, company_id):
        raise RuntimeError("restore down")

    monkeypatch.setattr(marketing_repo, "restore_rows", broken_restore)
    _run_task()

    assert save_env["tasks"][-1]["error"] == "db down"


# ── 겹침(일부 행만 남의 값) → 되돌리지 않고 교체 전 스냅샷을 알린다 ─────────────


def test_save_conflict_keeps_new_data_and_points_to_the_delete_snapshot(save_env):
    conflict = marketing_repo.SaveConflictError([("2026-05-01", "네이버SA")])
    save_env["save_error"] = conflict

    with pytest.raises(HTTPException) as err:
        _run_sync()

    assert save_env["restored"] == []
    assert conflict.undo_id == "undo-delete"
    assert err.value.status_code == 409


# ── 성공 → replace 면 삭제 스냅샷이 되돌리기 기준 ─────────────────────────────


def test_replace_save_returns_the_delete_snapshot_as_undo(save_env):
    _run_task(replace=True)

    done = save_env["tasks"][-1]
    assert done["status"] == "done"
    assert done["result_patch"]["undo_id"] == "undo-delete"
    assert done["message"] == "26년 5월: 기존 1개 행을 삭제하고 1개 행으로 교체했습니다."


def test_append_save_keeps_the_save_undo(save_env):
    _run_task(replace=False)

    done = save_env["tasks"][-1]
    assert done["result_patch"]["undo_id"] == "undo-save"
    assert done["result_patch"]["deleted_rows"] == 0
    assert done["message"] == "26년 5월: 1개 행을 저장했습니다."


def test_sync_save_reports_the_same_message(save_env):
    result = _run_sync(replace=True)

    assert result["message"] == "26년 5월: 기존 1개 행을 삭제하고 1개 행으로 교체했습니다."
    assert result["deleted_rows"] == 1
