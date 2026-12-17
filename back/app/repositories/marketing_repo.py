import logging
import math
import threading
import uuid as _uuid
import weakref
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import func, extract, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential
import pandas as pd

from app.core.database import SessionLocal, engine
from app.core.errors import UserFacingError
from app.models.marketing_model import (
    MarketingData,
    MarketingPeriodMeta,
    in_month,
    total_conv_expr,
)
from app.repositories.undo_snapshot_repo import UndoSnapshotRepository
from app.services import storage_service

logger = logging.getLogger(__name__)

# Supabase 풀러의 트랜잭션/메시지 크기 제한에 걸리지 않도록 청크 단위로 INSERT
_INSERT_CHUNK_SIZE = 500


def _json_safe(value):
    """JSONB 컬럼에 넣을 수 있는 형태로 변환 (date/Decimal 등)."""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


# ── 기업별 쓰기 잠금 ─────────────────────────────────────────────────────────
# _upsert 는 "읽기 → 스냅샷 → 삭제 → 삽입"을 여러 트랜잭션에 나눠 한다(Supabase 풀러의 커넥션
# 리셋을 피하려고 삽입을 청크로 쪼갠다). 같은 기업의 쓰기 둘이 겹치면 둘 다 "기존 행 없음"을
# 읽고 둘 다 삽입해 같은 날짜·매체 행이 두 개가 된다 — 합계가 두 배로 잡힌다. 그래서 같은
# 기업의 마케팅 데이터 쓰기는 경로(CSV 업로드·미리보기·엑셀 저장·행 수정/삭제·되돌리기·기간
# 삭제)와 상관없이 이 잠금 하나로 한 번에 하나씩 한다. 라우터가 "삭제 → 저장"을 한 덩어리로
# 잡은 채 안에서 _upsert 를 다시 부르므로 같은 스레드는 재진입한다(RLock).
#
# 서버는 프로세스 1개라 이 잠금으로 충분하다. 잠금 밖의 쓰기(같은 코드를 쓰는 운영 스크립트)는
# DB 유일 제약(uq_marketing_company_date_media)이 막는다 — 삽입은 이미 있는 키를 건너뛰고
# (_insert_skip_existing), 건너뛴 행 값이 이번 저장과 다르면 SaveConflictError 로 알린다.
# 단, 배포 중 잠시 같이 떠 있는 **옛 서버 코드**는 이 장치가 없다 — 그쪽 저장이 제약에 걸리면
# 옛 복구 로직이 겹친 키를 지우고 자기 스냅샷을 되돌린다. 그 짧은 창은 막지 못한다(중복은 안 생긴다).
#
# 기다리는 시간에는 끝이 있다 — 긴 엑셀 교체 뒤에 쌓인 요청이 스레드·DB 커넥션을 끝없이 붙잡지
# 않도록. 넘기면 CompanyBusyError (main 의 예외 처리기가 409 "잠시 후 다시"로 돌려준다).
WRITE_LOCK_WAIT_SECONDS = 600.0  # 백그라운드 저장·업로드 — 큰 엑셀 교체가 끝나기를 기다린다
INTERACTIVE_WAIT_SECONDS = 20.0  # 화면에서 기다리는 요청(행 수정·되돌리기·미리보기 등)


class CompanyBusyError(UserFacingError, RuntimeError):
    """같은 기업의 다른 저장이 끝나지 않아 기다리다 포기했다."""

    status_code = 409

    def __init__(self, company_id: int) -> None:
        super().__init__("같은 계정의 다른 저장이 진행 중입니다. 잠시 후 다시 시도해 주세요.")
        self.company_id = company_id


class SaveConflictError(UserFacingError, RuntimeError):
    """잠금 밖의 다른 쓰기와 겹쳐 일부 행이 그쪽 값으로 남았다(중복도, 남의 행 삭제도 없다)."""

    status_code = 409

    def __init__(self, keys: list[tuple]) -> None:
        super().__init__(
            f"다른 저장과 겹쳐 {len(keys)}개 행이 반영되지 않았습니다. 다시 저장해 주세요."
        )
        self.keys = keys
        self.undo_id = ""  # 이 저장이 덮어쓴 기존 값의 되돌리기 id(있으면)


class DuplicateRowsError(UserFacingError, ValueError):
    """한 파일 안에 같은 날짜·매체 행이 여러 개라 하나로 합칠 수 없다."""

    status_code = 400


class CompanyWriteLock:
    """같은 기업의 마케팅 데이터 쓰기를 한 번에 하나씩 하게 하는 잠금 — 같은 스레드는 재진입."""

    def __init__(self, company_id: int) -> None:
        self.company_id = company_id
        self._lock = threading.RLock()

    def acquire(self, timeout: float = WRITE_LOCK_WAIT_SECONDS) -> None:
        if not self._lock.acquire(timeout=timeout):
            raise CompanyBusyError(self.company_id)

    def release(self) -> None:
        self._lock.release()

    @contextmanager
    def hold(self, timeout: float = WRITE_LOCK_WAIT_SECONDS):
        self.acquire(timeout)
        try:
            yield self
        finally:
            self.release()

    def __enter__(self) -> "CompanyWriteLock":
        self.acquire()
        return self

    def __exit__(self, *_exc) -> None:
        self.release()


_write_locks: dict[int, CompanyWriteLock] = {}
_write_locks_guard = threading.Lock()


def company_write_lock(company_id: int) -> CompanyWriteLock:
    """기업별 쓰기 잠금(기업마다 하나). `with company_write_lock(cid):` 로 쓴다."""
    with _write_locks_guard:
        lock = _write_locks.get(company_id)
        if lock is None:
            lock = _write_locks[company_id] = CompanyWriteLock(company_id)
        return lock


