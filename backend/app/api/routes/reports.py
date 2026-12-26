"""Authenticated report management API."""

import json
import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies import (
    get_current_user,
    get_db,
    verify_report_ownership,
    verify_report_ownership_for_deletion,
)
from app.config import get_settings
from app.core.rate_limit import (
    limit_by_authenticated_user,
    limit_by_ip,
    limit_sensitive_action_by_authenticated_user,
)
from app.modules.auth.service import AuthenticatedUser
from app.modules.reports import service as report_service
from app.modules.reports.models import (
    ProcessingJob,
    ProcessingJobStatus,
    Report,
    ReportStatus,
)
from app.modules.reports.processing import active_job
from app.schemas.reports import (
    ReportDownloadResponse,
    ReportListResponse,
    ReportOverview,
    ReportResponse,
    ReportStatusResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter(
    tags=["reports"],
    dependencies=[Depends(limit_by_ip), Depends(limit_by_authenticated_user)],
)


@router.post(
    "",
    response_model=ReportResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(limit_sensitive_action_by_authenticated_user)],
)
def create_report(
    file: Annotated[UploadFile, File(...)],
    company_name: Annotated[str, Form(min_length=1, max_length=255)],
    reporting_period: Annotated[str, Form(min_length=1, max_length=32)],
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ReportResponse:
    return report_service.create_report(db, user, file, company_name, reporting_period)


@router.get("", response_model=ReportListResponse)
def list_reports(
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    status_filter: Annotated[ReportStatus | None, Query(alias="status")] = None,
) -> ReportListResponse:
    reports, total = report_service.list_reports(db, user, limit, offset, status_filter)
    has_more = (offset + len(reports)) < total
    return ReportListResponse(
        items=reports,
        total=total,
        limit=limit,
        offset=offset,
        has_more=has_more,
    )


@router.get("/overview", response_model=ReportOverview)
def report_overview(
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ReportOverview:
    rows = db.execute(
        select(Report.status, func.count())
        .where(Report.user_id == UUID(user.id), Report.deleted_at.is_(None))
        .group_by(Report.status)
    )
    counts = dict.fromkeys(ReportStatus, 0)
    counts.update(rows.all())
    return ReportOverview(counts=counts, max_pdf_size_bytes=get_settings().max_pdf_size_bytes)


@router.get("/{report_id}", response_model=ReportResponse)
def get_report(
    report_id: UUID,
    report: Annotated[Report, Depends(verify_report_ownership)],
) -> ReportResponse:
    return report


@router.get("/{report_id}/status", response_model=ReportStatusResponse)
def get_report_status(
    report_id: UUID,
    report: Annotated[Report, Depends(verify_report_ownership)],
    db: Annotated[Session, Depends(get_db)],
) -> ReportStatusResponse:
    job = active_job(db, report.id, lock=False)
    analysis: dict = {}
    if report.status == ReportStatus.COMPLETED:
        summary = db.scalar(select(ProcessingJob.extraction_summary).where(
            ProcessingJob.report_id == report.id,
            ProcessingJob.status == ProcessingJobStatus.SUCCEEDED,
        ).order_by(ProcessingJob.created_at.desc(), ProcessingJob.retry_count.desc()).limit(1))
        if summary:
            try:
                parsed = json.loads(summary)
                if isinstance(parsed, dict):
                    analysis = parsed
            except (ValueError, TypeError) as exc:
                logger.warning(
                    "Malformed extraction summary JSON ignored",
                    extra={"report_id": str(report.id), "error_type": type(exc).__name__},
                )
    return ReportStatusResponse(
        id=report.id,
        status=report.status,
        updated_at=report.updated_at,
        awaiting_publication=bool(
            job and job.status == ProcessingJobStatus.QUEUED and job.published_at is None
        ),
        analysis_outcome=analysis.get("outcome") or ("processing_failed" if report.status == ReportStatus.FAILED else None),
        document_type=analysis.get("document_type"),
        document_format=analysis.get("document_format"),
        meaningful_ratios=analysis.get("meaningful_ratios"),
        score_available=analysis.get("score_available"),
        warning_codes=analysis.get("warning_codes", []),
        health_score_availability=analysis.get("health_score_availability"),
        risk_assessment_availability=analysis.get("risk_assessment_availability"),
        risk_assessment_counts=analysis.get("risk_assessment_counts"),
        available_ratio_ids=analysis.get("available_ratio_ids"),
        analysis_limitations=analysis.get("analysis_limitations", []),
    )


@router.post(
    "/{report_id}/retry",
    response_model=ReportResponse,
    dependencies=[Depends(limit_sensitive_action_by_authenticated_user)],
)
def retry_report(
    report_id: UUID,
    owned_report: Annotated[Report, Depends(verify_report_ownership)],
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ReportResponse:
    return report_service.retry_report(db, user, report_id, owned_report=owned_report)


@router.get(
    "/{report_id}/download",
    response_model=ReportDownloadResponse,
    dependencies=[Depends(limit_sensitive_action_by_authenticated_user)],
)
def get_report_download(
    report_id: UUID,
    owned_report: Annotated[Report, Depends(verify_report_ownership)],
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ReportDownloadResponse:
    url, expires_in = report_service.get_download_url(
        db,
        user,
        report_id,
        owned_report=owned_report,
    )
    return ReportDownloadResponse(signed_url=url, expires_in_seconds=expires_in)


@router.delete(
    "/{report_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(limit_sensitive_action_by_authenticated_user)],
)
def delete_report(
    report_id: UUID,
    owned_report: Annotated[Report, Depends(verify_report_ownership_for_deletion)],
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    report_service.delete_report(db, user, report_id, owned_report=owned_report)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
