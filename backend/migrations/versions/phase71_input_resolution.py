"""Preserve disclosure and accounting basis alongside extracted evidence."""

import sqlalchemy as sa
from alembic import op

revision = "phase71_input_resolution"
down_revision = "phase7_analysis_completion"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "extracted_financials", sa.Column("resolution", sa.JSON(), nullable=True)
    )


def downgrade():
    op.drop_column("extracted_financials", "resolution")
