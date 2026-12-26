"""Add attempt-scoped linkage, finite numeric guards, and aligned defaults/checks.

Revision ID: phase8_hardening
Revises: phase73_score_version
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "phase8_hardening"
down_revision: str | None = "phase73_score_version"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Add nullable processing_job_id FK + index to all 4 analysis tables.
    for table, ix_name in (
        ("extracted_financials", "ix_ef_processing_job"),
        ("financial_ratios", "ix_fr_processing_job"),
        ("financial_health_scores", "ix_fhs_processing_job"),
        ("risk_flags", "ix_rf_processing_job"),
    ):
        op.add_column(table, sa.Column("processing_job_id", sa.Uuid(), nullable=True))
        op.create_foreign_key(
            op.f(f"fk_{table}_processing_job_id_processing_jobs"),
            table,
            "processing_jobs",
            ["processing_job_id"],
            ["id"],
            ondelete="SET NULL",
        )
        op.create_index(ix_name, table, ["processing_job_id"], unique=False)

    # 2. Replace non-attempt-scoped unique constraints with partial unique indexes
    # so reprocessing preserves historical relational rows without mixing attempts.
    op.drop_constraint(
        "uq_financial_ratios_report_scope_ratio_period",
        "financial_ratios",
        type_="unique",
    )
    op.create_index(
        "uq_financial_ratios_legacy_report_scope_ratio_period",
        "financial_ratios",
        ["report_id", "scope", "ratio_id", "reporting_period"],
        unique=True,
        postgresql_where=sa.text("processing_job_id IS NULL"),
    )
    op.create_index(
        "uq_financial_ratios_attempt_scope_ratio_period",
        "financial_ratios",
        ["processing_job_id", "scope", "ratio_id", "reporting_period"],
        unique=True,
        postgresql_where=sa.text("processing_job_id IS NOT NULL"),
    )

    op.drop_constraint(
        "uq_financial_health_scores_report_scope_version",
        "financial_health_scores",
        type_="unique",
    )
    op.create_index(
        "uq_financial_health_scores_legacy_report_scope_version",
        "financial_health_scores",
        ["report_id", "scope", "methodology_version"],
        unique=True,
        postgresql_where=sa.text("processing_job_id IS NULL"),
    )
    op.create_index(
        "uq_financial_health_scores_attempt_scope_version",
        "financial_health_scores",
        ["processing_job_id", "scope", "methodology_version"],
        unique=True,
        postgresql_where=sa.text("processing_job_id IS NOT NULL"),
    )

    op.drop_constraint(
        "uq_risk_flags_report_scope_rule_period",
        "risk_flags",
        type_="unique",
    )
    op.create_index(
        "uq_risk_flags_legacy_report_scope_rule_period",
        "risk_flags",
        ["report_id", "scope", "rule_id", "reporting_period"],
        unique=True,
        postgresql_where=sa.text("processing_job_id IS NULL"),
    )
    op.create_index(
        "uq_risk_flags_attempt_scope_rule_period",
        "risk_flags",
        ["processing_job_id", "scope", "rule_id", "reporting_period"],
        unique=True,
        postgresql_where=sa.text("processing_job_id IS NOT NULL"),
    )

    # 3. Align extracted_financials finite checks (reject NaN, Infinity, -Infinity).
    op.drop_constraint(
        op.f("ck_extracted_financials_ef_value_not_nan"),
        "extracted_financials",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_extracted_financials_ef_value_not_nan"),
        "extracted_financials",
        "value IS NULL OR (value != 'NaN' AND value != 'Infinity' AND value != '-Infinity')",
    )
    op.create_check_constraint(
        op.f("ck_extracted_financials_ef_normalized_value_finite"),
        "extracted_financials",
        "normalized_value IS NULL OR (normalized_value != 'NaN' AND normalized_value != 'Infinity' AND normalized_value != '-Infinity')",
    )

    # 4. Align methodology_version server default with runtime (existing v1 rows untouched).
    op.alter_column(
        "financial_health_scores",
        "methodology_version",
        server_default=sa.text("'it_services_v2'"),
    )

    # 5. Align processing_jobs.task_type CHECK constraint with TaskType enum.
    op.drop_constraint(
        op.f("ck_processing_jobs_task_type_valid"),
        "processing_jobs",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_processing_jobs_task_type_valid"),
        "processing_jobs",
        "task_type IN ('pdf_extraction', 'financial_analysis', 'rag_ingestion')",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_processing_jobs_task_type_valid"),
        "processing_jobs",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_processing_jobs_task_type_valid"),
        "processing_jobs",
        "length(trim(task_type)) BETWEEN 1 AND 64",
    )

    op.alter_column(
        "financial_health_scores",
        "methodology_version",
        server_default=sa.text("'it_services_v1'"),
    )

    op.drop_constraint(
        op.f("ck_extracted_financials_ef_normalized_value_finite"),
        "extracted_financials",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_extracted_financials_ef_value_not_nan"),
        "extracted_financials",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_extracted_financials_ef_value_not_nan"),
        "extracted_financials",
        "value IS NULL OR value != 'NaN'",
    )

    op.drop_index("uq_risk_flags_attempt_scope_rule_period", table_name="risk_flags")
    op.drop_index("uq_risk_flags_legacy_report_scope_rule_period", table_name="risk_flags")
    op.create_unique_constraint(
        "uq_risk_flags_report_scope_rule_period",
        "risk_flags",
        ["report_id", "scope", "rule_id", "reporting_period"],
    )

    op.drop_index(
        "uq_financial_health_scores_attempt_scope_version",
        table_name="financial_health_scores",
    )
    op.drop_index(
        "uq_financial_health_scores_legacy_report_scope_version",
        table_name="financial_health_scores",
    )
    op.create_unique_constraint(
        "uq_financial_health_scores_report_scope_version",
        "financial_health_scores",
        ["report_id", "scope", "methodology_version"],
    )

    op.drop_index("uq_financial_ratios_attempt_scope_ratio_period", table_name="financial_ratios")
    op.drop_index("uq_financial_ratios_legacy_report_scope_ratio_period", table_name="financial_ratios")
    op.create_unique_constraint(
        "uq_financial_ratios_report_scope_ratio_period",
        "financial_ratios",
        ["report_id", "scope", "ratio_id", "reporting_period"],
    )

    for table, ix_name in (
        ("risk_flags", "ix_rf_processing_job"),
        ("financial_health_scores", "ix_fhs_processing_job"),
        ("financial_ratios", "ix_fr_processing_job"),
        ("extracted_financials", "ix_ef_processing_job"),
    ):
        op.drop_index(ix_name, table_name=table)
        op.drop_constraint(
            op.f(f"fk_{table}_processing_job_id_processing_jobs"),
            table,
            type_="foreignkey",
        )
        op.drop_column(table, "processing_job_id")
