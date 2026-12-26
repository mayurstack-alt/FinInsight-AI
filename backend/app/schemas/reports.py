"""API schemas for report metadata (never expose internal storage paths)."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.modules.reports.models import ReportStatus


class ReportResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    company_name: str
    original_filename: str
    reporting_period: str
    file_size: int
    file_type: str
    status: ReportStatus
    created_at: datetime
    updated_at: datetime


class ReportOverview(BaseModel):
    counts: dict[ReportStatus, int]
    max_pdf_size_bytes: int


class ReportListResponse(BaseModel):
    items: list[ReportResponse]
    total: int
    limit: int
    offset: int
    has_more: bool = False


class ReportStatusResponse(BaseModel):
    id: UUID
    status: ReportStatus
    updated_at: datetime
    awaiting_publication: bool
    analysis_outcome: str | None = None
    document_type: str | None = None
    document_format: str | None = None
    meaningful_ratios: int | None = None
    score_available: bool | None = None
    warning_codes: list[str] = Field(default_factory=list)
    health_score_availability: (
        Literal["complete", "provisional", "unavailable"] | None
    ) = None
    risk_assessment_availability: (
        Literal["complete", "partial", "unavailable"] | None
    ) = None
    risk_assessment_counts: dict[str, int] | None = None
    available_ratio_ids: list[str] | None = None
    analysis_limitations: list[str] = Field(default_factory=list)


class ReportDownloadResponse(BaseModel):
    signed_url: str
    expires_in_seconds: int