def _save_undo_snapshot(undo_id: str, rows: list[dict], company_id: int) -> None:
    """되돌리기 스냅샷을 DB에 저장한다.

    이 클래스는 self.db가 None인 채로도 쓰이므로(save_mapped_dataframe 경로)
    스냅샷 저장은 항상 자체 세션으로 처리한다.
    """
    db = SessionLocal()
    try:
        UndoSnapshotRepository(db).create(undo_id, rows, company_id=company_id)
        db.commit()
    finally:
        db.close()


def _pop_undo_snapshot(undo_id: str, company_id: int) -> list[dict] | None:
    """스냅샷을 꺼내고 삭제한다. 없거나 만료됐거나 **타기업 것이면** None."""
    from app.services.task_store import UNDO_TTL_SECONDS  # 순환 임포트 방지용 지연 임포트

    db = SessionLocal()
    try:
        repo = UndoSnapshotRepository(db)
        snapshot = repo.get(undo_id)
        if snapshot is None or snapshot.company_id != company_id:
            # undo_id(uuid)를 알아도 남의 기업 데이터를 되돌릴 수는 없다.
            return None

        age = (datetime.now(timezone.utc) - snapshot.created_at).total_seconds()
        rows = list(snapshot.rows or [])
        repo.delete(undo_id)
        db.commit()
        return None if age > UNDO_TTL_SECONDS else rows
    finally:
        db.close()


@retry(
    retry=retry_if_exception_type(OperationalError),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
)
def _insert_chunk(df_chunk: pd.DataFrame) -> int:
    with engine.begin() as conn:
        method = _insert_skip_existing if _has_unique_key(conn) else "multi"
        inserted = df_chunk.to_sql(
            "marketing_data", con=conn, if_exists="append", index=False, method=method
        )
    return len(df_chunk) if inserted is None else int(inserted)


_UNIQUE_KEY = ("company_id", "report_date", "campaign_type")
_UNIQUE_NAME = "uq_marketing_company_date_media"
_unique_key_seen: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()  # engine → True


def _has_unique_key(conn) -> bool:
    """marketing_data 에 (기업, 날짜, 매체) 유일 제약이 있는지 — DB 마다 한 번만 본다.

    ON CONFLICT 는 맞는 유일 제약이 없으면 DB 가 문장 자체를 거부한다. 마이그레이션 0021 이 아직
    안 된 DB(로컬·스크립트·되돌린 DB)에서 저장이 "기존 행 삭제 → 삽입 실패"로 데이터를 잃지
    않게, 제약이 없으면 예전처럼 그냥 삽입한다. 제약이 있다는 답만 기억한다(나중에 생길 수 있다).
    """
    if _unique_key_seen.get(conn.engine):
        return True
    inspector = sa_inspect(conn)
    found = any(
        c.get("name") == _UNIQUE_NAME or tuple(c.get("column_names") or ()) == _UNIQUE_KEY
        for c in inspector.get_unique_constraints("marketing_data")
    ) or any(
        i.get("unique") and tuple(i.get("column_names") or ()) == _UNIQUE_KEY
        for i in inspector.get_indexes("marketing_data")
    )
    if found:
        _unique_key_seen[conn.engine] = True
    return found


def _insert_skip_existing(table, conn, keys, data_iter) -> int:
    """pandas to_sql 삽입 — 이미 있는 (기업, 날짜, 매체) 키는 건너뛴다(ON CONFLICT DO NOTHING).

    저장은 잠금 안에서 그 키를 먼저 지우므로 평소에는 건너뛸 행이 없다. 건너뛰는 것은
    - 커밋은 됐는데 응답을 못 받아 청크를 재시도한 경우(@retry) — 같은 행이 이미 들어가 있다
    - 잠금 밖의 다른 쓰기가 끼어든 경우 — 그쪽 행을 지우지 않고 남긴다
    예외로 저장 전체를 되돌리면(_rewrite_rows) 이미 들어간 행이나 남의 행까지 지우게 되므로
    여기서는 건너뛰기만 하고, 값이 다른지는 저장이 끝난 뒤 _check_skipped_rows 가 본다.
    """
    rows = [dict(zip(keys, row)) for row in data_iter]
    if not rows:
        return 0
    dialect = conn.dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as dialect_insert
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as dialect_insert
    else:  # pragma: no cover — 운영은 PostgreSQL, 테스트는 SQLite
        return conn.execute(table.table.insert(), rows).rowcount
    stmt = dialect_insert(table.table).values(rows).on_conflict_do_nothing(
        index_elements=list(_UNIQUE_KEY)
    )
    inserted = conn.execute(stmt).rowcount
    if inserted is not None and 0 <= inserted < len(rows):
        logger.warning("이미 있는 날짜·매체 행 %d개를 건너뛰었습니다", len(rows) - inserted)
    return inserted


def _insert_in_chunks(db_df: pd.DataFrame, chunk_size: int = _INSERT_CHUNK_SIZE) -> None:
    """대량 INSERT를 작은 트랜잭션으로 나눠 커넥션 리셋(WinError 10054) 위험을 줄인다.

    건너뛴 행(이미 있던 키)이 있으면 저장하려던 값과 DB 값을 맞춰 본다 — 재시도로 이미 들어간
    같은 행이면 그대로 두고, 다른 쓰기의 값이 남았으면 SaveConflictError. 이 확인은 삽입이 다 끝난
    뒤라 저장 실패 복구(_rewrite_rows)를 부르지 않는다 — 남의 행을 지우지 않는다.
    """
    inserted = 0
    for start in range(0, len(db_df), chunk_size):
        inserted += _insert_chunk(db_df.iloc[start : start + chunk_size])
    if inserted < len(db_df):
        _check_skipped_rows(db_df)


