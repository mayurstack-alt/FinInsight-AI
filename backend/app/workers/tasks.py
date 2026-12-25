"""Celery worker tasks for report processing, financial analysis, and RAG ingestion."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.modules.financial_analysis.service import run_financial_analysis
from app.modules.pdf_processing.pipeline import process_report
from app.modules.reports.models import (
    ProcessingJob,
    ProcessingJobStatus,
    Report,
    ReportStatus,
    TaskType,
)
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(name="app.workers.tasks.scaffold_healthcheck")
def scaffold_healthcheck() -> str:
    """Minimal task for confirming worker registration during setup."""
    return "worker-ok"


@celery_app.task(
    name="app.workers.tasks.process_annual_report",
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    acks_late=True,
)
def process_annual_report(
    self,
    report_id: str,
    task_group_id: str,
    authorized_user_id: str,
) -> None:
    """
    Executes the end-to-end background pipeline for an uploaded annual report:
    Stage 1: PDF Extraction (Phase 6)
    Stage 2: Financial Analysis (Phase 7)
    Stage 3: Future RAG Ingestion (Phase 9)

    Guarantees:
    - Retries share task_group_id and track retry_count
    - Reports and processing jobs transition safely across statuses
    - Storage paths read only from database-backed ownership rows
    - All database writes are committed per stage
    """
    try:
        u_report_id = UUID(str(report_id))
        u_task_group = UUID(str(task_group_id))
        u_user_id = UUID(str(authorized_user_id))
    except (ValueError, TypeError) as exc:
        logger.error(
            "Task invoked with invalid UUID identifiers",
            extra={
                "report_id": report_id,
                "task_group_id": task_group_id,
                "user_id": authorized_user_id,
            },
        )
        return

    session: Session = SessionLocal()
    current_job: ProcessingJob | None = None
    try:
        report = session.scalar(
            select(Report).where(
                Report.id == u_report_id,
                Report.user_id == u_user_id,
                Report.deleted_at.is_(None),
            )
        )
        if report is None:
            logger.warning(
                "Task aborted: report not found or deleted",
                extra={"report_id": str(u_report_id)},
            )
            return

        # Transition report to processing
        report.status = ReportStatus.PROCESSING
        session.flush()

        # -------------------------------------------------------------------
        # STAGE 1: PDF Extraction
        # -------------------------------------------------------------------
        current_job = ProcessingJob(
            report_id=u_report_id,
            task_group_id=u_task_group,
            task_type=TaskType.PDF_EXTRACTION,
            retry_count=self.request.retries,
            status=ProcessingJobStatus.RUNNING,
            started_at=datetime.now(timezone.utc),
        )
        session.add(current_job)
        session.commit()

        pdf_result = process_report(
            report_id=u_report_id,
            db=session,
            authorized_user_id=u_user_id,
        )

        current_job.status = ProcessingJobStatus.SUCCEEDED
        current_job.completed_at = datetime.now(timezone.utc)
        session.commit()

        # -------------------------------------------------------------------
        # STAGE 2: Financial Analysis
        # -------------------------------------------------------------------
        current_job = ProcessingJob(
            report_id=u_report_id,
            task_group_id=u_task_group,
            task_type=TaskType.FINANCIAL_ANALYSIS,
            retry_count=self.request.retries,
            status=ProcessingJobStatus.RUNNING,
            started_at=datetime.now(timezone.utc),
        )
        session.add(current_job)
        session.commit()

        run_financial_analysis(
            report_id=u_report_id,
            processing_result=pdf_result,
            session=session,
        )

        current_job.status = ProcessingJobStatus.SUCCEEDED
        current_job.completed_at = datetime.now(timezone.utc)
        session.commit()

        logger.info(
            "Report processing and financial analysis completed successfully",
            extra={"report_id": str(u_report_id)},
        )

    except Exception as exc:
        session.rollback()
        logger.exception(
            "Report processing stage failed",
            extra={"report_id": str(u_report_id), "retries": self.request.retries},
        )
        try:
            # Mark current job and report as failed
            if current_job is not None:
                current_job.status = ProcessingJobStatus.FAILED
                current_job.error_message = str(exc)[:4000]
                current_job.completed_at = datetime.now(timezone.utc)
            failed_report = session.get(Report, u_report_id)
            if failed_report:
                failed_report.status = ReportStatus.FAILED
            session.commit()
        except Exception:
            session.rollback()

        # Retry with exponential backoff if retries remain
        if self.request.retries < self.max_retries:
            countdown = 60 * (2 ** self.request.retries)
            raise self.retry(exc=exc, countdown=countdown)
        raise exc
    finally:
        session.close()
