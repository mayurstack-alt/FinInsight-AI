"""Report dispatch and worker lifecycle with isolated persistence."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from os import getenv
from threading import Barrier
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from app.core.errors import ApplicationError
from app.database import Base
from app.modules.financial_analysis.models import ExtractedFinancial, FinancialRatio
from app.modules.pdf_processing import pipeline
from app.modules.pdf_processing.models import PDFProcessingError
from app.modules.reports import processing
from app.modules.reports.models import (
    ProcessingJob,
    ProcessingJobStatus,
    Report,
    ReportStatus,
)
from app.modules.reports.service import retry_report
from app.modules.storage.service import StorageOperationError
from app.workers import tasks
from celery.contrib.testing.worker import start_worker
from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from tests.pdf_samples import financial_report_pdf
from tests.test_report_service import FakeStorage, create, make_user


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'phase5.sqlite'}",
        execution_options={"schema_translate_map": {"auth": None}},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(tasks, "SessionLocal", factory)
    try:
        yield factory
    finally:
        engine.dispose()


def _jobs(db: Session) -> list[ProcessingJob]:
    return list(db.scalars(select(ProcessingJob).order_by(ProcessingJob.retry_count)))


def test_upload_publishes_only_after_storage_and_job_commit(sessions, monkeypatch):
    storage = FakeStorage()

    def publish(*, args, task_id, **options):
        report_id, job_id, owner_id = map(UUID, args)
        with sessions() as other:
            report = other.get(Report, report_id)
            job = other.get(ProcessingJob, job_id)
            assert report.user_id == owner_id
            assert report.storage_path in storage.objects
            assert report.status == ReportStatus.PENDING
            assert job.status == ProcessingJobStatus.QUEUED
            assert job.published_at is None
        assert task_id == str(job_id)

    sent = Mock(side_effect=publish)
    monkeypatch.setattr(tasks.process_annual_report, "apply_async", sent)
    with sessions() as db:
        create(db, make_user(db), storage)
        assert _jobs(db)[0].published_at is not None
    sent.assert_called_once()


def test_broker_failure_is_recoverable_with_same_job_and_pdf(sessions, monkeypatch):
    sent = Mock(side_effect=[BrokerError("redis://private-token"), None])
    monkeypatch.setattr(tasks.process_annual_report, "apply_async", sent)
    storage = FakeStorage()
    with sessions() as db:
        user = make_user(db)
        report = create(db, user, storage)
        first = _jobs(db)[0]
        assert first.published_at is None
        assert first.error_message == processing.PUBLICATION_ERROR
        assert report.status == ReportStatus.PENDING
        assert report.storage_path in storage.objects

        retry_report(db, user, report.id)
        assert len(_jobs(db)) == 1
        assert first.published_at is not None
        assert first.error_message is None
        assert [call.kwargs["task_id"] for call in sent.call_args_list] == [str(first.id)] * 2
        with pytest.raises(ApplicationError) as error:
            retry_report(db, user, report.id)
        assert error.value.status_code == 409


def test_missing_or_different_owner_and_duplicate_deliveries_do_no_work(sessions, monkeypatch):
    sent = Mock()
    extract = Mock(return_value=object())
    analyze = Mock(return_value=None)
    monkeypatch.setattr(tasks.process_annual_report, "apply_async", sent)
    monkeypatch.setattr(tasks, "process_report", extract)
    monkeypatch.setattr(tasks, "run_financial_analysis", analyze)
    with sessions() as db:
        user = make_user(db)
        report_id = create(db, user, FakeStorage()).id
        job_id = _jobs(db)[0].id

    run = tasks.process_annual_report.run
    run(str(report_id), str(job_id), str(uuid4()))
    run(str(report_id), str(uuid4()), user.id)
    extract.assert_not_called()
    # Redeliver while the first attempt is running, and once more after commit.
    extract.side_effect = lambda **kwargs: run(str(report_id), str(job_id), user.id)
    run(str(report_id), str(job_id), user.id)
    run(str(report_id), str(job_id), user.id)
    extract.assert_called_once()
    analyze.assert_called_once()
    with sessions() as db:
        assert db.get(Report, report_id).status == ReportStatus.COMPLETED
        assert _jobs(db)[0].status == ProcessingJobStatus.SUCCEEDED


def test_partial_unique_index_rejects_a_second_active_attempt(sessions, monkeypatch):
    monkeypatch.setattr(tasks.process_annual_report, "apply_async", Mock())
    with sessions() as db:
        report = create(db, make_user(db), FakeStorage())
        db.add(processing.new_attempt(report.id, _jobs(db)[0]))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
        assert len(_jobs(db)) == 1


def test_transient_failures_record_attempts_and_back_off(sessions, monkeypatch):
    published = Mock()
    monkeypatch.setattr(tasks.process_annual_report, "apply_async", published)

    def unavailable(**kwargs):
        raise PDFProcessingError("report_pdf_unavailable", "internal detail") from (
            StorageOperationError("download", 503)
        )

    monkeypatch.setattr(tasks, "process_report", unavailable)
    with sessions() as db:
        user = make_user(db)
        report_id = create(db, user, FakeStorage()).id

    for n in range(4):
        with sessions() as db:
            job_id = _jobs(db)[n].id
        with pytest.raises(tasks.ReportAttemptFailed, match="PDF extraction failed"):
            tasks.process_annual_report.run(str(report_id), str(job_id), user.id)

    assert [call.kwargs["countdown"] for call in published.call_args_list] == [0, 60, 120, 240]
    with sessions() as db:
        jobs = _jobs(db)
        assert len({job.task_group_id for job in jobs}) == 1
        assert [job.retry_count for job in jobs] == [0, 1, 2, 3]
        assert all(job.status == ProcessingJobStatus.FAILED for job in jobs)
        assert all(job.error_message == "PDF extraction failed (PDFProcessingError)." for job in jobs)
        assert db.get(Report, report_id).status == ReportStatus.FAILED
        retry_report(db, user, report_id)
        assert _jobs(db)[-1].automatic_retry_count == 0


def test_analysis_failure_rolls_back_writes_and_records_terminal_failure(sessions, monkeypatch):
    monkeypatch.setattr(tasks.process_annual_report, "apply_async", Mock())
    monkeypatch.setattr(tasks, "process_report", Mock(return_value=object()))

    def bad_analysis(*, report_id, processing_result, session, processing_job_id=None):
        session.get(Report, report_id).company_name = "uncommitted change"
        session.flush()
        raise ValueError("sensitive details")

    monkeypatch.setattr(tasks, "run_financial_analysis", bad_analysis)
    with sessions() as db:
        user = make_user(db)
        report_id = create(db, user, FakeStorage()).id
        job_id = _jobs(db)[0].id
    with pytest.raises(tasks.ReportAttemptFailed, match="Financial analysis failed"):
        tasks.process_annual_report.run(str(report_id), str(job_id), user.id)
    with sessions() as db:
        report = db.get(Report, report_id)
        assert report.status == ReportStatus.FAILED
        assert report.company_name == "Example Company"
        jobs = _jobs(db)
        assert len(jobs) == 1
        assert jobs[0].status == ProcessingJobStatus.FAILED
        assert jobs[0].error_message == "Financial analysis failed (ValueError)."
        assert jobs[0].analysis_snapshot is None
        assert db.scalar(select(FinancialRatio.id).where(FinancialRatio.report_id == report_id)) is None


def test_stale_worker_recovers_and_old_delivery_cannot_run(sessions, monkeypatch):
    monkeypatch.setattr(tasks.process_annual_report, "apply_async", Mock())
    extract = Mock()
    monkeypatch.setattr(tasks, "process_report", extract)
    with sessions() as db:
        user = make_user(db)
        report = create(db, user, FakeStorage())
        old = _jobs(db)[0]
        old.status = ProcessingJobStatus.RUNNING
        old.started_at = datetime.now(UTC) - processing.WORKER_RECOVERY_DELAY - timedelta(seconds=1)
        report.status = ReportStatus.PROCESSING
        db.commit()
        retry_report(db, user, report.id)
        assert old.status == ProcessingJobStatus.FAILED
        assert _jobs(db)[-1].id != old.id
        tasks.process_annual_report.run(str(report.id), str(old.id), user.id)
    extract.assert_not_called()


@pytest.fixture
def postgres_sessions(monkeypatch):
    if getenv("FININSIGHT_PHASE5_CONTAINER_TEST") != "1":
        pytest.skip("requires the disposable Phase 5 PostgreSQL and Redis containers")
    engine = create_engine("postgresql+psycopg://postgres:phase5-test-only@127.0.0.1:15438/postgres")
    factory = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(tasks, "SessionLocal", factory)
    try:
        yield factory
    finally:
        engine.dispose()


def test_concurrent_postgres_retry_creates_one_active_attempt(postgres_sessions, monkeypatch):
    monkeypatch.setattr(tasks.process_annual_report, "apply_async", Mock())
    with postgres_sessions() as db:
        user = make_user(db)
        report = create(db, user, FakeStorage())
        report.processing_jobs[0].status = ProcessingJobStatus.FAILED
        report.status = ReportStatus.FAILED
        db.commit()
        report_id = report.id

    barrier = Barrier(2)

    def retry():
        with postgres_sessions() as db:
            # Both requests first see the failed report before competing for its lock.
            owned = db.get(Report, report_id)
            assert owned.status == ReportStatus.FAILED
            barrier.wait(timeout=5)
            try:
                retry_report(db, user, report_id, owned_report=owned)
            except ApplicationError as exc:
                return exc.status_code
            return 200

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda _: retry(), range(2)))
    assert 200 in statuses
    assert set(statuses) <= {200, 409}  # Both may recover the same unpublished row.
    with postgres_sessions() as db:
        jobs = list(db.scalars(select(ProcessingJob).where(ProcessingJob.report_id == report_id)))
        assert len(jobs) == 2
        assert sum(job.status == ProcessingJobStatus.QUEUED for job in jobs) == 1
    assert tasks.process_annual_report.apply_async.call_count == 2  # Upload and one retry.


def test_concurrent_postgres_delivery_has_one_worker_claim(postgres_sessions, monkeypatch):
    from threading import Event

    monkeypatch.setattr(tasks.process_annual_report, "apply_async", Mock())
    extraction_started = Event()
    finish_extraction = Event()

    def extract(**kwargs):
        extraction_started.set()
        assert finish_extraction.wait(timeout=10)
        return object()

    extraction = Mock(side_effect=extract)
    analysis = Mock(return_value=None)
    monkeypatch.setattr(tasks, "process_report", extraction)
    monkeypatch.setattr(tasks, "run_financial_analysis", analysis)
    with postgres_sessions() as db:
        user = make_user(db)
        report = create(db, user, FakeStorage())
        args = (str(report.id), str(report.processing_jobs[0].id), user.id)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(tasks.process_annual_report.run, *args)
        try:
            assert extraction_started.wait(timeout=5)
            pool.submit(tasks.process_annual_report.run, *args).result(timeout=5)
        finally:
            finish_extraction.set()
        first.result(timeout=5)
    extraction.assert_called_once()
    analysis.assert_called_once()


@pytest.mark.parametrize(
    ("session_fixture", "broker_url"),
    [("sessions", "memory://"), ("postgres_sessions", "redis://127.0.0.1:16379/0")],
    ids=["memory-sqlite", "redis-postgres"],
)
def test_upload_to_background_results(request, session_fixture, broker_url, monkeypatch):
    from io import BytesIO
    from time import monotonic, sleep

    from app.modules.reports.service import create_report
    from fastapi import UploadFile
    from starlette.datastructures import Headers

    class LocalStorage:
        def upload(self, path, pdf_bytes):
            self.path, self.payload = path, pdf_bytes

        def download(self, path):
            assert path == self.path
            return self.payload

    storage = LocalStorage()
    factory = request.getfixturevalue(session_fixture)
    extract = pipeline.process_report
    monkeypatch.setattr(tasks, "process_report", lambda **kwargs: extract(**kwargs, report_storage=storage))
    app = tasks.celery_app
    # Start a real Celery consumer with a local transport and a separate database session.
    # Reset the cached pool so this test cannot reach the configured Redis instance.
    old_pool = app._pool
    old_producer_pool = app.amqp._producer_pool
    old_broker, old_read, old_write = app.conf.broker_url, app.conf.broker_read_url, app.conf.broker_write_url
    monkeypatch.delenv("CELERY_BROKER_URL", raising=False)
    monkeypatch.delenv("CELERY_BROKER_READ_URL", raising=False)
    monkeypatch.delenv("CELERY_BROKER_WRITE_URL", raising=False)
    app._pool = None
    app.amqp._producer_pool = None
    app.conf.update(broker_url=broker_url, broker_read_url=broker_url, broker_write_url=broker_url)
    try:
        with start_worker(app, pool="solo", perform_ping_check=False):
            with factory() as db:
                upload = UploadFile(
                    filename="report.pdf",
                    file=BytesIO(financial_report_pdf()),
                    headers=Headers({"content-type": "application/pdf"}),
                )
                report = create_report(db, make_user(db), upload, "Infosys", "FY2025", storage)
                report_id = report.id
            deadline = monotonic() + 15
            while monotonic() < deadline:
                with factory() as db:
                    status = db.get(Report, report_id).status
                    if status != ReportStatus.PENDING and status != ReportStatus.PROCESSING:
                        break
                sleep(0.05)
            assert status == ReportStatus.COMPLETED
            with factory() as db:
                report = db.get(Report, report_id)
                assert len(report.processing_jobs) == 1
                assert report.processing_jobs[0].status == ProcessingJobStatus.SUCCEEDED
                assert report.processing_jobs[0].published_at is not None
                snapshot = report.processing_jobs[0].analysis_snapshot
                assert snapshot["profile"] == "it_services_v2"
                assert snapshot["health"]["methodology_version"] == "it_services_v2"
                assert len(snapshot["risk_assessments"]) == 7
                assert sum(snapshot["risk_assessment_counts"].values()) == 7
                assert snapshot["latest_ratio_availability"]
                assert db.scalar(select(ExtractedFinancial.id).where(ExtractedFinancial.report_id == report_id))
                assert db.scalar(
                    select(FinancialRatio.id).where(
                        FinancialRatio.report_id == report_id, FinancialRatio.is_meaningful
                    )
                )
    finally:
        app._pool = old_pool
        app.amqp._producer_pool = old_producer_pool
        app.conf.update(broker_url=old_broker, broker_read_url=old_read, broker_write_url=old_write)
