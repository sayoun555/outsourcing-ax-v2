"""공고 상태 인덱스(ADR-098).

결재함 탭 · 처리할 공고 고르기 · 마감 확인이 모두 상태로 거른다. 공고가 쌓여도 표 전체를 훑지
않게 한다(5만 건에서 빈 탭이 170ms 걸렸다).

Revision ID: b2d6f0a4c8e1
Revises: a1c5e9d3b7f2
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b2d6f0a4c8e1"
down_revision: str | Sequence[str] | None = "a1c5e9d3b7f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_jobs_status", "jobs", ["status"])


def downgrade() -> None:
    op.drop_index("ix_jobs_status", table_name="jobs")
