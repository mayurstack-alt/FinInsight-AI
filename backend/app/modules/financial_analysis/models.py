"""ORM models for Phase 7: extracted financials, computed ratios, health scores, risk flags."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.modules.reports.models import Report


class ExtractedFinancial(Base):
    """
    Persists every FinancialValue produced by the PDF processing pipeline.

    This is the source-of-truth for raw extracted numbers with full provenance.
    Multiple rows can represent different source observations of a metric and period.
    """

    __tablename__ = "extracted_financials"
    __table_args__ = (
        CheckConstraint(
            "value IS NULL OR (value != 'NaN' AND value != 'Infinity' AND value != '-Infinity')",
            name="ef_value_not_nan",
        ),
        CheckConstraint(
            "normalized_value IS NULL OR (normalized_value != 'NaN' AND normalized_value != 'Infinity' AND normalized_value != '-Infinity')",
            name="ef_normalized_value_finite",
        ),
        CheckConstraint(
            "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)",
            name="ef_confidence_range",
        ),
        CheckConstraint(
            "validation_status IN ('valid', 'warning', 'invalid', 'missing')",
            name="ef_validation_status_valid",
        ),
        Index("ix_ef_report_metric", "report_id", "metric_id"),
        Index("ix_ef_report_period", "report_id", "reporting_period"),
        Index("ix_ef_report_scope_stmt", "report_id", "scope", "statement_type"),
        Index("ix_ef_processing_job", "processing_job_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    report_id: Mapped[UUID] = mapped_column(
        ForeignKey("reports.id", ondelete="CASCADE"),
        nullable=False,
    )
    processing_job_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("processing_jobs.id", ondelete="SET NULL"),
        nullable=True,
    )

    # Statement classification
    statement_type: Mapped[str] = mapped_column(String(64), nullable=False)
    scope: Mapped[str] = mapped_column(String(32), nullable=False)

    # Metric identity
    metric_id: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        comment="normalized_metric_id from pipeline, or '__unknown__' when unrecognized",
    )
    metric_label: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        comment="Raw label text as extracted from the PDF",
    )

    # Value — None means extraction failure, NEVER coerced to 0
    value: Mapped[Decimal | None] = mapped_column(Numeric(25, 6), nullable=True)
    normalized_value: Mapped[Decimal | None] = mapped_column(
        Numeric(36, 6), nullable=True
    )
    resolution: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    value_unavailable: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        comment="True when value is intentionally None (extraction failure or missing data)",
    )

    # Period context
    reporting_period: Mapped[str | None] = mapped_column(String(64), nullable=True)
    period_label: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Currency and scale
    currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    unit_scale: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        comment="e.g. crores, millions, thousands, lakhs, billions",
    )

    # Source traceability — preserved from pipeline
    source_page: Mapped[int] = mapped_column(Integer, nullable=False)
    printed_page_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_table_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    statement_id: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # Extraction metadata
    extraction_method: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        comment="pdf_text or ocr",
    )
    validation_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        comment="valid, warning, invalid, or missing",
    )
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4), nullable=True)
    warnings: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="JSON array of warning strings serialized as text",
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    report: Mapped[Report] = relationship(back_populates="extracted_financials")


class FinancialRatio(Base):
    """
    One computed ratio per (report, scope, ratio_id, reporting_period).

    Ratios are deterministic Python calculations — no LLM involvement.
    value=None means the ratio could not be computed due to missing inputs.
    """

    __tablename__ = "financial_ratios"
    __table_args__ = (
        Index(
            "uq_financial_ratios_legacy_report_scope_ratio_period",
            "report_id",
            "scope",
            "ratio_id",
            "reporting_period",
            unique=True,
            postgresql_where=text("processing_job_id IS NULL"),
            sqlite_where=text("processing_job_id IS NULL"),
        ),
        Index(
            "uq_financial_ratios_attempt_scope_ratio_period",
            "processing_job_id",
            "scope",
            "ratio_id",
            "reporting_period",
            unique=True,
            postgresql_where=text("processing_job_id IS NOT NULL"),
            sqlite_where=text("processing_job_id IS NOT NULL"),
        ),
        CheckConstraint(
            "ratio_id IN ("
            "'gross_profit_margin','net_profit_margin','operating_profit_margin',"
            "'return_on_equity','return_on_assets','ebitda_margin',"
            "'current_ratio','quick_ratio','cash_ratio',"
            "'debt_to_equity','interest_coverage','debt_to_assets',"
            "'asset_turnover','receivable_days',"
            "'ocf_to_net_income','free_cash_flow','capex_intensity',"
            "'revenue_growth','net_income_growth','ocf_growth'"
            ")",
            name="fr_ratio_id_valid",
        ),
        Index("ix_fr_report_scope", "report_id", "scope"),
        Index("ix_fr_report_category", "report_id", "category"),
        Index("ix_fr_processing_job", "processing_job_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    report_id: Mapped[UUID] = mapped_column(
        ForeignKey("reports.id", ondelete="CASCADE"),
        nullable=False,
    )
    processing_job_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("processing_jobs.id", ondelete="SET NULL"),
        nullable=True,
    )
    scope: Mapped[str] = mapped_column(String(32), nullable=False)

    # Ratio identity
    ratio_id: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        comment="profitability, liquidity, leverage, efficiency, cash_flow_quality, growth",
    )
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)

    # Computed value — None when not computable
    value: Mapped[Decimal | None] = mapped_column(Numeric(48, 6), nullable=True)
    calculation: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    unit: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        comment="percent, ratio, days, times, currency",
    )

    # Period this ratio applies to
    reporting_period: Mapped[str] = mapped_column(String(64), nullable=False)

    # Computation provenance
    numerator_ids: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        comment="JSON array of metric_ids used as numerator inputs",
    )
    denominator_ids: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        comment="JSON array of metric_ids used as denominator inputs",
    )
    missing_inputs: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="[]",
        server_default="'[]'",
        comment="JSON array of metric_ids that were None/unavailable during computation",
    )
    is_meaningful: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="true",
        comment="False when inputs are unavailable, incompatible, or the formula does not apply",
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    report: Mapped[Report] = relationship(back_populates="financial_ratios")


class FinancialHealthScore(Base):
    """
    One weighted composite health score per report, scope and methodology.

    Replaced when a new score is available. Complete coverage and weight metadata
    are preserved on the processing attempt, including when no grade is available.
    """

    __tablename__ = "financial_health_scores"
    __table_args__ = (
        Index(
            "uq_financial_health_scores_legacy_report_scope_version",
            "report_id",
            "scope",
            "methodology_version",
            unique=True,
            postgresql_where=text("processing_job_id IS NULL"),
            sqlite_where=text("processing_job_id IS NULL"),
        ),
        Index(
            "uq_financial_health_scores_attempt_scope_version",
            "processing_job_id",
            "scope",
            "methodology_version",
            unique=True,
            postgresql_where=text("processing_job_id IS NOT NULL"),
            sqlite_where=text("processing_job_id IS NOT NULL"),
        ),
        Index("ix_fhs_processing_job", "processing_job_id"),
        CheckConstraint(
            "overall_score >= 0 AND overall_score <= 100",
            name="fhs_overall_score_range",
        ),
        CheckConstraint(
            "grade IN ('Strong', 'Stable', 'Watch', 'High Risk')",
            name="fhs_grade_valid",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    report_id: Mapped[UUID] = mapped_column(
        ForeignKey("reports.id", ondelete="CASCADE"),
        nullable=False,
    )
    processing_job_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("processing_jobs.id", ondelete="SET NULL"),
        nullable=True,
    )
    scope: Mapped[str] = mapped_column(String(32), nullable=False)
    reporting_period: Mapped[str] = mapped_column(String(64), nullable=False)

    # Composite score and grade
    methodology_version: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="it_services_v2"
    )
    overall_score: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False)
    grade: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        comment="Strong, Stable, Watch, High Risk",
    )

    # Category scores (nullable — None when category has no computable ratios)
    profitability_score: Mapped[Decimal | None] = mapped_column(
        Numeric(5, 2), nullable=True
    )
    liquidity_score: Mapped[Decimal | None] = mapped_column(
        Numeric(5, 2), nullable=True
    )
    leverage_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    cash_flow_quality_score: Mapped[Decimal | None] = mapped_column(
        Numeric(5, 2), nullable=True
    )
    growth_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)

    # Weights actually used (after redistribution for missing categories)
    profitability_weight: Mapped[Decimal] = mapped_column(
        Numeric(4, 2), nullable=False, default=Decimal("0.30"), server_default="0.30"
    )
    liquidity_weight: Mapped[Decimal] = mapped_column(
        Numeric(4, 2), nullable=False, default=Decimal("0.20"), server_default="0.20"
    )
    leverage_weight: Mapped[Decimal] = mapped_column(
        Numeric(4, 2), nullable=False, default=Decimal("0.25"), server_default="0.25"
    )
    cash_flow_quality_weight: Mapped[Decimal] = mapped_column(
        Numeric(4, 2), nullable=False, default=Decimal("0.15"), server_default="0.15"
    )
    growth_weight: Mapped[Decimal] = mapped_column(
        Numeric(4, 2), nullable=False, default=Decimal("0.10"), server_default="0.10"
    )

    # Detailed per-ratio component scores (JSON: ratio_id → component_score)
    score_inputs: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="{}",
        server_default="'{}'",
        comment="JSON object mapping ratio_id to its 0-100 component score",
    )

    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    report: Mapped[Report] = relationship(back_populates="health_score")


class RiskFlag(Base):
    """
    One row per risk rule triggered per (report, scope, reporting_period).

    Seven rules defined in Phase 7 engineering prompt:
    negative_net_profit, declining_operating_margin, current_ratio_below_1,
    debt_stress, earnings_quality_concern, collection_risk, revenue_decline.
    """

    __tablename__ = "risk_flags"
    __table_args__ = (
        Index(
            "uq_risk_flags_legacy_report_scope_rule_period",
            "report_id",
            "scope",
            "rule_id",
            "reporting_period",
            unique=True,
            postgresql_where=text("processing_job_id IS NULL"),
            sqlite_where=text("processing_job_id IS NULL"),
        ),
        Index(
            "uq_risk_flags_attempt_scope_rule_period",
            "processing_job_id",
            "scope",
            "rule_id",
            "reporting_period",
            unique=True,
            postgresql_where=text("processing_job_id IS NOT NULL"),
            sqlite_where=text("processing_job_id IS NOT NULL"),
        ),
        Index("ix_rf_processing_job", "processing_job_id"),
        CheckConstraint(
            "severity IN ('Low', 'Medium', 'High')",
            name="rf_severity_valid",
        ),
        CheckConstraint(
            "rule_id IN ("
            "'negative_net_profit','declining_operating_margin',"
            "'current_ratio_below_1','debt_stress',"
            "'earnings_quality_concern','collection_risk',"
            "'revenue_decline'"
            ")",
            name="rf_rule_id_valid",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    report_id: Mapped[UUID] = mapped_column(
        ForeignKey("reports.id", ondelete="CASCADE"),
        nullable=False,
    )
    processing_job_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("processing_jobs.id", ondelete="SET NULL"),
        nullable=True,
    )
    scope: Mapped[str] = mapped_column(String(32), nullable=False)
    reporting_period: Mapped[str] = mapped_column(String(64), nullable=False)

    # Rule identity
    rule_id: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        comment="Low, Medium, or High",
    )

    # Human-readable output
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)

    # Supporting metric context (JSON)
    metric_ids: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        comment="JSON array of metric_ids that contributed to this risk flag",
    )
    metric_values: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="{}",
        server_default="'{}'",
        comment="JSON object mapping metric_id to its value at the time of detection",
    )
    evidence: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    report: Mapped[Report] = relationship(back_populates="risk_flags")
