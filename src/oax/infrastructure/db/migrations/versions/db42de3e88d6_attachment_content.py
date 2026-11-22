"""첨부 원본 열: 등록한 첨부 파일을 DB에 그대로 둔다(intake, ADR-023)

SQLite는 기본값 없는 NOT NULL 열을 ALTER로 더할 수 없어 표를 다시 만든다(batch). 이 이관 전에는
첨부를 저장하는 기능이 없었으므로 옮길 첨부 행이 없다.

Revision ID: db42de3e88d6
Revises: 1f8c619f2258
Create Date: 2026-11-22 15:47:07.839309
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "db42de3e88d6"
down_revision: str | Sequence[str] | None = "1f8c619f2258"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("attachments") as batch_op:
        batch_op.add_column(sa.Column("content", sa.LargeBinary(), nullable=False))


def downgrade() -> None:
    with op.batch_alter_table("attachments") as batch_op:
        batch_op.drop_column("content")
