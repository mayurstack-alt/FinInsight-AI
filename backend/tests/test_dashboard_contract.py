import json
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from app.modules.auth.models import Profile
from app.modules.financial_analysis.dashboard_contract import (
    VERSION,
    build_dashboard_contract,
    load_dashboard_contract,
)
from app.modules.financial_analysis.inputs import _PRIMARY_STATEMENTS
from app.modules.financial_analysis.service import run_financial_analysis
from app.modules.pdf_processing.models import (
    ExtractionMethod,
    FinancialValue,
    PDFProcessingResult,
    StatementScope,
    StatementType,
)
from app.modules.reports.models import (
    ProcessingJob,
    ProcessingJobStatus,
    Report,
    TaskType,
)
from app.schemas.dashboard import IndicatorsResponse, RatiosResponse, RisksResponse, StatementsResponse, SummaryResponse, TrendsResponse


def test_dashboard_contract_is_owner_and_attempt_scoped(db_session):
    owner = Profile(id=uuid4())
    report = Report(
        owner=owner,
        company_name="Infosys",
        original_filename="report.pdf",
        reporting_period="FY2025",
        storage_path="dashboard-test.pdf",
        file_size=512,
    )
    db_session.add(report)
    db_session.flush()
    values = {
        "revenue": "1000.123456",
        "operating_income": "180",
        "net_income": "100",
        "current_assets": "500",
        "current_liabilities": "300",
        "total_debt": "0",
        "total_equity": "500",
        "cash_and_cash_equivalents": "80",
        "net_cash_from_operations": "120",
        "capital_expenditure": "-10",
        "net_cash_from_investing": "-32",
        "net_cash_from_financing": "20",
    }
    statements = _PRIMARY_STATEMENTS | {
        "net_cash_from_investing": "cash_flow_statement",
        "net_cash_from_financing": "cash_flow_statement",
    }
    rows = [
        FinancialValue(
            StatementType(statements[metric]),
            metric,
            metric,
            Decimal(value),
            year,
            f"31 March {year}",
            "INR",
            None,
            "crore",
            10,
            "p10-t1",
            ExtractionMethod.PDF_TEXT,
            scope=StatementScope.CONSOLIDATED,
            printed_page_number="8",
        )
        for year in ("2025", "2024")
        for metric, value in values.items()
    ]
    pdf = PDFProcessingResult(None, {}, [], [], [], rows, document_type="annual_report")

    def attempt():
        snapshot = run_financial_analysis(report.id, pdf, db_session)["snapshot"]
        job = ProcessingJob(
            report_id=report.id,
            task_type=TaskType.PDF_EXTRACTION,
            status=ProcessingJobStatus.SUCCEEDED,
            analysis_snapshot=snapshot,
            completed_at=datetime.now(UTC),
        )
        db_session.add(job)
        db_session.flush()
        return job

    original = attempt()
    result = load_dashboard_contract(
        db_session, report.id, owner.id, attempt_id=original.id
    )
    envelope = {key: result[key] for key in (
        "version", "report_id", "processing_attempt_id", "overview", "limitations"
    )}
    envelope["availability"] = "available"
    SummaryResponse.model_validate({**envelope, "health": result["health"]})
    IndicatorsResponse.model_validate({**envelope, "indicators": result["indicators"]})
    StatementsResponse.model_validate({**envelope, "statements": result["statements"]})
    RatiosResponse.model_validate({**envelope, "ratios": result["ratios"]})
    TrendsResponse.model_validate({**envelope, "trends": result["trends"]})
    RisksResponse.model_validate({**envelope, "risks": result["risks"]})
    assert (
        result["version"] == VERSION
        and result["overview"]["company_name_source"] == "user_provided"
    )
    assert result["overview"]["verified_company_name"] is None
    revenue = result["indicators"]["revenue"]
    assert Decimal(revenue["latest"]["value"]) == Decimal(10001234560)
    assert revenue["latest"]["inputs"][0]["printed_page_number"] == "8"
    assert revenue["latest"]["inputs"][0]["statement_type"] == "income_statement"
    assert revenue["year_over_year"] == {"value": "0", "unit": "percent"}
    assert result["health"]["availability"] == "complete"
    assert len(result["health"]["categories"]) == 5
    assert len(result["health"]["components"]) == 6
    assert (
        "coverage_percent" not in result["health"]
        and "coverage_percent" in result["diagnostics"]
    )
    assert sum(map(len, result["ratios"].values())) == 41
    assert result["ratios"]["profitability"][0]["formula"]
    assert len(result["risks"]["assessments"]) == 7
    assert json.loads(json.dumps(result)) == result
    assert (
        load_dashboard_contract(db_session, report.id, uuid4(), attempt_id=original.id)
        is None
    )

    pdf.values = [row for row in rows if row.reporting_period == "2025"]
    second = attempt()
    next_result = load_dashboard_contract(db_session, report.id, owner.id)
    assert next_result["processing_attempt_id"] == str(second.id)
    assert next_result["health"]["availability"] == "provisional"
    assert next_result["health"]["provisional_bounds"]
    assert next_result["indicators"]["revenue"]["previous"] is None
    assert (
        load_dashboard_contract(db_session, report.id, owner.id, attempt_id=original.id)
        == result
    )

    pdf.values = [row for row in pdf.values if row.normalized_metric_id != "total_debt"]
    attempt()
    unavailable = load_dashboard_contract(db_session, report.id, owner.id)
    assert unavailable["overview"]["technical_status"] == "completed"
    assert unavailable["health"]["availability"] == "unavailable"
    assert unavailable["indicators"]["net_cash"]["latest"]["value"] is None


