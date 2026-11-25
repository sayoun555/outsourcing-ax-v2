"""감사 로그에 사람 행동을 한 사람(이메일)을 남긴다(ADR-085).

audit_log는 트리거가 UPDATE · DELETE를 막는 표라 batch(표 다시 만들기)로 바꾸지 않는다. SQLite의
ADD COLUMN은 표를 다시 만들지 않아 트리거가 그대로 남는다.

Revision ID: e7b2c4d6f8a1
Revises: d5a7c9e1f3b6
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e7b2c4d6f8a1"
down_revision: str | Sequence[str] | None = "d5a7c9e1f3b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("audit_log", sa.Column("user_email", sa.String(), nullable=True))


def downgrade() -> None:
    # SQLite 3.35+의 DROP COLUMN도 표를 다시 만들지 않아 트리거가 남는다(batch를 쓰지 않는다).
    op.execute("ALTER TABLE audit_log DROP COLUMN user_email")
