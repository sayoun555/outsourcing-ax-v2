"""공고 숨김 · 정리 시각(ADR-086).

hidden_at: 사람이 결재 화면에서 숨긴 시각. 숨긴 공고는 목록 · 처리 · 마감 확인에서 빠진다.
purged_at: 오래된 공고의 본문 · 첨부 원본을 지운 시각. 행과 결재 기록은 남는다.

jobs는 트리거가 없는 표라 ADD COLUMN으로 더한다(표를 다시 만들지 않는다).

Revision ID: f3a9c1e7b2d5
Revises: e7b2c4d6f8a1
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f3a9c1e7b2d5"
down_revision: str | Sequence[str] | None = "e7b2c4d6f8a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("hidden_at", sa.DateTime(), nullable=True))
    op.add_column("jobs", sa.Column("purged_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.execute("ALTER TABLE jobs DROP COLUMN purged_at")
    op.execute("ALTER TABLE jobs DROP COLUMN hidden_at")
