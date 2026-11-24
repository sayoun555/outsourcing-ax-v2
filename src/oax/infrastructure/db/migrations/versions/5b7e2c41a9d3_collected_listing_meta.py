"""수집 공고 열: 제목 · 마감일 · 사이트에서 읽은 나머지 값(collect-wishket, ADR-043)

세 열 모두 비어 있을 수 있어 SQLite ALTER TABLE ADD COLUMN으로 더한다(표를 다시 만들지 않는다).
이미 있는 공고(손으로 등록한 것)는 세 열이 비어 있다.

Revision ID: 5b7e2c41a9d3
Revises: db42de3e88d6
Create Date: 2026-11-24 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "5b7e2c41a9d3"
down_revision: str | Sequence[str] | None = "db42de3e88d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("title", sa.String(), nullable=True))
    op.add_column("jobs", sa.Column("deadline", sa.Date(), nullable=True))
    op.add_column("jobs", sa.Column("source_meta", sa.JSON(none_as_null=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("jobs") as batch_op:
        batch_op.drop_column("source_meta")
        batch_op.drop_column("deadline")
        batch_op.drop_column("title")
