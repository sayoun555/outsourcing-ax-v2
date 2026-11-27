"""상단 알림을 사람마다 어디까지 읽었나(ADR-110). 표를 더하기만 한다(옛 코드는 이 표를 모른다).

Revision ID: a7d3f5b9c1e2
Revises: c9e4a2d7f1b3
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7d3f5b9c1e2"
down_revision: str | Sequence[str] | None = "c9e4a2d7f1b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "notification_reads",
        sa.Column("reader", sa.String(), primary_key=True),
        sa.Column("last_seen_id", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("notification_reads")
