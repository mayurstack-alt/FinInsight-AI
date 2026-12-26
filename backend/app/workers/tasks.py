"""Celery tasks for report extraction and financial analysis."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from uuid import UUID

from billiard.exceptions import SoftTimeLimitExceeded
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.modules.auth import models as _auth_models  # noqa: F401 - register Profile in worker process
from app.modules.financial_analysis.service import run_financial_analysis
from app.modules.pdf_processing.models import PDFProcessingError
from app.modules.pdf_processing.pipeline import process_report
from app.modules.reports.models import (
    ProcessingJob,
    ProcessingJobStatus,
    Report,
    ReportStatus,
    TaskType,
)
from app.modules.reports.processing import (
    active_job,
    lock_report,
    new_attempt,
    publish_attempt,
)
from app.modules.storage.service import StorageOperationError
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)
MAX_AUTOMATIC_RETRIES = 3


class ReportAttemptFailed(RuntimeError):
    """Safe failure reported to Celery after persisting the attempt outcome."""


@celery_app.task(name="app.workers.tasks.scaffold_healthcheck")
def scaffold_healthcheck() -> str:
    """Minimal task for confirming worker registration during setup."""
    return "worker-ok"


def _transient(exc: Exception) -> bool:
    if isinstance(exc, (OperationalError, SoftTimeLimitExceeded)):
        return True
    if not isinstance(exc, PDFProcessingError):
        return False
    if exc.code == "report_lookup_failed":
        return isinstance(exc.__cause__, OperationalError)
    if exc.code == "report_pdf_unavailable" and isinstance(exc.__cause__, StorageOperationError):
        provider = exc.__cause__
        return provider.operation == "download" and (
            provider.status_code is None
            or provider.status_code in (408, 429)
            or provider.status_code >= 500
        )
    return False


def _load_attempt(
    db: Session, report_id: UUID, user_id: UUID, job_id: UUID, status: ProcessingJobStatus
) -> tuple[Report, ProcessingJob] | None:
    report = lock_report(db, report_id, user_id)
    if report is None or report.deleted_at is not None:
        return None
    job = active_job(db, report_id)
    if (
        job is None
        or job.id != job_id
        or job.task_type != TaskType.PDF_EXTRACTION
        or job.status != status
    ):
        return None
    return report, job


def _record_failure(
    report_id: UUID, user_id: UUID, job_id: UUID, stage: str, exc: Exception
) -> None:
    with SessionLocal() as db:
        attempt = _load_attempt(db, report_id, user_id, job_id, ProcessingJobStatus.RUNNING)
        if attempt is None:
            return
        report, job = attempt
        job.status = ProcessingJobStatus.FAILED
        job.error_message = f"{stage} failed ({type(exc).__name__})."
        job.completed_at = datetime.now(UTC)
        report.status = ReportStatus.FAILED
        retry_job_id = None
        countdown = 0
        if _transient(exc) and job.automatic_retry_count < MAX_AUTOMATIC_RETRIES:
            countdown = 60 * 2 ** job.automatic_retry_count
            # Free the partial unique index slot before inserting its successor.
            db.flush()
            retry_job = new_attempt(report_id, job, automatic=True)
            db.add(retry_job)
            report.status = ReportStatus.PENDING
            db.flush()
            retry_job_id = retry_job.id
        db.commit()

        if retry_job_id is not None:
            publish_attempt(db, report_id, user_id, retry_job_id, countdown=countdown)


@celery_app.task(
    name="app.workers.tasks.process_annual_report",
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    acks_late=True,
)
def process_annual_report(
    self, report_id: str, job_id: str, authorized_user_id: str
) -> None:
    """Claim a committed attempt, extract the PDF, then commit analysis and success together."""
    try:
        report_uuid = UUID(report_id)
        job_uuid = UUID(job_id)
        user_uuid = UUID(authorized_user_id)
    except (ValueError, TypeError, AttributeError):
        logger.warning("Ignored report task with invalid identifiers")
        return

    try:
        with SessionLocal() as db:
            attempt = _load_attempt(db, report_uuid, user_uuid, job_uuid, ProcessingJobStatus.QUEUED)
            if attempt is None:
                return
            report, job = attempt
            job.status = ProcessingJobStatus.RUNNING
            job.started_at = datetime.now(UTC)
            if job.published_at is None:
                job.published_at = job.started_at  # Receipt proves publication reached Redis.
            job.error_message = None
            report.status = ReportStatus.PROCESSING
            db.commit()
    except OperationalError:
        # No work was started. Redelivery will recheck the durable job before claiming it.
        raise self.retry(countdown=60 * 2 ** self.request.retries) from None

    stage = "PDF extraction"
    try:
        with SessionLocal() as db:
            pdf_result = process_report(
                report_id=report_uuid,
                db=db,
                authorized_user_id=user_uuid,
            )

        stage = "Financial analysis"
        with SessionLocal() as db:
            attempt = _load_attempt(db, report_uuid, user_uuid, job_uuid, ProcessingJobStatus.RUNNING)
            if attempt is None:
                return
            report, job = attempt
            summary = run_financial_analysis(
                report_id=report_uuid,
                processing_result=pdf_result,
                session=db,
                processing_job_id=job_uuid,
            )
            if summary is not None:
                job.analysis_snapshot = summary.pop("snapshot")
                job.extraction_summary = json.dumps(summary)
            job.status = ProcessingJobStatus.SUCCEEDED
            job.completed_at = datetime.now(UTC)
            report.status = ReportStatus.COMPLETED
            db.commit()
    except Exception as exc:  # noqa: BLE001 - record unexpected worker failures durably
        logger.error(
            "Report processing failed",
            extra={
                "report_id": report_id,
                "job_id": job_id,
                "stage": stage,
                "error_type": type(exc).__name__,
            },
        )
        _record_failure(report_uuid, user_uuid, job_uuid, stage, exc)
        raise ReportAttemptFailed(f"{stage} failed ({type(exc).__name__}).") from None

    logger.info("Report processing completed", extra={"report_id": report_id, "job_id": job_id})
