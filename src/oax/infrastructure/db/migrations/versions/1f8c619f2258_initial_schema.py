"""첫 스키마: 표 7개(설계 D10)와 감사 로그를 추가만 되게 막는 트리거

Revision ID: 1f8c619f2258
Revises:
Create Date: 2026-11-22 14:16:13.225760
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "1f8c619f2258"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JOB_CHILD_TABLES = ("attachments", "requirements", "fit_results", "proposals", "audit_log")

# (트리거 이름, 언제, 막는 동작). REPLACE는 기존 행을 지우고 새로 넣는데, 이때 지우는 동작은
# DELETE 트리거를 부르지 않는다(recursive_triggers가 꺼져 있으면). 그래서 같은 id 삽입을
# 따로 막는다.
AUDIT_LOG_GUARDS = (
    ("audit_log_no_update", "BEFORE UPDATE ON audit_log", "UPDATE"),
    ("audit_log_no_delete", "BEFORE DELETE ON audit_log", "DELETE"),
    (
        "audit_log_no_replace",
        "BEFORE INSERT ON audit_log WHEN EXISTS (SELECT 1 FROM audit_log WHERE id = NEW.id)",
        "REPLACE",
    ),
)


def created_at_column() -> sa.Column:
    return sa.Column(
        "created_at",
        sa.DateTime(),
        server_default=sa.text("(CURRENT_TIMESTAMP)"),
        nullable=False,
    )


def job_reference_columns(table_name: str) -> tuple[sa.Column, sa.ForeignKeyConstraint]:
    return (
        sa.Column("job_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], name=op.f(f"fk_{table_name}_job_id_jobs")),
    )


def upgrade() -> None:
    op.create_table(
        "jobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("site", sa.String(), nullable=False),
        sa.Column("external_id", sa.String(), nullable=False),
        sa.Column("url", sa.String(), nullable=True),
        sa.Column("body", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        created_at_column(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_jobs")),
        sa.UniqueConstraint("site", "external_id", name=op.f("uq_jobs_site_external_id")),
    )
    op.create_table(
        "attachments",
        sa.Column("id", sa.Integer(), nullable=False),
        *job_reference_columns("attachments"),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("extracted_segments", sa.JSON(), nullable=True),
        sa.Column("extraction_error", sa.String(), nullable=True),
        created_at_column(),
        sa.CheckConstraint(
            "extracted_segments IS NULL OR extraction_error IS NULL",
            name=op.f("ck_attachments_single_extraction_outcome"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_attachments")),
    )
    op.create_table(
        "requirements",
        sa.Column("id", sa.Integer(), nullable=False),
        *job_reference_columns("requirements"),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("value", sa.String(), nullable=False),
        sa.Column("evidence_quote", sa.String(), nullable=False),
        sa.Column("evidence_location", sa.JSON(), nullable=False),
        created_at_column(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_requirements")),
    )
    op.create_table(
        "fit_results",
        sa.Column("id", sa.Integer(), nullable=False),
        *job_reference_columns("fit_results"),
        sa.Column("method", sa.String(), nullable=False),
        sa.Column("score", sa.Double(), nullable=False),
        sa.Column("evidence_paths", sa.JSON(), nullable=True),
        created_at_column(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fit_results")),
    )
    op.create_table(
        "proposals",
        sa.Column("id", sa.Integer(), nullable=False),
        *job_reference_columns("proposals"),
        sa.Column("sentences", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        created_at_column(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_proposals")),
    )
    op.create_table(
        "audit_log",
        sa.Column("id", sa.Integer(), nullable=False),
        *job_reference_columns("audit_log"),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("from_status", sa.String(), nullable=True),
        sa.Column("to_status", sa.String(), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=True),
        created_at_column(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_log")),
    )
    op.create_table(
        "llm_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("purpose", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("estimated_cost_usd", sa.Double(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("is_successful", sa.Boolean(), nullable=False),
        created_at_column(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_runs")),
    )
    for table_name in JOB_CHILD_TABLES:
        op.create_index(op.f(f"ix_{table_name}_job_id"), table_name, ["job_id"])
    for trigger_name, timing, blocked_operation in AUDIT_LOG_GUARDS:
        op.execute(
            f"CREATE TRIGGER {trigger_name} {timing} BEGIN "
            f"SELECT RAISE(ABORT, '감사 로그는 추가만 된다({blocked_operation} 금지)'); END"
        )


def downgrade() -> None:
    # 표를 지우면 그 표의 색인과 트리거도 함께 지워진다.
    op.drop_table("llm_runs")
    for table_name in reversed(JOB_CHILD_TABLES):
        op.drop_table(table_name)
    op.drop_table("jobs")
