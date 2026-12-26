"""Record the extraction outcome independently of technical job status."""

import sqlalchemy as sa
from alembic import op

revision = "phase6_extraction_summary"
down_revision = "phase5_processing_dispatch"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("processing_jobs", sa.Column("extraction_summary", sa.Text()))


def downgrade() -> None:
    op.drop_column("processing_jobs", "extraction_summary")