def _same_value(a, b) -> bool:
    a = None if a is None or (isinstance(a, float) and math.isnan(a)) else float(a)
    b = None if b is None or (isinstance(b, float) and math.isnan(b)) else float(b)
    if a is None or b is None:
        return (a or 0.0) == (b or 0.0)
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-6)


def _check_skipped_rows(db_df: pd.DataFrame) -> None:
    company_id = int(db_df["company_id"].iloc[0])
    cols = [c for c in _SUM_COLUMNS if c in db_df.columns]
    with engine.begin() as conn:
        stored = {
            (str(r.report_date), r.campaign_type): r._mapping
            for r in conn.execute(
                text(
                    f"SELECT report_date, campaign_type, {', '.join(cols)} FROM marketing_data "
                    "WHERE company_id = :cid AND report_date BETWEEN :lo AND :hi"
                ),
                {"cid": company_id, "lo": min(db_df["report_date"]), "hi": max(db_df["report_date"])},
            )
        }
    conflicts = []
    for row in db_df.itertuples(index=False):
        key = (str(row.report_date), row.campaign_type)
        have = stored.get(key)
        if have is None or not all(_same_value(getattr(row, c), have[c]) for c in cols):
            conflicts.append(key)
    if conflicts:
        logger.error("다른 쓰기와 겹쳐 반영되지 않은 행 (company=%s): %s", company_id, conflicts[:20])
        raise SaveConflictError(conflicts)


def _delete_combo(conn, report_date, campaign_type, company_id: int) -> None:
    # raw SQL 은 ORM 스코핑 밖이다 — company 조건을 빠뜨리면 같은 날짜·매체의
    # 타기업 행까지 지운다. 이 파일의 모든 raw 쿼리는 :cid 를 반드시 바인딩한다.
    conn.execute(
        text(
            "DELETE FROM marketing_data "
            "WHERE report_date = :d AND campaign_type = :c AND company_id = :cid"
        ),
        {"d": report_date, "c": campaign_type, "cid": company_id},
    )


_KEY_COLUMNS = ["report_date", "campaign_type"]
_SUM_COLUMNS = (
    "impressions", "clicks", "cost", "conversions",
    "conversion_revenue", "signup", "purchase", "apply",
)  # fmt: skip


def _details(df: pd.DataFrame) -> pd.Series:
    total = pd.Series(0.0, index=df.index)
    for c in ("signup", "purchase", "apply"):
        if c in df.columns:
            total = total + pd.to_numeric(df[c], errors="coerce").fillna(0)
    return total


def check_duplicate_keys(df: pd.DataFrame) -> None:
    """저장 전에 같은 날짜·매체 행을 한 행으로 만들 수 있는지만 본다(못 하면 DuplicateRowsError).

    엑셀 교체 저장은 기간을 먼저 지우고 저장한다 — 지운 뒤에 거절되면 되돌리기에 기댈 수밖에 없으니
    지우기 전에 부른다.
    """
    if not set(_KEY_COLUMNS) <= set(df.columns):
        return  # 키 열이 없으면 볼 것이 없다 — 저장 단계가 형식 오류를 알린다
    probe = df.copy()
    probe["report_date"] = pd.to_datetime(probe["report_date"]).dt.date
    _collapse_duplicate_keys(probe)


def _collapse_duplicate_keys(df: pd.DataFrame) -> pd.DataFrame:
    """같은 (날짜, 매체) 행이 여러 개면 한 행으로 만든다 — DB 는 기업·날짜·매체당 한 행(유일 제약).

    예전에는 그대로 여러 행으로 넣었고 화면·리포트는 그 행들을 더했다. 같은 숫자를 유지하려고
    - 값이 완전히 같은 행들은 한 행만 남긴다(같은 줄을 두 번 넣은 사본)
    - 값이 다르면 숫자 열을 더한다 — 단 총 전환수 규칙(세부 전환 합, 세부가 0 이면 전환수)이
      행마다 적용된 뒤 합해지던 것이라, 세부가 있는 행과 전환수만 있는 행이 섞이면 더한 한 행으로는
      같은 총 전환수가 나오지 않는다. 그때는 추측하지 않고 DuplicateRowsError 로 알린다.
    업로드 출처 표시(_has_media/_has_conv)는 하나라도 있으면 있는 것으로 본다.
    """
    if df.empty or not df.duplicated(_KEY_COLUMNS).any():
        return df
    value_cols = [c for c in _SUM_COLUMNS if c in df.columns]
    # 1) 완전히 같은 사본 제거
    df = df.drop_duplicates(_KEY_COLUMNS + value_cols)
    dup = df.duplicated(_KEY_COLUMNS, keep=False)
    if not dup.any():
        return df
    # 2) 총 전환수 규칙이 섞이는 키는 합칠 수 없다
    has_details = _details(df) != 0
    mixed = (
        df[dup].assign(_d=has_details[dup]).groupby(_KEY_COLUMNS, dropna=False)["_d"].nunique() > 1
    )
    if mixed.any():
        keys = [f"{d} {m}" for d, m in mixed[mixed].index[:5]]
        raise DuplicateRowsError(
            "같은 날짜·매체 행이 여러 개인데 세부 전환(회원가입·구매·신청)이 있는 행과 없는 행이 섞여 "
            f"하나로 합칠 수 없습니다: {', '.join(keys)} — 파일에서 한 행으로 정리해 다시 올려 주세요."
        )
    agg = {}
    for col in df.columns:
        if col in _KEY_COLUMNS:
            continue
        if col in _SUM_COLUMNS:
            agg[col] = "sum"
        elif col in ("_has_media", "_has_conv"):
            agg[col] = "max"
        else:
            agg[col] = "first"
    logger.warning("같은 날짜·매체 행 %d개를 합쳐 저장합니다", int(df.duplicated(_KEY_COLUMNS).sum()))
    return df.groupby(_KEY_COLUMNS, as_index=False, sort=False, dropna=False).agg(agg)


