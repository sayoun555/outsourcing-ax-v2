"""수집 실행의 방식(ADR-097).

mode: backfill(전부 쓸기를 끝냄) · backfill_partial(상한에 닿아 다음에 이어서) · new_only(새것만) ·
manual(사람이 --max로 정한 수). 예전 기록은 비어 있다. 비어 있으면 아직 전부 쓸기를 하지 않은 것으로
본다.

Revision ID: a1c5e9d3b7f2
Revises: f3a9c1e7b2d5
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a1c5e9d3b7f2"
down_revision: str | Sequence[str] | None = "f3a9c1e7b2d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("collect_runs", sa.Column("mode", sa.String(), nullable=True))


def downgrade() -> None:
    op.execute("ALTER TABLE collect_runs DROP COLUMN mode")
