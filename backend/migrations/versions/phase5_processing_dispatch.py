"""Track broker publication and enforce a single active report attempt.

Revision ID: phase5_processing_dispatch
Revises: phase7_analysis_tables
"""

import sqlalchemy as sa
from alembic import op

revision = "phase5_processing_dispatch"
down_revision = "phase7_analysis_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "processing_jobs", sa.Column("published_at", sa.DateTime(timezone=True))
    )
    op.add_column(
        "processing_jobs",
        sa.Column("automatic_retry_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        op.f("ck_processing_jobs_automatic_retry_count_nonnegative"),
        "processing_jobs",
        "automatic_retry_count >= 0",
    )
    op.create_index(
        "uq_processing_jobs_active_report",
        "processing_jobs",
        ["report_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )


def downgrade() -> None:
    op.drop_index("uq_processing_jobs_active_report", table_name="processing_jobs")
    op.drop_constraint(
        op.f("ck_processing_jobs_automatic_retry_count_nonnegative"),
        "processing_jobs",
        type_="check",
    )
    op.drop_column("processing_jobs", "automatic_retry_count")
    op.drop_column("processing_jobs", "published_at")
