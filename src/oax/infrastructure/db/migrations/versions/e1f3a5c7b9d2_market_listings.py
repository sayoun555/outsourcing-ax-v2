"""시장 공고 원장(market_listings, ADR-153). 목록에서 본 공고를 거른 것까지 공고마다 한 행으로 둔다.

표를 만들고, 이미 가져온 공고(`jobs.source_meta`가 있는 공고)를 옮긴다. 옮기지 않으면 배포 직후
대시보드가 0건이 되고, 다음 수집까지 지난 자료가 보이지 않는다. 거른 공고의 옛 기록은 건수뿐이라
(`collect_runs.skipped`) 옮길 수 없다. 되돌리기는 표만 지운다(원본 `jobs`는 그대로다).

Revision ID: e1f3a5c7b9d2
Revises: a7d3f5b9c1e2
Create Date: 2026-12-02 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e1f3a5c7b9d2"
down_revision: str | Sequence[str] | None = "a7d3f5b9c1e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "market_listings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("site", sa.String(), nullable=False),
        sa.Column("external_id", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=True),
        sa.Column("category", sa.String(), nullable=True),
        sa.Column("price_text", sa.String(), nullable=True),
        sa.Column("period_text", sa.String(), nullable=True),
        sa.Column("skills", sa.JSON(), nullable=False),
        sa.Column("location", sa.String(), nullable=True),
        sa.Column("final_applicants", sa.Integer(), nullable=True),
        sa.Column("skip_reason", sa.String(), nullable=True),
        sa.Column("posted_on", sa.Date(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_market_listings")),
        sa.UniqueConstraint(
            "site", "external_id", name=op.f("uq_market_listings_site_external_id")
        ),
    )
    # 이미 가져온 공고를 옮긴다. 값이 빈 글("")이면 NULL로 둔다(대시보드가 "미기재"로 센다).
    op.execute(
        """
        INSERT INTO market_listings (
            site, external_id, title, category, price_text, period_text, skills,
            first_seen_at, last_seen_at
        )
        SELECT
            site,
            external_id,
            title,
            NULLIF(TRIM(json_extract(source_meta, '$.category')), ''),
            NULLIF(TRIM(json_extract(source_meta, '$.price_text')), ''),
            NULLIF(TRIM(json_extract(source_meta, '$.period_text')), ''),
            CASE
                WHEN json_type(source_meta, '$.skills') = 'array'
                THEN json_extract(source_meta, '$.skills')
                ELSE '[]'
            END,
            created_at,
            created_at
        FROM jobs
        WHERE source_meta IS NOT NULL
        """
    )


def downgrade() -> None:
    op.drop_table("market_listings")
