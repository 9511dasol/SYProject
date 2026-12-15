"""keyword_watch 에 허용 오차 방식(tolerance_mode) 컬럼 추가

Revision ID: 0020_watch_tolerance_mode
Revises: 0019_snapshot_performance
Create Date: 2026-12-15

순위 알림 허용 오차 자동화(기능 B · B7). "manual"(기존 tolerance 그대로)·"auto"(최근 30건
순위의 평소 변동폭으로 자동 산정). 기존 감시는 전부 "manual" — 동작이 지금과 완전히 같다
(기획 4-6 수용 기준: 자동 모드를 켜지 않은 감시는 지금과 같게 동작).
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0020_watch_tolerance_mode"
down_revision: Union[str, None] = "0019_snapshot_performance"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "keyword_watch"
_COLUMN = "tolerance_mode"


def _column_names(bind) -> set[str]:
    inspector = sa.inspect(bind)
    if _TABLE not in inspector.get_table_names():
        return set()
    return {c["name"] for c in inspector.get_columns(_TABLE)}


def upgrade() -> None:
    # 0001_baseline 이 "현재 모델 전체"를 create_all 하므로 신규 DB에는 이미 있을 수 있다.
    existing = _column_names(op.get_bind())
    if not existing or _COLUMN in existing:
        return
    op.add_column(
        _TABLE,
        sa.Column(_COLUMN, sa.String(10), nullable=False, server_default="manual"),
    )


def downgrade() -> None:
    if _COLUMN in _column_names(op.get_bind()):
        op.drop_column(_TABLE, _COLUMN)
