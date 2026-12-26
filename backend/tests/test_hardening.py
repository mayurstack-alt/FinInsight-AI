"""Concise regression tests for H1–H5 production-readiness hardening fixes."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from app.config import Settings
from app.core import rate_limit
from app.modules.auth.models import Profile
from app.modules.financial_analysis.dashboard_contract import (
    build_dashboard_contract,
    load_recent_dashboard_contracts,
)
from app.modules.financial_analysis.inputs import Amount, FinancialInputs
from app.modules.financial_analysis.it_services import supported_issuer
from app.modules.financial_analysis.models import (
    ExtractedFinancial,
    FinancialHealthScore,
    FinancialRatio,
)
from app.modules.financial_analysis.ratios import compute_all_ratios
from app.modules.financial_analysis.risk import assess_risks
from app.modules.financial_analysis.service import (
    _bounded_decimal,
    run_financial_analysis,
)
from app.modules.pdf_processing import tables as tables_mod
from app.modules.pdf_processing.detection import _statement_evidence
from app.modules.pdf_processing.models import (
    ExtractionMethod,
    FinancialValue,
    PageText,
    PDFProcessingResult,
    StatementDetection,
    StatementScope,
    StatementType,
)
from app.modules.pdf_processing.normalization import _unit_scale
from app.modules.reports.models import (
    ProcessingJob,
    ProcessingJobStatus,
    Report,
    ReportStatus,
    TaskType,
)
from app.modules.reports.service import purge_expired_deleted_reports
from app.modules.reports.validation import validate_and_read_pdf_upload
from app.modules.storage import service as storage_service
from app.modules.storage.service import ReportStorage, StorageOperationError
from app.schemas.auth import UserProfileUpdateRequest
from fastapi import UploadFile
from pydantic import ValidationError
from starlette.requests import Request

from tests.pdf_samples import minimal_pdf


def test_sec01_avatar_url_validation(monkeypatch) -> None:
    assert UserProfileUpdateRequest(avatar_url="https://cdn.example.com/a.png").avatar_url == "https://cdn.example.com/a.png"
    assert UserProfileUpdateRequest(avatar_url="").avatar_url == ""
    assert UserProfileUpdateRequest(avatar_url=None).avatar_url is None
    for unsafe in ("javascript:alert(1)", "data:text/html,hi", "ftp://example.com/a.png", "https://user:pass@example.com/a.png"):
        with pytest.raises(ValidationError):
            UserProfileUpdateRequest(avatar_url=unsafe)
    monkeypatch.setattr(
        "app.schemas.auth.get_settings",
        lambda: SimpleNamespace(environment="production"),
    )
    with pytest.raises(ValidationError):
        UserProfileUpdateRequest(avatar_url="http://example.com/a.png")


def test_sec03_production_config_fails_fast_without_leaking_secrets() -> None:
    with pytest.raises(ValueError) as exc_info:
        Settings(
            _env_file=None,
            environment="production",
            supabase_url="http://insecure.example.com",
            supabase_publishable_key="secret-pub-should-not-leak",
            supabase_service_role_key=None,
            database_url="postgresql+psycopg://postgres:postgres@localhost:5432/fininsight",
            redis_url="redis://localhost:6379/0",
            frontend_origins="*",
        )
    message = str(exc_info.value)
    assert "secret-pub-should-not-leak" not in message
    assert "SUPABASE_SERVICE_ROLE_KEY" in message
    assert "DATABASE_URL" in message
    assert "REDIS_URL" in message
    assert "FRONTEND_ORIGINS" in message


@pytest.mark.asyncio
async def test_sec04_trusted_proxy_ip_resolution(monkeypatch) -> None:
    settings_obj = Settings(
        _env_file=None,
        trusted_proxy_ips="10.0.0.0/8",
    )
    monkeypatch.setattr(rate_limit, "get_settings", lambda: settings_obj)

    def _req(client_host: str, xff: str | None = None) -> Request:
        headers = [(b"x-forwarded-for", xff.encode())] if xff else []
        return Request(
            {
                "type": "http",
                "method": "GET",
                "path": "/test",
                "headers": headers,
                "client": (client_host, 1234),
            }
        )

    # Untrusted direct client cannot spoof X-Forwarded-For.
    assert await rate_limit._ip_identifier(_req("203.0.113.5", "198.51.100.1")) == "ip:203.0.113.5"
    # Trusted proxy strips spoofed left-most entry and picks right-most untrusted client.
    assert await rate_limit._ip_identifier(_req("10.1.2.3", "1.1.1.1, 198.51.100.9, 10.0.0.5")) == "ip:198.51.100.9"


def test_sec06_storage_logs_omit_raw_provider_errors(caplog) -> None:
    client = MagicMock()
    bucket = MagicMock()
    bucket.upload.side_effect = RuntimeError("https://secret.supabase.co/token=abc123")
    client.storage.get_bucket.return_value = SimpleNamespace(
        public=False, file_size_limit=25 * 1024 * 1024, allowed_mime_types=["application/pdf"]
    )
    client.storage.from_.return_value = bucket
    with pytest.raises(StorageOperationError):
        ReportStorage(client).upload("u/r/f.pdf", b"%PDF-1.4")
    assert "abc123" not in caplog.text
    assert "secret.supabase.co" not in caplog.text


def test_biz01_supported_issuer_normalization() -> None:
    assert supported_issuer("Tata Consultancy Services Ltd.")
    assert supported_issuer("HCL Technologies Private Limited")
    assert supported_issuer("TechM")
    assert supported_issuer("Infosys Limited")
    assert not supported_issuer("LTIMindtree Limited")


def test_biz02_debt_to_equity_and_debt_stress_boundary() -> None:
    data = FinancialInputs(
        values={
            ("scoring_total_debt", "2026"): Amount(Decimal(200), "INR"),
            ("total_debt", "2026"): Amount(Decimal(100), "INR"),
            ("total_equity", "2026"): Amount(Decimal(100), "INR"),
            ("parent_equity", "2026"): Amount(Decimal(50), "INR"),
            ("ebit", "2026"): Amount(Decimal(10), "INR"),
            ("interest_expense", "2026"): Amount(Decimal(10), "INR"),
        }
    )
    ratios = compute_all_ratios(data, "consolidated", ["2026"])
    by_id = {r.ratio_id: r for r in ratios}
    assert by_id["debt_to_equity"].value == Decimal(2)
    risks = {r.rule_id: r for r in assess_risks(data, ratios, "2026", None, ["2026"])}
    assert risks["debt_stress"].state == "detected"


def test_biz03_score_period_aligns_with_latest_and_flags_mismatch(db_session) -> None:
    owner_id = uuid4()
    db_session.add(Profile(id=owner_id))
    db_session.flush()
    report = Report(
        user_id=owner_id,
        company_name="Infosys",
        reporting_period="FY2026",
        original_filename="infy.pdf",
        storage_path=f"{owner_id}/infy.pdf",
        file_size=100,
        status=ReportStatus.PROCESSING,
    )
    db_session.add(report)
    db_session.flush()
    values = [
        FinancialValue(
            StatementType.INCOME_STATEMENT, "revenue", "revenue", Decimal(1000), "2025", "31 March 2025",
            "INR", None, "crore", 1, "p1-t1", ExtractionMethod.PDF_TEXT, scope=StatementScope.CONSOLIDATED,
        ),
        FinancialValue(
            StatementType.INCOME_STATEMENT, "net_income", "net_income", Decimal(200), "2025", "31 March 2025",
            "INR", None, "crore", 1, "p1-t1", ExtractionMethod.PDF_TEXT, scope=StatementScope.CONSOLIDATED,
        ),
    ]
    result = run_financial_analysis(
        report.id,
        PDFProcessingResult(None, {}, [], [], [], values, document_type="annual_report"),
        db_session,
    )
    assert "period_mismatch" in result["warning_codes"]
    assert result["snapshot"]["health"]["reporting_period"] == "2025"


def test_biz05_and_biz06_detection_evidence_and_unit_scale() -> None:
    evidence, accepted = _statement_evidence("Balance Sheet\nTotal Assets\nTotal Equity\nAs at 31 March 2025", StatementType.BALANCE_SHEET)
    assert accepted and "reporting_period" in evidence
    assert _unit_scale("Amounts in Indian Rupees, in crores") == "crore"
    assert _unit_scale("Amounts in millions and crores") is None


def test_biz07_trend_limitation_not_in_health_limitations() -> None:
    snapshot = {
        "profile": "it_services_v2",
        "overview": {"company_name": "Infosys", "financial_year": "2025", "scope": "consolidated", "analysis_outcome": "available"},
        "health": {"overall_score": "90.00", "grade": "Strong", "status": "available", "methodology_version": "it_services_v2"},
        "history": [{"reporting_period": "2025", "period_end": "2025-03-31", "revenue": {"value": "100", "currency": "INR"}}],
    }
    contract = build_dashboard_contract(snapshot, uuid4(), uuid4())
    assert contract["trends"]["limitations"]
    assert contract["health"]["limitations"] == []


def test_biz08_table_extraction_isolates_page_error(monkeypatch) -> None:
    class FakePage:
        def __init__(self, fail: bool) -> None:
            self.fail = fail

        def extract_text(self) -> str:
            if self.fail:
                raise RuntimeError("corrupt page")
            return "Year ended 2025"

        def find_tables(self, table_settings=None):
            return []

        def extract_words(self):
            return []

    class FakePdf:
        def __init__(self):
            self.pages = [FakePage(fail=True), FakePage(fail=False)]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(tables_mod.pdfplumber, "open", lambda _buf: FakePdf())
    pages = [
        PageText(1, "p1", 10, False, False),
        PageText(2, "p2", 10, False, False),
    ]
    stmts = [StatementDetection(StatementType.INCOME_STATEMENT, [1, 2], 1, 2, 0.9, scope=StatementScope.CONSOLIDATED, statement_id="s1")]
    _tables, warnings = tables_mod.extract_financial_tables(b"%PDF-1.4", pages, stmts)
    assert any(w.code == "table_extraction_failed" and w.page_number == 1 for w in warnings)
    assert any(w.code == "no_financial_table_found" and w.page_number == 2 for w in warnings)


def test_perf01_and_rel02_attempt_isolation_overflow_and_purge(db_session) -> None:
    owner_id = uuid4()
    db_session.add(Profile(id=owner_id))
    db_session.flush()
    report = Report(
        user_id=owner_id,
        company_name="Infosys",
        reporting_period="FY2025",
        original_filename="infy.pdf",
        storage_path=f"{owner_id}/infy2.pdf",
        file_size=100,
        status=ReportStatus.COMPLETED,
    )
    db_session.add(report)
    db_session.flush()
    job1 = ProcessingJob(
        report_id=report.id,
        task_type=TaskType.PDF_EXTRACTION,
        status=ProcessingJobStatus.SUCCEEDED,
        completed_at=datetime.now(UTC) - timedelta(hours=2),
        analysis_snapshot={"overview": {"financial_year": "2024"}, "health": {"overall_score": "70.00", "grade": "Stable", "status": "available"}},
    )
    job2 = ProcessingJob(
        report_id=report.id,
        task_type=TaskType.PDF_EXTRACTION,
        status=ProcessingJobStatus.SUCCEEDED,
        completed_at=datetime.now(UTC) - timedelta(hours=1),
        analysis_snapshot={"overview": {"financial_year": "2025"}, "health": {"overall_score": "90.00", "grade": "Strong", "status": "available"}},
    )
    db_session.add_all([job1, job2])
    db_session.flush()

    recent = load_recent_dashboard_contracts(db_session, [report.id], owner_id)
    assert recent[report.id]["processing_attempt_id"] == str(job2.id)

    huge = Decimal("1e30")
    assert _bounded_decimal(huge, 25, 6) == (None, True)
    assert _bounded_decimal(Decimal("NaN"), 25, 6) == (None, True)
    assert _bounded_decimal(Decimal("Infinity"), 25, 6) == (None, True)

    for job in (job1, job2):
        run_financial_analysis(
            report.id,
            PDFProcessingResult(
                None,
                {},
                [],
                [],
                [],
                [
                    FinancialValue(
                        StatementType.INCOME_STATEMENT,
                        "revenue",
                        "revenue",
                        huge if job is job2 else Decimal(100),
                        "2025",
                        "31 March 2025",
                        "INR",
                        None,
                        "crore",
                        1,
                        "p1-t1",
                        ExtractionMethod.PDF_TEXT,
                        scope=StatementScope.CONSOLIDATED,
                    )
                ],
                document_type="annual_report",
            ),
            db_session,
            processing_job_id=job.id,
        )
    db_session.commit()
    ef_rows = db_session.query(ExtractedFinancial).filter_by(report_id=report.id).all()
    assert {r.processing_job_id for r in ef_rows} == {job1.id, job2.id}
    assert any(r.processing_job_id == job2.id and r.value is None and "numeric_overflow" in (r.warnings or "") for r in ef_rows)

    report.deleted_at = datetime.now(UTC) - timedelta(days=45)
    report.storage_deleted_at = datetime.now(UTC) - timedelta(days=45)
    db_session.commit()
    assert purge_expired_deleted_reports(db_session, retention_days=30) == 1
    assert db_session.query(ExtractedFinancial).filter_by(report_id=report.id).count() == 0
    assert db_session.query(FinancialRatio).filter_by(report_id=report.id).count() == 0
    assert db_session.query(FinancialHealthScore).filter_by(report_id=report.id).count() == 0


def test_rel01_single_read_upload_and_download_size_cap() -> None:
    pdf = minimal_pdf()
    upload = UploadFile(filename="report.pdf", file=BytesIO(pdf), headers={"content-type": "application/pdf"})
    meta, payload = validate_and_read_pdf_upload(upload, max_size_bytes=len(pdf) + 1024)
    assert meta.size == len(pdf)
    assert payload == pdf

    client = MagicMock()
    bucket = MagicMock()
    bucket.info.return_value = {"metadata": {"size": 100}}
    client.storage.get_bucket.return_value = SimpleNamespace(
        public=False, file_size_limit=25 * 1024 * 1024, allowed_mime_types=["application/pdf"]
    )
    client.storage.from_.return_value = bucket
    with pytest.raises(StorageOperationError) as exc_info:
        ReportStorage(client).download("u/r/big.pdf", max_bytes=50)
    assert exc_info.value.operation == "download_too_large"
    storage_service.reset_storage_client()


def test_code02_selected_method_serializes_as_string() -> None:
    page = PageText(1, "text", 4, False, False, selected_method=ExtractionMethod.OCR)
    result = PDFProcessingResult(None, {}, [page], [], [], [])
    assert result.to_dict()["pages"][0]["selected_method"] == "ocr"