def test_legacy_attempt_does_not_join_mutable_facts_or_invent_history():
    snapshot = {
        "profile": "it_services_v1",
        "overview": {"financial_year": "2025", "scope": "consolidated"},
        "health": {"overall_score": "90.26", "grade": "Strong", "status": "available"},
        "history": [
            {
                "reporting_period": "2025",
                "period_end": "2025-03-31",
                "revenue": {"value": "0", "currency": "INR"},
            },
            {
                "reporting_period": "2024",
                "period_end": "2024-12-31",
                "revenue": {"value": "10", "currency": "USD"},
            },
        ],
    }
    result = build_dashboard_contract(snapshot, uuid4(), uuid4())
    assert result["health"]["overall_score"] == "90.26"
    assert (
        result["trends"]["financial_health"][0]["methodology_version"]
        == "it_services_v1"
    )
    assert result["indicators"]["revenue"]["latest"]["value"] == "0"
    assert result["indicators"]["revenue"]["previous"] is None
    assert len(result["trends"]["revenue"]) == 2
    assert result["risks"]["counts"] is None
    assert result["diagnostics"]["legacy_snapshot"]


def test_dated_statement_evidence_can_establish_comparable_years():
    def measurements(year, amount):
        return {
            "revenue": {
                "value": amount,
                "currency": "INR",
                "basis": "reported",
                "unit": "currency_unit",
                "inputs": [],
            },
            "reported_operating_income": {
                "inputs": [{"period_label": f"March 31, {year}"}]
            },
        }

    snapshot = {
        "overview": {"financial_year": "2025", "scope": "consolidated"},
        "history": [{"reporting_period": "2025"}, {"reporting_period": "2024"}],
        "dashboard_financials": {
            "version": VERSION,
            "measurements": {
                "2025": measurements("2025", "120"),
                "2024": measurements("2024", "100"),
            },
        },
    }
    result = build_dashboard_contract(snapshot, uuid4(), uuid4())
    assert result["overview"]["verified_period_end"] == "2025-03-31"
    assert Decimal(result["indicators"]["revenue"]["year_over_year"]["value"]) == 20
    assert len(result["trends"]["revenue"]) == 1
