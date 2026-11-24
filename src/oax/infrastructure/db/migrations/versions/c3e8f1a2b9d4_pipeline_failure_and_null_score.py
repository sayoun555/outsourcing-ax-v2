"""파이프라인: 공고 실패 기록 열 셋, 적합도 점수 없음 허용(ADR-053)

실패 기록 열은 비어 있을 수 있어 ALTER TABLE ADD COLUMN으로 더한다. fit_results.score의 NOT NULL을
푸는 것은 SQLite가 ALTER로 못 해서 표를 다시 만든다(batch). 이 이관 전에 저장된 점수는 모두 값이
있어 그대로 옮겨진다.

Revision ID: c3e8f1a2b9d4
Revises: 7a3b9d0e5c62
Create Date: 2026-11-24 19:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c3e8f1a2b9d4"
down_revision: str | Sequence[str] | None = "7a3b9d0e5c62"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("failure_stage", sa.String(), nullable=True))
    op.add_column("jobs", sa.Column("failure_attempts", sa.Integer(), nullable=True))
    op.add_column("jobs", sa.Column("failure_reason", sa.String(), nullable=True))
    with op.batch_alter_table("fit_results") as batch_op:
        batch_op.alter_column("score", existing_type=sa.Float(), nullable=True)


def downgrade() -> None:
    # 점수 없는 적합도(맞춰 볼 요구 없음)가 있으면 NOT NULL로 되돌릴 수 없다. 스키마를 건드리기 전에
    # 이유를 들어 멈춘다(ADR-073).
    if op.get_bind().exec_driver_sql("SELECT 1 FROM fit_results WHERE score IS NULL").first():
        raise RuntimeError("점수가 없는 적합도 결과가 있어 score NOT NULL로 되돌릴 수 없다")
    with op.batch_alter_table("fit_results") as batch_op:
        batch_op.alter_column("score", existing_type=sa.Float(), nullable=False)
    with op.batch_alter_table("jobs") as batch_op:
        batch_op.drop_column("failure_reason")
        batch_op.drop_column("failure_attempts")
        batch_op.drop_column("failure_stage")
