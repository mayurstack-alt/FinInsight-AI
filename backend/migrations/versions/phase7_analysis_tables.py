"""phase7 financial analysis tables

Creates extracted_financials, financial_ratios, financial_health_scores, and risk_flags.
Applies RLS and default deny for Supabase Data API roles.

Revision ID: phase7_analysis_tables
Revises: add_updated_at_triggers
Create Date: 2026-11-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "phase7_analysis_tables"
down_revision: str | None = "add_updated_at_triggers"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "extracted_financials",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("report_id", sa.Uuid(), nullable=False),
        sa.Column("statement_type", sa.String(length=64), nullable=False),
        sa.Column("scope", sa.String(length=32), nullable=False),
        sa.Column("metric_id", sa.String(length=128), nullable=False),
        sa.Column("metric_label", sa.Text(), nullable=False),
        sa.Column("value", sa.Numeric(precision=25, scale=6), nullable=True),
        sa.Column(
            "value_unavailable",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("reporting_period", sa.String(length=64), nullable=True),
        sa.Column("period_label", sa.Text(), nullable=True),
        sa.Column("currency", sa.String(length=8), nullable=True),
        sa.Column("unit_scale", sa.String(length=32), nullable=True),
        sa.Column("source_page", sa.Integer(), nullable=False),
        sa.Column("printed_page_number", sa.String(length=32), nullable=True),
        sa.Column("source_table_ref", sa.String(length=128), nullable=False),
        sa.Column("statement_id", sa.String(length=128), nullable=True),
        sa.Column("extraction_method", sa.String(length=32), nullable=False),
        sa.Column("validation_status", sa.String(length=32), nullable=False),
        sa.Column("confidence", sa.Numeric(precision=5, scale=4), nullable=True),
        sa.Column("warnings", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "value IS NULL OR value != 'NaN'",
            name=op.f("ck_extracted_financials_ef_value_not_nan"),
        ),
        sa.CheckConstraint(
            "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)",
            name=op.f("ck_extracted_financials_ef_confidence_range"),
        ),
        sa.CheckConstraint(
            "validation_status IN ('valid', 'warning', 'invalid', 'missing')",
            name=op.f("ck_extracted_financials_ef_validation_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["report_id"],
            ["reports.id"],
            name=op.f("fk_extracted_financials_report_id_reports"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_extracted_financials")),
    )
    op.create_index(
        "ix_ef_report_metric",
        "extracted_financials",
        ["report_id", "metric_id"],
        unique=False,
    )
    op.create_index(
        "ix_ef_report_period",
        "extracted_financials",
        ["report_id", "reporting_period"],
        unique=False,
    )
    op.create_index(
        "ix_ef_report_scope_stmt",
        "extracted_financials",
        ["report_id", "scope", "statement_type"],
        unique=False,
    )

    op.create_table(
        "financial_ratios",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("report_id", sa.Uuid(), nullable=False),
        sa.Column("scope", sa.String(length=32), nullable=False),
        sa.Column("ratio_id", sa.String(length=64), nullable=False),
        sa.Column("category", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("value", sa.Numeric(precision=20, scale=6), nullable=True),
        sa.Column("unit", sa.String(length=32), nullable=True),
        sa.Column("reporting_period", sa.String(length=64), nullable=False),
        sa.Column("numerator_ids", sa.Text(), nullable=False),
        sa.Column("denominator_ids", sa.Text(), nullable=False),
        sa.Column(
            "missing_inputs",
            sa.Text(),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column(
            "is_meaningful",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "ratio_id IN ("
            "'gross_profit_margin','net_profit_margin','operating_profit_margin',"
            "'return_on_equity','return_on_assets','ebitda_margin',"
            "'current_ratio','quick_ratio','cash_ratio',"
            "'debt_to_equity','interest_coverage','debt_to_assets',"
            "'asset_turnover','receivable_days',"
            "'ocf_to_net_income','free_cash_flow','capex_intensity',"
            "'revenue_growth','net_income_growth','ocf_growth'"
            ")",
            name=op.f("ck_financial_ratios_fr_ratio_id_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["report_id"],
            ["reports.id"],
            name=op.f("fk_financial_ratios_report_id_reports"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_financial_ratios")),
        sa.UniqueConstraint(
            "report_id",
            "scope",
            "ratio_id",
            "reporting_period",
            name="uq_financial_ratios_report_scope_ratio_period",
        ),
    )
    op.create_index(
        "ix_fr_report_scope", "financial_ratios", ["report_id", "scope"], unique=False
    )
    op.create_index(
        "ix_fr_report_category",
        "financial_ratios",
        ["report_id", "category"],
        unique=False,
    )

    op.create_table(
        "financial_health_scores",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("report_id", sa.Uuid(), nullable=False),
        sa.Column("scope", sa.String(length=32), nullable=False),
        sa.Column("reporting_period", sa.String(length=64), nullable=False),
        sa.Column("overall_score", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("grade", sa.String(length=16), nullable=False),
        sa.Column("profitability_score", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("liquidity_score", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("leverage_score", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("cash_flow_quality_score", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("growth_score", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column(
            "profitability_weight",
            sa.Numeric(precision=4, scale=2),
            server_default=sa.text("0.30"),
            nullable=False,
        ),
        sa.Column(
            "liquidity_weight",
            sa.Numeric(precision=4, scale=2),
            server_default=sa.text("0.20"),
            nullable=False,
        ),
        sa.Column(
            "leverage_weight",
            sa.Numeric(precision=4, scale=2),
            server_default=sa.text("0.25"),
            nullable=False,
        ),
        sa.Column(
            "cash_flow_quality_weight",
            sa.Numeric(precision=4, scale=2),
            server_default=sa.text("0.15"),
            nullable=False,
        ),
        sa.Column(
            "growth_weight",
            sa.Numeric(precision=4, scale=2),
            server_default=sa.text("0.10"),
            nullable=False,
        ),
        sa.Column(
            "score_inputs",
            sa.Text(),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "computed_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "overall_score >= 0 AND overall_score <= 100",
            name=op.f("ck_financial_health_scores_fhs_overall_score_range"),
        ),
        sa.CheckConstraint(
            "grade IN ('Strong', 'Stable', 'Watch', 'High Risk')",
            name=op.f("ck_financial_health_scores_fhs_grade_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["report_id"],
            ["reports.id"],
            name=op.f("fk_financial_health_scores_report_id_reports"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_financial_health_scores")),
        sa.UniqueConstraint(
            "report_id", "scope", name="uq_financial_health_scores_report_scope"
        ),
    )

    op.create_table(
        "risk_flags",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("report_id", sa.Uuid(), nullable=False),
        sa.Column("scope", sa.String(length=32), nullable=False),
        sa.Column("reporting_period", sa.String(length=64), nullable=False),
        sa.Column("rule_id", sa.String(length=64), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("metric_ids", sa.Text(), nullable=False),
        sa.Column(
            "metric_values",
            sa.Text(),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "severity IN ('Low', 'Medium', 'High')",
            name=op.f("ck_risk_flags_rf_severity_valid"),
        ),
        sa.CheckConstraint(
            "rule_id IN ("
            "'negative_net_profit','declining_operating_margin',"
            "'current_ratio_below_1','debt_stress',"
            "'earnings_quality_concern','collection_risk',"
            "'revenue_decline'"
            ")",
            name=op.f("ck_risk_flags_rf_rule_id_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["report_id"],
            ["reports.id"],
            name=op.f("fk_risk_flags_report_id_reports"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_risk_flags")),
        sa.UniqueConstraint(
            "report_id",
            "scope",
            "rule_id",
            "reporting_period",
            name="uq_risk_flags_report_scope_rule_period",
        ),
    )

    # Enable RLS and revoke public access for all 4 Phase 7 tables
    op.execute("ALTER TABLE public.extracted_financials ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON TABLE public.extracted_financials FROM anon, authenticated")

    op.execute("ALTER TABLE public.financial_ratios ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON TABLE public.financial_ratios FROM anon, authenticated")

    op.execute("ALTER TABLE public.financial_health_scores ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON TABLE public.financial_health_scores FROM anon, authenticated")

    op.execute("ALTER TABLE public.risk_flags ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON TABLE public.risk_flags FROM anon, authenticated")


def downgrade() -> None:
    op.drop_table("risk_flags")
    op.drop_table("financial_health_scores")
    op.drop_index("ix_fr_report_category", table_name="financial_ratios")
    op.drop_index("ix_fr_report_scope", table_name="financial_ratios")
    op.drop_table("financial_ratios")
    op.drop_index("ix_ef_report_scope_stmt", table_name="extracted_financials")
    op.drop_index("ix_ef_report_period", table_name="extracted_financials")
    op.drop_index("ix_ef_report_metric", table_name="extracted_financials")
    op.drop_table("extracted_financials")