def _rewrite_rows(
    rows: list[dict], clear_combos: pd.DataFrame | None = None, *, company_id: int
) -> int:
    """비울 범위를 지운 뒤 rows 를 그대로 되돌려 놓는다.

    clear_combos 를 주면 그 (날짜, 매체) 범위를, 주지 않으면 rows 가 덮는 범위를
    비운다. 업서트 실패 복구는 더 넓은 범위를 비워야 한다 — 청크 INSERT 가 중간에
    깨지면 먼저 들어간 청크가 남는데, 원래 값이 없던 조합(되돌릴 행도 없는 조합)에
    들어간 새 행은 rows 범위만 비워서는 지워지지 않기 때문이다.

    되돌리기(restore_undo)와 업서트 실패 복구가 같은 동작을 해야 해서 한 곳에 둔다.
    """
    df = None
    if rows:
        df = pd.DataFrame(rows)
        df["report_date"] = pd.to_datetime(df["report_date"]).dt.date
        # 유일 제약 전에 뜬 스냅샷에는 같은 키 행이 둘 있을 수 있다 — 업로드와 같은 규칙으로
        # 화면이 보여 주던 숫자 그대로 한 행으로 만든다
        df = _collapse_duplicate_keys(df)

    combos = clear_combos
    if combos is None:
        if df is None:
            return 0
        combos = df[["report_date", "campaign_type"]].drop_duplicates()

    with engine.begin() as conn:
        for _, row in combos.iterrows():
            _delete_combo(conn, row["report_date"], str(row["campaign_type"]), company_id)

    if df is None:
        return 0

    # 스냅샷 행에는 company_id 가 없다(_SNAPSHOT_FIELDS) — 소속은 인자가 결정한다.
    df["company_id"] = company_id
    _insert_in_chunks(df)
    return len(df)


_SNAPSHOT_FIELDS = (
    "report_date", "campaign_type", "impressions", "clicks", "cost",
    "conversions", "conversion_revenue", "signup", "purchase", "apply",
)


def _model_to_snapshot(row: MarketingData) -> dict:
    """ORM 행 → 되돌리기 스냅샷 dict. _upsert 가 SELECT 로 만드는 것과 같은 모양."""
    snapshot = {}
    for field in _SNAPSHOT_FIELDS:
        value = getattr(row, field)
        if value is None and field in ("signup", "purchase", "apply"):
            value = 0  # SELECT 쪽 COALESCE(...,0) 과 맞춘다
        snapshot[field] = _json_safe(value)
    return snapshot


def restore_rows(rows: list[dict], *, company_id: int) -> int:
    """스냅샷 행을 DB 에 되돌린다 — 삭제가 이미 커밋된 뒤 실패했을 때 쓰는 진입점."""
    with company_write_lock(company_id):
        return _rewrite_rows(rows, company_id=company_id)


