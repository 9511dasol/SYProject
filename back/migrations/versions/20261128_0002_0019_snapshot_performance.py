"""keyword_rank_snapshot 에 성과 지표(광고비·전환수·전환매출액) 컬럼 추가

Revision ID: 0019_snapshot_performance
Revises: 0018_image_edit_thread_id
Create Date: 2026-11-28

순위 × 매출 연동 — 순위가 떨어진 키워드가 "얼마짜리"인지 알 수 있도록, 순위와
같은 날짜 단위로 성과를 함께 쌓는다. 전부 nullable 이다: 기존 행과 비용·전환
컬럼이 없는 보고서는 값이 "없음"이지 0 이 아니다.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0019_snapshot_performance"
down_revision: Union[str, None] = "0018_image_edit_thread_id"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "keyword_rank_snapshot"
_COLUMNS = (
    ("cost", sa.BigInteger()),
    ("conversions", sa.Float()),
    ("conv_amount", sa.BigInteger()),
)


def _column_names(bind) -> set[str]:
    inspector = sa.inspect(bind)
    if _TABLE not in inspector.get_table_names():
        return set()
    return {c["name"] for c in inspector.get_columns(_TABLE)}


def upgrade() -> None:
    # 0001_baseline 이 "현재 모델 전체"를 create_all 하므로 신규 DB에는 이미 있을 수 있다.
    existing = _column_names(op.get_bind())
    if not existing:
        return
    for name, column_type in _COLUMNS:
        if name not in existing:
            op.add_column(_TABLE, sa.Column(name, column_type, nullable=True))


def downgrade() -> None:
    existing = _column_names(op.get_bind())
    for name, _ in reversed(_COLUMNS):
        if name in existing:
            op.drop_column(_TABLE, name)
