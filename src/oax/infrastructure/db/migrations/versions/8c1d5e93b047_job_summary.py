"""공고 요약 열(summary, ADR-045)

비어 있을 수 있는 글 열이라 ALTER TABLE ADD COLUMN으로 더한다.

Revision ID: 8c1d5e93b047
Revises: 5b7e2c41a9d3
Create Date: 2026-11-24 14:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "8c1d5e93b047"
down_revision: str | Sequence[str] | None = "5b7e2c41a9d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("summary", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("jobs") as batch_op:
        batch_op.drop_column("summary")
