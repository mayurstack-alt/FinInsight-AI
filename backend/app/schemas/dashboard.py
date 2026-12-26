"""Public, attempt-scoped dashboard response shapes."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.modules.reports.models import ReportStatus


class DashboardBase(BaseModel):
    model_config = ConfigDict(extra="allow")


class Measurement(DashboardBase):
    metric_id: str
    value: str | None
    currency: str | None = None
    unit: str
    availability: str
    period: str | None = None
    inputs: list[dict[str, Any]] = Field(default_factory=list)
    reason_codes: list[str] = Field(default_factory=list)


class Overview(DashboardBase):
    company_name: str | None = None
    financial_year: str | None = None
    declared_reporting_period: str | None = None
    reporting_currency: str | None = None
    scope: str | None = None
    technical_status: str
    report_status: str
    attempt_status: str | None = None
    analysis_outcome: str | None = None


class Health(DashboardBase):
    overall_score: str | None = None
    grade: str | None = None
    methodology_version: str | None = None
    availability: str
    components: dict[str, dict[str, Any]] = Field(default_factory=dict)
    categories: list[dict[str, Any]] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    cap_explanations: list[str] = Field(default_factory=list)


class DashboardResponse(DashboardBase):
    version: str = "fininsight_dashboard_v1"
    report_id: UUID
    processing_attempt_id: UUID | None
    overview: Overview
    availability: Literal["available", "unavailable"]
    limitations: list[str] = Field(default_factory=list)


class SummaryResponse(DashboardResponse):
    health: Health | None = None
    risk_summary: dict[str, Any] | None = None


class Indicator(DashboardBase):
    latest: Measurement
    previous: Measurement | None = None
    year_over_year: dict[str, str] | None = None
    comparison_availability: str


class IndicatorsResponse(DashboardResponse):
    indicators: dict[str, Indicator] = Field(default_factory=dict)


class StatementPeriod(DashboardBase):
    period: str
    period_end: str | None = None
    scope: str | None = None
    values: list[Measurement]


class StatementsResponse(DashboardResponse):
    statements: dict[str, list[StatementPeriod]] = Field(default_factory=dict)


class Ratio(Measurement):
    category: str | None = None
    name: str | None = None
    formula: str | None = None
    interpretation: str | None = None


class RatiosResponse(DashboardResponse):
    ratios: dict[str, list[Ratio]] = Field(default_factory=dict)


class TrendsResponse(DashboardResponse):
    trends: dict[str, Any] = Field(default_factory=dict)


class RiskAssessment(DashboardBase):
    rule_id: str
    state: Literal["detected", "not_detected", "not_assessed"]
    severity: str | None = None
    description: str | None = None
    implications: str | None = None
    reason: str | None = None
    thresholds: dict[str, Any] = Field(default_factory=dict)
    metric_values: dict[str, Any] = Field(default_factory=dict)
    inputs: list[dict[str, Any]] = Field(default_factory=list)


class Risks(DashboardBase):
    availability: str | None = None
    counts: dict[str, int] | None = None
    detected_severity: dict[str, int] | None = None
    assessments: list[RiskAssessment] = Field(default_factory=list)


class RisksResponse(DashboardResponse):
    risks: Risks | None = None
    scoring_caps: list[str] = Field(default_factory=list)


class EvidenceResponse(DashboardResponse):
    evidence: list[dict[str, Any]] = Field(default_factory=list)


class RecentReport(BaseModel):
    report_id: UUID
    company_name: str
    reporting_period: str
    uploaded_at: datetime
    processing_status: ReportStatus
    financial_analysis_availability: str
    health_score: str | None = None
    grade: str | None = None


class RecentReportsResponse(BaseModel):
    items: list[RecentReport]
    total: int
    limit: int
    offset: int
    has_more: bool
