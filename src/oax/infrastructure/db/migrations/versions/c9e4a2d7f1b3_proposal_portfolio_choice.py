"""제안서 행의 AI 포트폴리오 선택 열(portfolio_choice, ADR-101)

비어 있을 수 있는 JSON 열이라 ALTER TABLE ADD COLUMN으로 더한다. proposals는 applications가
가리키는 표라 batch(표 다시 만들기)를 쓰지 않는다. SQLite 3.35+의 DROP COLUMN도 표를 다시 만들지
않는다.

Revision ID: c9e4a2d7f1b3
Revises: b2d6f0a4c8e1
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c9e4a2d7f1b3"
down_revision: str | Sequence[str] | None = "b2d6f0a4c8e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "proposals", sa.Column("portfolio_choice", sa.JSON(none_as_null=True), nullable=True)
    )


def downgrade() -> None:
    op.execute("ALTER TABLE proposals DROP COLUMN portfolio_choice")
