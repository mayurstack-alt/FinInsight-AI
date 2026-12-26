"""Persist comparable financial evidence and dashboard-ready analysis metadata."""

import sqlalchemy as sa
from alembic import op

revision = "phase7_analysis_completion"
down_revision = "phase6_extraction_summary"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "extracted_financials", sa.Column("normalized_value", sa.Numeric(36, 6))
    )
    op.add_column("financial_ratios", sa.Column("calculation", sa.JSON()))
    op.add_column("risk_flags", sa.Column("evidence", sa.JSON()))
    op.add_column("processing_jobs", sa.Column("analysis_snapshot", sa.JSON()))
    op.alter_column(
        "financial_ratios",
        "value",
        existing_type=sa.Numeric(20, 6),
        type_=sa.Numeric(48, 6),
    )


def downgrade() -> None:
    op.alter_column(
        "financial_ratios",
        "value",
        existing_type=sa.Numeric(48, 6),
        type_=sa.Numeric(20, 6),
    )
    op.drop_column("processing_jobs", "analysis_snapshot")
    op.drop_column("risk_flags", "evidence")
    op.drop_column("financial_ratios", "calculation")
    op.drop_column("extracted_financials", "normalized_value")
