"""Allow existing v1 score rows to coexist with v2 scores."""

import sqlalchemy as sa
from alembic import op

revision = "phase73_score_version"
down_revision = "phase71_input_resolution"
branch_labels = None
depends_on = None


def upgrade():
    table = "financial_health_scores"
    op.add_column(
        table,
        sa.Column(
            "methodology_version",
            sa.String(32),
            nullable=False,
            server_default="it_services_v1",
        ),
    )
    op.create_unique_constraint(
        "uq_financial_health_scores_report_scope_version",
        table,
        ["report_id", "scope", "methodology_version"],
    )
    op.drop_constraint("uq_financial_health_scores_report_scope", table, type_="unique")


def downgrade():
    table = "financial_health_scores"
    # A database with both versions fails this constraint rather than discarding scores.
    op.create_unique_constraint(
        "uq_financial_health_scores_report_scope", table, ["report_id", "scope"]
    )
    op.drop_constraint(
        "uq_financial_health_scores_report_scope_version", table, type_="unique"
    )
    op.drop_column(table, "methodology_version")