class MarketingRepository:
    """마케팅 실적·기간 메타 저장소 — 모든 읽기·쓰기가 생성 시 받은 기업 범위다.

    company_id 가 **필수**인 이유: 기본값을 두면 빠뜨린 호출부가 에러 대신 조용히
    엉뚱한 기업(sy)의 데이터를 읽는다 — 격리 위반이 가장 들키기 어려운 형태로
    숨는다. 빠뜨리면 그 자리에서 TypeError 로 드러나게 한다.
    """

    def __init__(self, db: Session | None, company_id: int):
        self.db = db
        self.company_id = company_id

    # ── 저장 ──────────────────────────────────────────────────────────────────

    def save_from_kpis(
        self,
        media_kpis: dict[str, pd.DataFrame],
        media_authority: dict[str, bool] | None = None,
        conv_authority: dict[str, bool] | None = None,
    ) -> tuple[int, dict, str]:
        """media_kpis dict → DB row 변환 후 UPSERT.

        media_authority/conv_authority: 라벨별로 "이번 업로드가 노출/클릭/비용(media)
        또는 전환(conv) 데이터를 실제로 갖고 있었는지"를 표시. 파일을 하나씩 나눠
        올리는 경우(예: 전환 파일만 업로드) 그 그룹은 값이 0으로 계산되는데, 이 정보가
        없으면 UPSERT가 기존 행을 통째로 지우고 0으로 덮어써 이전에 저장된 값을
        잃어버린다. 미지정 시 기존 동작대로 항상 덮어씀(회귀 없음).
        """
        if not media_kpis:
            return 0, {}, ""
        media_authority = media_authority or {}
        conv_authority = conv_authority or {}
        records = []
        for campaign_type, daily_df in media_kpis.items():
            has_media = media_authority.get(campaign_type, True)
            has_conv = conv_authority.get(campaign_type, True)
            for _, row in daily_df.iterrows():
                records.append({
                    "report_date": pd.to_datetime(str(row["date"])[:10]).date(),
                    "campaign_type": campaign_type,
                    "impressions": int(row.get("impressions") or 0),
                    "clicks": int(row.get("clicks") or 0),
                    "cost": float(row.get("cost") or 0),
                    # 정수 컬럼이라 소수 전환수(구글)는 여기서 반올림된다. 온전한 값은
                    # signup/purchase/apply 에 남고 읽을 때 resolve_total_conv 가 합산한다.
                    "conversions": int(round(float(row.get("total_conv") or 0))),
                    "conversion_revenue": float(row.get("revenue") or 0),
                    "signup": float(row.get("signup") or 0),
                    "purchase": float(row.get("purchase") or 0),
                    "apply": float(row.get("apply") or 0),
                    "_has_media": has_media,
                    "_has_conv": has_conv,
                })
        if not records:
            return 0, {}, ""
        return self._upsert(pd.DataFrame(records))

    def save_dataframe(self, df: pd.DataFrame) -> tuple[int, dict, str]:
        """CSV DataFrame을 DB 컬럼명으로 변환 후 UPSERT (레거시 경로 호환용)"""
        mapping = {
            "일별": "report_date",
            "시트명": "campaign_type",
            "노출수": "impressions",
            "클릭수": "clicks",
            "총비용": "cost",
            "총 전환수": "conversions",
            "총 전환매출액(원)": "conversion_revenue",
        }
        db_df = df.rename(columns=mapping).copy()
        for col in mapping.values():
            if col not in db_df.columns:
                db_df[col] = 0
        for col in ("signup", "purchase", "apply"):
            if col not in db_df.columns:
                db_df[col] = 0.0
        db_df = db_df[list(mapping.values()) + ["signup", "purchase", "apply"]]
        db_df["report_date"] = pd.to_datetime(db_df["report_date"]).dt.date
        return self._upsert(db_df)

    def save_mapped_dataframe(self, df: pd.DataFrame) -> tuple[int, dict, str]:
        """이미 DB 컬럼명으로 매핑된 DataFrame을 UPSERT (Excel 불러오기용)"""
        db_df = df.copy()
        db_df["report_date"] = pd.to_datetime(db_df["report_date"]).dt.date
        return self._upsert(db_df)

    _MEDIA_FIELDS = ("impressions", "clicks", "cost")
    _CONV_FIELDS = ("conversions", "conversion_revenue", "signup", "purchase", "apply")

    def _upsert(self, db_df: pd.DataFrame) -> tuple[int, dict, str]:
        with company_write_lock(self.company_id):
            return self._upsert_locked(db_df)

    def _upsert_locked(self, db_df: pd.DataFrame) -> tuple[int, dict, str]:
        """(report_date, campaign_type) 기준 UPSERT.
        삭제된 행을 undo_snapshots 테이블에 보관, (삽입 수, diff, undo_id) 반환.

        db_df에 _has_media/_has_conv 컬럼이 있으면(save_from_kpis 경유), 이번 업로드가
        해당 그룹(노출/클릭/비용 또는 전환)의 데이터를 실제로 갖고 있지 않은 행은
        기존 DB 값을 그대로 유지한다 — 파일을 하나씩 나눠 올릴 때 이전에 저장된
        값이 0으로 덮어써지는 것을 방지.

        쓰기 순서가 중요하다. 예전에는 DELETE 를 먼저 커밋하고 INSERT 한 다음
        마지막에 스냅샷을 저장해서, INSERT 가 끝내 실패하면 기존 행은 이미
        지워졌는데 되돌릴 스냅샷도 없어 복구가 불가능했다. 지금은
        읽기 → 스냅샷 저장 → (삭제+삽입) 순서로 하고, 쓰기가 실패하면
        스냅샷으로 되돌린다. INSERT 를 작은 트랜잭션으로 쪼개는 것은 Supabase
        풀러의 커넥션 리셋을 피하려는 의도라 그대로 둔다.
        """
        db_df = _collapse_duplicate_keys(db_df)
        has_authority_cols = "_has_media" in db_df.columns and "_has_conv" in db_df.columns
        combos = db_df[["report_date", "campaign_type"]].drop_duplicates()
        diff: dict[str, dict[str, list[str]]] = {}
        undo_rows: list[dict] = []
        stale_combos: list[tuple] = []
        undo_id = str(_uuid.uuid4())

        # 1단계 — 읽기만. 덮어쓸 기존 행을 모아 스냅샷과 diff 를 만든다.
        with engine.begin() as conn:
            for _, row in combos.iterrows():
                ct = str(row["campaign_type"])
                ds = str(row["report_date"])

                existing = conn.execute(
                    text(
                        "SELECT report_date, campaign_type, impressions, clicks, cost, "
                        "conversions, conversion_revenue, "
                        "COALESCE(signup,0) AS signup, COALESCE(purchase,0) AS purchase, "
                        "COALESCE(apply,0) AS apply "
                        "FROM marketing_data "
                        "WHERE report_date = :d AND campaign_type = :c AND company_id = :cid"
                    ),
                    {"d": row["report_date"], "c": ct, "cid": self.company_id},
                ).fetchall()

                bucket = "updated" if existing else "added"
                diff.setdefault(ct, {"added": [], "updated": []})[bucket].append(ds)

                if existing:
                    stale_combos.append((row["report_date"], ct))
                    for r in existing:
                        undo_rows.append({k: _json_safe(v) for k, v in r._mapping.items()})

                    if has_authority_cols:
                        existing_row = dict(existing[0]._mapping)
                        mask = (db_df["report_date"] == row["report_date"]) & (db_df["campaign_type"] == ct)
                        for i in db_df.index[mask]:
                            if not db_df.at[i, "_has_media"]:
                                for f in self._MEDIA_FIELDS:
                                    db_df.at[i, f] = existing_row[f]
                            if not db_df.at[i, "_has_conv"]:
                                for f in self._CONV_FIELDS:
                                    db_df.at[i, f] = existing_row[f]

        if has_authority_cols:
            db_df = db_df.drop(columns=["_has_media", "_has_conv"])

        # 2단계 — 아무것도 지우기 전에 스냅샷부터 남긴다.
        try:
            _save_undo_snapshot(undo_id, undo_rows, self.company_id)
        except Exception:
            if undo_rows:
                # 덮어쓸 기존 행이 있는데 복구 지점을 못 남겼다면 지우면 안 된다 —
                # 되돌릴 수단 없이 기존 데이터를 날리는 것이 바로 이 순서가 막으려는 상황이다.
                logger.exception("되돌리기 스냅샷 저장 실패 — 기존 데이터를 보호하기 위해 업서트를 중단합니다.")
                raise
            # 덮어쓸 기존 행이 없으면 잃을 것도 없다. 되돌리기 기능의 장애가
            # 업로드 자체를 막지 않도록 여기서는 계속 진행한다.
            logger.exception("되돌리기 스냅샷 저장 실패 — 되돌릴 기존 데이터가 없어 업로드는 계속합니다.")
            undo_id = ""

        # 3단계 — 덮어쓰기. 실패하면 방금 남긴 스냅샷으로 되돌리고 그대로 올린다.
        try:
            if stale_combos:
                with engine.begin() as conn:
                    for report_date, ct in stale_combos:
                        _delete_combo(conn, report_date, ct, self.company_id)

            db_df = db_df.copy()
            db_df["company_id"] = self.company_id
            _insert_in_chunks(db_df)
        except SaveConflictError as exc:
            # 삽입은 끝났고 일부 키만 다른 쓰기의 값으로 남았다 — 되돌리면(_rewrite_rows) 그 쓰기의
            # 행까지 지우므로 그대로 두고 알린다(중복은 없다). 덮어쓴 기존 값은 undo_id 로 되돌릴 수 있다.
            exc.undo_id = undo_id
            logger.error("저장 겹침 — 덮어쓴 기존 값은 undo_id=%s 로 되돌릴 수 있습니다.", undo_id)
            raise
        except Exception:
            logger.exception("업서트 실패 — 스냅샷(undo_id=%s)으로 복구를 시도합니다.", undo_id)
            try:
                # 비울 범위는 스냅샷이 아니라 이번 업서트가 건드린 전체 범위다 —
                # 원래 값이 없던 조합에도 청크 INSERT 로 새 행이 들어갔을 수 있다.
                _rewrite_rows(undo_rows, clear_combos=combos, company_id=self.company_id)
            except Exception:
                # 복구까지 실패하면 스냅샷은 DB 에 남아 있으므로 undo_id 로 되돌릴 수 있다.
                logger.exception("복구 실패 — undo_id=%s 로 수동 복구가 필요합니다.", undo_id)
            raise

        return len(db_df), diff, undo_id

    # ── 되돌리기 ──────────────────────────────────────────────────────────────

    def restore_undo(self, undo_id: str) -> tuple[bool, str]:
        with company_write_lock(self.company_id):
            return self._restore_undo_locked(undo_id)

    def _restore_undo_locked(self, undo_id: str) -> tuple[bool, str]:
        saved_rows = _pop_undo_snapshot(undo_id, self.company_id)
        if saved_rows is None:
            return False, "되돌릴 수 없습니다. 시간이 초과되었거나 이미 되돌렸습니다."

        if not saved_rows:
            # 덮어쓸 기존 데이터가 없던 업로드다. 되돌릴 것이 없다는 사실을 그대로
            # 알린다 — 예전에는 "삭제합니다" 라고 했지만 실제로 지우는 코드가 없어,
            # 아무 일도 하지 않고 성공했다고 보고하고 있었다.
            return False, "되돌릴 이전 데이터가 없습니다. (이 기간에 처음 저장된 업로드입니다.)"

        try:
            restored = _rewrite_rows(saved_rows, company_id=self.company_id)
        except Exception:
            # 스냅샷은 이미 꺼내 지웠다 — 다시 넣어 두지 않으면 "다시 시도"가 "이미 되돌렸습니다"가 된다
            try:
                _save_undo_snapshot(undo_id, saved_rows, self.company_id)
            except Exception:
                logger.exception("되돌리기 실패 후 스냅샷 재보관도 실패 (undo_id=%s)", undo_id)
            raise
        return True, f"이전 상태로 되돌렸습니다. ({restored}개 행 복원)"

    # ── 조회 ──────────────────────────────────────────────────────────────────

    def get_available_periods(self) -> list[dict]:
        rows = (
            self.db.query(
                extract("year", MarketingData.report_date).label("year"),
                extract("month", MarketingData.report_date).label("month"),
            )
            .filter(MarketingData.company_id == self.company_id)
            .distinct()
            .order_by(
                extract("year", MarketingData.report_date).desc(),
                extract("month", MarketingData.report_date).desc(),
            )
            .all()
        )
        return [{"year": int(r.year), "month": int(r.month)} for r in rows]

    def _get_period_meta(self, year: int, month: int) -> MarketingPeriodMeta | None:
        return (
            self.db.query(MarketingPeriodMeta)
            .filter(
                MarketingPeriodMeta.company_id == self.company_id,
                MarketingPeriodMeta.year == year,
                MarketingPeriodMeta.month == month,
            )
            .first()
        )

    def get_comment_meta(self, year: int, month: int) -> tuple[str, datetime | None]:
        row = self._get_period_meta(year, month)
        if not row:
            return "", None
        return row.comment, row.comment_updated_at

    def get_media_budgets(self, year: int, month: int) -> tuple[dict[str, float], tuple[int, int] | None]:
        """(매체별 예산, 그 값을 가져온 연월). 값이 없으면 ({}, None).

        요청한 기간에 예산이 없으면 그 이전에 입력된 가장 최근 기간의 값을 이어받는다.
        예산은 계약이 바뀌지 않는 한 매달 같은 값이라, 매달 다시 입력하게 하면
        입력을 건너뛴 달의 예산소진율·잔여광고비가 통째로 0이 되기 때문이다.
        """
        # 예전에는 기간 메타를 전부 메모리로 읽어 파이썬에서 걸렀다. 엑셀을 내보낼
        # 때마다 호출되는 경로라, 기간이 쌓일수록 매번 전체 스캔이 됐다. 정렬·범위
        # 조건을 SQL 로 내리고, 쓸 수 있는 값이 나오는 첫 행에서 멈춘다.
        #
        # "값이 있는 행" 판정을 SQL 의 IS NOT NULL 로만 할 수는 없다. 예산을 비우면
        # (set_media_budgets 에 빈 dict) 컬럼에 파이썬 None 이 들어가는데, JSON 타입은
        # 그걸 SQL NULL 이 아니라 **JSON null** 로 저장할 수 있다. 그런 행이 "가장 최근"
        # 으로 뽑히면 그 달부터 이후 전부가 예산 0 이 된다 — 이 함수가 막으려던 바로 그
        # 상황이다. 최종 판정은 파이썬 truthiness 로 한다.
        ordinal = MarketingPeriodMeta.year * 12 + MarketingPeriodMeta.month
        candidates = (
            self.db.query(MarketingPeriodMeta)
            .filter(
                MarketingPeriodMeta.company_id == self.company_id,
                ordinal <= year * 12 + month,
            )
            .order_by(ordinal.desc())
        )

        for row in candidates:
            if not row.media_budgets:
                continue  # 비워 둔 달은 건너뛰고 그 이전 값을 이어받는다
            budgets = {str(k): float(v) for k, v in row.media_budgets.items() if v is not None}
            if budgets:
                return budgets, (row.year, row.month)

        return {}, None

    def set_media_budgets(self, year: int, month: int, budgets: dict[str, float]) -> None:
        """해당 기간의 매체별 예산을 통째로 교체한다. 빈 dict 를 주면 설정을 지운다."""
        value = {str(k): float(v) for k, v in budgets.items()} or None

        row = self._get_period_meta(year, month)
        if row:
            row.media_budgets = value
        else:
            self.db.add(
                MarketingPeriodMeta(
                    company_id=self.company_id,
                    year=year,
                    month=month,
                    comment="",
                    media_budgets=value,
                )
            )

    def get_excel_content(self, year: int, month: int) -> bytes | None:
        """Supabase Storage에서 해당 연월의 엑셀 원본을 가져온다."""
        row = self._get_period_meta(year, month)
        if not row or not row.excel_path:
            return None
        return storage_service.download_excel(row.excel_path)

    def upsert_period_meta(
        self,
        year: int,
        month: int,
        *,
        comment: str | None = None,
        comment_prompt_hash: str | None = None,
        excel_content: bytes | None = None,
    ) -> datetime | None:
        """엑셀 원본은 Supabase Storage에 업로드하고, DB에는 object path만 저장한다.

        comment_prompt_hash 는 AI 가 그 코멘트를 만들 때 쓴 프롬프트의 지문이다.
        코멘트를 쓰면서 지문을 주지 않으면 **지문을 비운다** — 사람이 엑셀에서 넣은
        코멘트를 AI 산출물로 착각해 재사용하면 안 되기 때문이다.

        코멘트를 저장했으면 그 시각을 돌려준다(화면이 "n분 전 생성"을 표시한다).
        """
        excel_path = (
            storage_service.upload_excel(year, month, excel_content)
            if excel_content is not None
            else None
        )

        comment_updated_at = datetime.now(timezone.utc) if comment is not None else None

        row = self._get_period_meta(year, month)
        if row:
            if comment is not None:
                row.comment = comment
                row.comment_updated_at = comment_updated_at
                row.comment_prompt_hash = comment_prompt_hash
            if excel_path is not None:
                row.excel_path = excel_path
        else:
            self.db.add(
                MarketingPeriodMeta(
                    company_id=self.company_id,
                    year=year,
                    month=month,
                    comment=comment or "",
                    comment_updated_at=comment_updated_at,
                    comment_prompt_hash=comment_prompt_hash if comment is not None else None,
                    excel_path=excel_path,
                )
            )
        return comment_updated_at

    def get_comment_for_prompt(self, year: int, month: int, prompt_hash: str) -> str | None:
        """같은 프롬프트로 이미 받아 둔 코멘트. 없거나 지문이 다르면 None."""
        row = self._get_period_meta(year, month)
        if row is None or not row.comment or row.comment_prompt_hash != prompt_hash:
            return None
        return row.comment

    def list_period_overview(self) -> list[dict]:
        """관리자 화면용 연월별 요약 — 행 수, 데이터 기간, 코멘트/엑셀 보유 여부.

        데이터 행은 지웠지만 코멘트만 남은 연월도 목록에 나와야 정리할 수 있으므로,
        marketing_data 집계와 marketing_period_meta 를 합집합으로 만든다.
        """
        year_col = extract("year", MarketingData.report_date)
        month_col = extract("month", MarketingData.report_date)

        rows = (
            self.db.query(
                year_col.label("year"),
                month_col.label("month"),
                func.count(MarketingData.id).label("row_count"),
                func.min(MarketingData.report_date).label("first_date"),
                func.max(MarketingData.report_date).label("last_date"),
            )
            .filter(MarketingData.company_id == self.company_id)
            .group_by(year_col, month_col)
            .all()
        )
        overview: dict[tuple[int, int], dict] = {
            (int(r.year), int(r.month)): {
                "year": int(r.year),
                "month": int(r.month),
                "row_count": int(r.row_count),
                "first_date": r.first_date.isoformat() if r.first_date else None,
                "last_date": r.last_date.isoformat() if r.last_date else None,
                "has_comment": False,
                "comment_updated_at": None,
                "has_excel": False,
                "has_budget": False,
            }
            for r in rows
        }

        for meta in (
            self.db.query(MarketingPeriodMeta)
            .filter(MarketingPeriodMeta.company_id == self.company_id)
            .all()
        ):
            key = (meta.year, meta.month)
            entry = overview.setdefault(key, {
                "year": meta.year,
                "month": meta.month,
                "row_count": 0,
                "first_date": None,
                "last_date": None,
                "has_comment": False,
                "comment_updated_at": None,
                "has_excel": False,
                "has_budget": False,
            })
            entry["has_comment"] = bool(meta.comment)
            entry["comment_updated_at"] = meta.comment_updated_at
            entry["has_excel"] = bool(meta.excel_path)
            entry["has_budget"] = bool(meta.media_budgets)

        return sorted(overview.values(), key=lambda e: (e["year"], e["month"]), reverse=True)

    def delete_period(self, year: int, month: int) -> dict:
        """연월 데이터를 통째로 삭제한다 — 행 + 메타(코멘트) + Storage 엑셀 원본.

        Storage 삭제가 실패해도 DB 정리는 진행한다. 남은 객체는 고아가 되지만,
        여기서 멈추면 화면에서 지울 방법이 사라지기 때문이다.
        """
        deleted_rows = self.delete_rows_by_period(year, month)

        meta = self._get_period_meta(year, month)
        excel_deleted = False
        if meta is not None:
            if meta.excel_path:
                try:
                    storage_service.delete_object(meta.excel_path)
                    excel_deleted = True
                except Exception:
                    logger.exception("엑셀 원본 삭제 실패 (메타는 삭제 진행): %s", meta.excel_path)
            self.db.delete(meta)

        return {
            "deleted_rows": deleted_rows,
            "deleted_meta": meta is not None,
            "deleted_excel": excel_deleted,
        }

    def snapshot_periods(self, periods: list[tuple[int, int]]) -> tuple[str, list[dict]]:
        """여러 기간의 현재 행을 되돌리기 스냅샷으로 남기고 (undo_id, rows) 반환.

        기간을 통째로 지우고 다시 넣는 엑셀 교체 경로에서, 지우기 전에 복구 지점을
        확보하려고 쓴다. 저장이 실패하면 호출자가 rows 로 즉시 되돌리고, 그마저
        실패해도 undo_id 로 수동 복구할 수 있도록 DB 에도 남긴다.
        """
        rows = [
            _model_to_snapshot(row)
            for year, month in periods
            for row in self.get_rows_by_period(year, month)
        ]
        undo_id = str(_uuid.uuid4())
        _save_undo_snapshot(undo_id, rows, self.company_id)
        return undo_id, rows

    def delete_rows_by_period(self, year: int, month: int) -> int:
        deleted = (
            self.db.query(MarketingData)
            .filter(MarketingData.company_id == self.company_id, in_month(year, month))
            .delete(synchronize_session=False)
        )
        return int(deleted)

    def get_rows_by_period(self, year: int, month: int) -> list[MarketingData]:
        return (
            self.db.query(MarketingData)
            .filter(MarketingData.company_id == self.company_id, in_month(year, month))
            .order_by(MarketingData.report_date, MarketingData.campaign_type)
            .all()
        )

    def get_period_totals(self, year: int, month: int) -> dict | None:
        """해당 연월 전체 합계. 데이터가 없으면 None.

        엑셀 summary 시트의 '전월' 행을 채우는 데 쓴다 — 템플릿에 그 달 시트가 없어
        다른 달을 복사해 만들 때, 복사본에 남은 옛 전월 숫자를 이걸로 덮어쓴다.
        """
        r = (
            self.db.query(
                func.sum(MarketingData.impressions).label("impressions"),
                func.sum(MarketingData.clicks).label("clicks"),
                func.sum(MarketingData.cost).label("cost"),
                func.sum(total_conv_expr()).label("total_conv"),
                func.sum(MarketingData.conversion_revenue).label("revenue"),
                func.sum(MarketingData.signup).label("signup"),
                func.sum(MarketingData.purchase).label("purchase"),
                func.sum(MarketingData.apply).label("apply"),
            )
            .filter(MarketingData.company_id == self.company_id, in_month(year, month))
            .one()
        )
        if r.impressions is None and r.clicks is None and r.cost is None:
            return None
        return {
            "impressions": int(r.impressions or 0),
            "clicks": int(r.clicks or 0),
            "cost": float(r.cost or 0),
            "conversions": float(r.total_conv or 0),  # 행마다 규칙 적용 후 합계
            "revenue": float(r.revenue or 0),
            "signup": float(r.signup or 0),
            "purchase": float(r.purchase or 0),
            "apply": float(r.apply or 0),
        }

    def get_media_totals(self, year: int, month: int) -> dict[str, dict]:
        """해당 연월의 매체별 합계 {campaign_type: get_period_totals 형태}. 없으면 빈 dict.

        엑셀 매체 시트의 '전년동월' 행을 채우는 데 쓴다 — 템플릿은 그 행을 외부
        통합문서에서 끌어오는데, 받는 사람에게 그 파일이 없어 빈칸이 되기 때문이다.
        """
        rows = (
            self.db.query(
                MarketingData.campaign_type,
                func.sum(MarketingData.impressions).label("impressions"),
                func.sum(MarketingData.clicks).label("clicks"),
                func.sum(MarketingData.cost).label("cost"),
                func.sum(total_conv_expr()).label("total_conv"),
                func.sum(MarketingData.conversion_revenue).label("revenue"),
                func.sum(MarketingData.signup).label("signup"),
                func.sum(MarketingData.purchase).label("purchase"),
                func.sum(MarketingData.apply).label("apply"),
            )
            .filter(MarketingData.company_id == self.company_id, in_month(year, month))
            .group_by(MarketingData.campaign_type)
            .all()
        )
        return {
            r.campaign_type: {
                "impressions": int(r.impressions or 0),
                "clicks": int(r.clicks or 0),
                "cost": float(r.cost or 0),
                "conversions": float(r.total_conv or 0),  # 행마다 규칙 적용 후 합계
                "revenue": float(r.revenue or 0),
                "signup": float(r.signup or 0),
                "purchase": float(r.purchase or 0),
                "apply": float(r.apply or 0),
            }
            for r in rows
        }

