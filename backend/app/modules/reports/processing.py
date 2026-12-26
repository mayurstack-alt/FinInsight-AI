"""Durable report attempts and publication to the existing Celery queue."""

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from kombu.exceptions import OperationalError as BrokerError
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.modules.reports.models import (
    ACTIVE_JOB_STATUSES,
    ProcessingJob,
    ProcessingJobStatus,
    Report,
    TaskType,
)

logger = logging.getLogger(__name__)
WORKER_TIME_LIMIT_SECONDS = 1800
PUBLICATION_ERROR = "Processing could not be sent to the queue. Retry this report."
PUBLICATION_REPLAY_DELAY = timedelta(minutes=5)
WORKER_RECOVERY_DELAY = timedelta(seconds=WORKER_TIME_LIMIT_SECONDS + 60)


def lock_report(db: Session, report_id: UUID, user_id: UUID) -> Report | None:
    """Serialize state transitions and refresh any instance loaded by authorization."""
    return db.scalar(
        select(Report)
        .where(Report.id == report_id, Report.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def active_job(db: Session, report_id: UUID, *, lock: bool = True) -> ProcessingJob | None:
    statement = (
        select(ProcessingJob)
        .where(ProcessingJob.report_id == report_id, ProcessingJob.status.in_(ACTIVE_JOB_STATUSES))
        .execution_options(populate_existing=True)
    )
    return db.scalar(statement.with_for_update() if lock else statement)


def new_attempt(
    report_id: UUID,
    previous: ProcessingJob | None = None,
    *,
    automatic: bool = False,
) -> ProcessingJob:
    """Create the next attempt in a group, resetting the automatic budget on manual retry."""
    return ProcessingJob(
        report_id=report_id,
        task_group_id=previous.task_group_id if previous else None,
        task_type=TaskType.PDF_EXTRACTION,
        retry_count=previous.retry_count + 1 if previous else 0,
        automatic_retry_count=previous.automatic_retry_count + 1 if automatic and previous else 0,
    )


def older_than(timestamp: datetime, delay: timedelta) -> bool:
    # SQLite fixtures return naive UTC datetimes.
    return datetime.now(UTC) - timestamp.replace(tzinfo=timestamp.tzinfo or UTC) >= delay


def publish_attempt(
    db: Session, report_id: UUID, user_id: UUID, job_id: UUID, *, countdown: int = 0
) -> None:
    """Try publishing a committed job. The queued row survives failures and process exits."""
    from app.workers.tasks import process_annual_report

    try:
        job = db.scalar(
            select(ProcessingJob)
            .where(ProcessingJob.id == job_id, ProcessingJob.report_id == report_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if job is None or job.status != ProcessingJobStatus.QUEUED or job.published_at is not None:
            db.rollback()
            return
        try:
            process_annual_report.apply_async(
                args=(str(report_id), str(job_id), str(user_id)),
                task_id=str(job_id),
                countdown=countdown,
                ignore_result=True,
                retry=False,
            )
        except (BrokerError, RedisError, OSError) as exc:
            job.error_message = PUBLICATION_ERROR
            logger.warning(
                "Report task publication failed",
                extra={"report_id": str(report_id), "job_id": str(job_id), "error_type": type(exc).__name__},
            )
        else:
            job.published_at = datetime.now(UTC)
            job.error_message = None
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        # A sent message can still claim the durable job if recording publication fails.
        logger.error(
            "Report task publication could not be recorded",
            extra={"report_id": str(report_id), "job_id": str(job_id), "error_type": type(exc).__name__},
        )
