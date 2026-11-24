"""제안서 행의 커스텀 질문 답변 열(custom_answers, ADR-048)

비어 있을 수 있는 JSON 열이라 ALTER TABLE ADD COLUMN으로 더한다.

Revision ID: 2e6f0a7c84d1
Revises: 8c1d5e93b047
Create Date: 2026-11-24 15:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "2e6f0a7c84d1"
down_revision: str | Sequence[str] | None = "8c1d5e93b047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "proposals", sa.Column("custom_answers", sa.JSON(none_as_null=True), nullable=True)
    )


def downgrade() -> None:
    with op.batch_alter_table("proposals") as batch_op:
        batch_op.drop_column("custom_answers")
