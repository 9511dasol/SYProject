"""marketing_data 에 (기업, 날짜, 매체) 유일 제약 추가

Revision ID: 0021_marketing_unique_key
Revises: 0020_watch_tolerance_mode
Create Date: 2026-12-17

마케팅 실적은 기업·날짜·매체당 한 행이어야 한다(모든 저장이 그 단위로 덮어쓴다). 그런데
저장이 "읽기 → 삭제 → 삽입"을 여러 트랜잭션으로 나눠 하고, 일부 경로는 잠금 없이 돌아서
같은 기업의 저장 둘이 겹치면 같은 날짜·매체 행이 두 개 생길 수 있었다 — 모든 합계가
그 행들을 더하므로 대시보드·리포트 숫자가 부풀려진다. 코드에서는 기업별 쓰기 잠금으로
겹침을 막고, 여기서 DB 가 마지막으로 막는다.

이미 중복된 행이 있으면 제약을 걸기 전에 정리한다 — 단, 추측하지 않는다:
- 값까지 완전히 같은 사본(겹친 저장이 같은 데이터를 두 번 넣은 것)은 가장 나중 행(id 최대)만
  남긴다. 화면은 사본을 더해 두 배로 보여 주고 있었으니 이것이 바로잡는 것이다. 지운 행은
  marketing_data_dedupe_backup 에 남긴다.
- 값이 서로 다른 중복(매체 CSV 와 전환 CSV 가 겹쳐 반쪽씩 들어간 행 등)은 더해야 맞는지 하나만
  맞는지 알 수 없다. 이런 키가 하나라도 있으면 아무것도 바꾸지 않고 실패한다 — 트랜잭션이라
  되돌려지고 배포가 멈춘다. 출력된 키를 확인해 직접 정리한 뒤 다시 배포한다.
  (2026-12-17 로컬 env 가 가리키는 DB 확인 결과 7,867행 중 중복 0건 — 운영 DB 는 배포 로그로 확인)

PostgreSQL 에서는 정리 전에 테이블을 잠근다(ACCESS EXCLUSIVE, 30초 대기 한도) — 배포 중에는 옛 서버가 아직 요청을 받고
있어서, 정리와 제약 추가 사이에 새 중복이 끼어들면 제약 추가가 실패한다. 잠금은 이 마이그레이션
트랜잭션이 끝나면 풀린다(그동안 옛 서버의 저장은 기다린다).
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0021_marketing_unique_key"
down_revision: Union[str, None] = "0020_watch_tolerance_mode"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "marketing_data"
_NAME = "uq_marketing_company_date_media"
_BACKUP = "marketing_data_dedupe_backup"
_KEY = ("company_id", "report_date", "campaign_type")
_VALUE_COLUMNS = (
    "impressions", "clicks", "cost", "conversions",
    "conversion_revenue", "signup", "purchase", "apply",
)  # fmt: skip

_GROUP_BY = f"GROUP BY {', '.join(_KEY)} HAVING COUNT(*) > 1"


def _has_constraint(inspector) -> bool:
    uniques = {c["name"] for c in inspector.get_unique_constraints(_TABLE)}
    indexes = {i["name"] for i in inspector.get_indexes(_TABLE) if i.get("unique")}
    return _NAME in uniques or _NAME in indexes


def _count(bind, sql: str) -> int:
    return int(bind.execute(sa.text(f"SELECT COUNT(*) FROM ({sql}) d")).scalar() or 0)


# 값이 서로 다른 중복 — NULL 과 값이 섞인 것도 다르다고 본다(COUNT(DISTINCT) 는 NULL 을 빼므로 안 씀)
_DIFFERS = " OR ".join(
    f"MIN({c}) <> MAX({c}) OR (COUNT({c}) > 0 AND COUNT({c}) < COUNT(*))"
    for c in _VALUE_COLUMNS
)
_DIFFERING_KEYS = f"SELECT {', '.join(_KEY)} FROM {_TABLE} {_GROUP_BY} AND ({_DIFFERS})"
# 같은 키의 더 나중 행이 있는 행 = 지울 사본. 키 인덱스(ix_marketing_company_date)를 타고, 중복이
# 아닌 행은 바로 걸러진다(NOT IN 전체 목록 비교를 피함)
_OLDER_COPY = (
    f"EXISTS (SELECT 1 FROM {_TABLE} n WHERE "
    + " AND ".join(f"n.{k} = {_TABLE}.{k}" for k in _KEY)
    + f" AND n.id > {_TABLE}.id)"
)


class DifferingDuplicatesError(RuntimeError):
    pass


def _drop_identical_copies(bind, inspector) -> int:
    """값이 같은 사본만 정리한다. 정리한 키 수. 값이 다른 중복이 있으면 DifferingDuplicatesError."""
    groups = _count(bind, f"SELECT {', '.join(_KEY)} FROM {_TABLE} {_GROUP_BY}")
    if not groups:
        return 0

    differing = bind.execute(sa.text(_DIFFERING_KEYS + " LIMIT 20")).fetchall()
    if differing:
        total = _count(bind, _DIFFERING_KEYS)
        sample = ", ".join(f"(기업 {c}, {d}, {m})" for c, d, m in differing)
        raise DifferingDuplicatesError(
            f"[0021] marketing_data 에 값이 서로 다른 같은 날짜·매체 행이 {total}개 키에 있습니다 — "
            f"합칠지 하나만 남길지 자동으로 정할 수 없어 중단합니다. 예: {sample}"
        )

    if _BACKUP in inspector.get_table_names():
        bind.execute(
            sa.text(f"INSERT INTO {_BACKUP} SELECT * FROM {_TABLE} WHERE {_OLDER_COPY}")
        )
    else:
        bind.execute(
            sa.text(
                f"CREATE TABLE {_BACKUP} AS SELECT * FROM {_TABLE} WHERE {_OLDER_COPY}"
            )
        )
    bind.execute(sa.text(f"DELETE FROM {_TABLE} WHERE {_OLDER_COPY}"))
    return groups


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    # 0001_baseline 이 "현재 모델 전체"를 create_all 하므로 신규 DB에는 이미 있을 수 있다.
    if _TABLE not in inspector.get_table_names() or _has_constraint(inspector):
        return
    if bind.dialect.name == "postgresql":
        # 제약 추가(ALTER)가 어차피 ACCESS EXCLUSIVE 를 잡는다 — 처음부터 그 모드로 잡아야 중간에
        # 잠금을 올리다 옛 서버의 "읽고 → 지우는" 트랜잭션과 서로 기다리는(교착) 일이 없다.
        # 오래 걸리는 읽기 뒤에서 하염없이 줄 서지 않게 30초를 넘기면 실패(배포 중단, 다시 하면 된다).
        op.execute("SET LOCAL lock_timeout = '30s'")
        op.execute(f"LOCK TABLE {_TABLE} IN ACCESS EXCLUSIVE MODE")
    groups = _drop_identical_copies(bind, inspector)
    if groups:
        print(
            f"[0021] marketing_data 에서 값이 같은 사본이 있던 키 {groups}개를 한 행으로 정리했습니다"
            f" — 지운 행은 {_BACKUP} 에 있습니다."
        )
    with op.batch_alter_table(_TABLE) as batch:
        batch.create_unique_constraint(_NAME, list(_KEY))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if _TABLE in inspector.get_table_names() and _has_constraint(inspector):
        with op.batch_alter_table(_TABLE) as batch:
            batch.drop_constraint(_NAME, type_="unique")
