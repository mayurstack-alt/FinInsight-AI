from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.modules.auth.models import Profile
from app.modules.financial_analysis.inputs import Amount, FinancialInputs
from app.modules.financial_analysis.models import (
    ExtractedFinancial,
    FinancialHealthScore,
)
from app.modules.financial_analysis.resolution import resolve_disclosures
from app.modules.financial_analysis.scoring_v2 import METRICS, compute_health_score_v2
from app.modules.financial_analysis.service import run_financial_analysis
from app.modules.pdf_processing.disclosures import (
    _carrying_value_evidence,
    _dated_disclosures,
)
from app.modules.pdf_processing.models import (
    ExtractionMethod,
    FinancialValue,
    PDFProcessingResult,
    StatementScope,
    StatementType,
)
from app.modules.reports.models import Report
from sqlalchemy import select


def facts(**updates):
    current = {
        "revenue": 1050,
        "reported_operating_income": 189,
        "net_income": 126,
        "current_assets": 175,
        "current_liabilities": 100,
        "scoring_total_debt": 25,
        "total_equity": 100,
        "net_cash_from_operations": "157.5",
    } | updates
    amounts = {
        (key, "2025"): Amount(D(value), "INR")
        for key, value in current.items()
        if value is not None
    }
    amounts["revenue", "2024"] = Amount(D(1000), "INR")
    return FinancialInputs(amounts)


def assess(data, prior="2024"):
    return compute_health_score_v2(data, "2025", prior)


def test_note_reader_requires_dated_assertions_and_uses_carrying_values():
    page = SimpleNamespace(page_number=12, printed_page_number="10")
    lines = [
        "Notes forming part of Consolidated Financial Statements",
        "The carrying value of financial instruments by categories as at March 31, 2025 is as follows:",
        "(INR crore)",
        "Financial liabilities",
        "Lease liabilities - - - - 470 470",
        "Other financial liabilities 38 - - 555 11189 11782",
    ]
    rows = _carrying_value_evidence(lines, page, set())
    assert [(row.normalized_metric_id, row.value) for row in rows] == [
        ("total_lease_liabilities", D(470)),
        ("other_financial_liabilities_carrying_value", D(11782)),
    ]
    rows = _dated_disclosures(
        [
            lines[0],
            "Credit facilities of INR 800 crore as at March 31, 2025.",
            "Total funded borrowings outstanding under bank facilities were INR 120 crore as at March 31, 2025.",
            "The Group did not default on debt payments as at March 31, 2025.",
            "The Group defaulted on its debt payments on March 31, 2025.",
        ],
        page,
    )
    assert [(row.normalized_metric_id, row.value) for row in rows] == [
        ("total_funded_facility_borrowings", D(120)),
        ("payment_default", D(1)),
    ]


@pytest.mark.parametrize(
    ("revenue_delta", "score", "grade"),
    [("49.8", "80.00", "Strong"), ("49.7", "79.99", "Stable")],
)
def test_grade_uses_displayed_rounding_boundary(revenue_delta, score, grade):
    data = facts()
    data.values["revenue", "2024"] = Amount(
        D(1050) / (1 + D(revenue_delta) / 1000), "INR"
    )
    result = assess(data)
    assert (result["overall_score"], result["grade"]) == (score, grade)


def test_funded_facilities_and_hybrid_must_reconcile_with_nonoverlapping_debt():
    def fact(metric, value):
        return ExtractedFinancial(
            id=uuid4(),
            metric_id=metric,
            value=D(value),
            reporting_period="2025",
            currency="INR",
            unit_scale="unit",
            scope="consolidated",
            extraction_method="pdf_text",
            validation_status="valid",
            source_page=10,
            resolution={
                "disclosure_type": "borrowings_note",
                "accounting_basis": "reported",
            },
        )

    rows = [
        fact("total_borrowings", 20),
        fact("total_lease_liabilities", 10),
        fact("total_funded_facility_borrowings", 20),
        fact("convertible_preference_share_liability", 5),
    ]
    assert (
        resolve_disclosures(facts(scoring_total_debt=None), rows).get(
            "scoring_total_debt", "2025"
        )
        is None
    )
    debt = resolve_disclosures(
        facts(scoring_total_debt=None),
        [*rows, fact("mandatory_equity_settled_hybrid", 5)],
    ).get("scoring_total_debt", "2025")
    assert debt.value == 30
    debt = resolve_disclosures(
        facts(scoring_total_debt=None),
        [*rows, fact("cash_redeemable_hybrid_excluded_from_borrowings", 5)],
    ).get("scoring_total_debt", "2025")
    assert debt.value == 35
    data = resolve_disclosures(
        facts(scoring_total_debt=None),
        [rows[0], rows[1], fact("total_funded_facility_borrowings", 30)],
    )
    assert data.get("scoring_total_debt", "2025") is None


def test_formulas_weights_and_provisional_bounds():
    data = facts()
    result = assess(data)
    assert result["availability"] == "complete"
    assert result["overall_score"] == "80.00"
    assert result["grade"] == "Strong"
    assert [D(m["value"]) for m in result["components"].values()] == list(
        map(D, (18, 12, "1.75", ".25", 15, 5))
    )
    assert [
        D(m["weighted_contribution"]) for m in result["components"].values()
    ] == list(map(D, (12, 8, 16, 20, 20, 4)))
    result = assess(data, prior=None)
    assert result["status"] == "provisional"
    assert result["overall_score"] is result["grade"] is None
    assert result["provisional_bounds"] == {
        "lower": "76.00",
        "upper": "81.00",
        "lower_grade": "Stable",
        "upper_grade": "Strong",
    }


@pytest.mark.parametrize("metric_index", range(6))
def test_every_threshold_midpoint_and_clamp(metric_index):
    metric, _, _, top, bottom, unit, grid = METRICS[metric_index]
    thresholds = list(map(D, grid.split()))
    scores = (
        [100, 80, 60, 40, 0] if metric == "debt_to_equity" else [0, 40, 60, 80, 100]
    )
    cases = list(zip(thresholds, scores, strict=True))
    cases += [
        ((thresholds[i] + thresholds[i + 1]) / 2, (scores[i] + scores[i + 1]) / 2)
        for i in range(4)
    ]
    cases += [
        (
            thresholds[0] - D("0.01")
            if thresholds[0] != 0 or metric != "debt_to_equity"
            else D(0),
            scores[0],
        ),
        (thresholds[-1] + 1, scores[-1]),
    ]
    for x, expected in cases:
        data = facts()
        data.values[bottom, "2024" if metric == "revenue_growth" else "2025"] = Amount(
            D(100), "INR"
        )
        value = x if unit == "percent" else x * 100
        data.values[top, "2025"] = Amount(
            100 + value if metric == "revenue_growth" else value, "INR"
        )
        component = assess(data)["components"][metric]
        assert D(component["component_score"]) == D(expected), (metric, x)


def test_verified_zero_incompatible_and_unresolved_debt():
    zero = assess(facts(scoring_total_debt=0))["components"]["debt_to_equity"]
    assert zero["component_score"] == "100" and zero["verified_zero_inputs"] == [
        "scoring_total_debt:2025"
    ]
    data = facts(scoring_total_debt=None)
    data.rejected["scoring_total_debt", "2025"] = {
        "lease_total_verified_borrowings_incomplete"
    }
    result = assess(data)
    assert result["status"] == "unavailable" and result["coverage_percent"] == "75"
    assert result["components"]["debt_to_equity"]["input_issues"]
    data.values["scoring_total_debt", "2025"] = Amount(D(25), "USD")
    assert (
        assess(data)["components"]["debt_to_equity"]["reason"]
        == "incompatible_currencies"
    )
    data = facts()
    data.dated_periods = {"2025": date(2025, 3, 31), "2024": date(2024, 12, 31)}
    assert (
        assess(data)["components"]["revenue_growth"]["reason"]
        == "incompatible_reporting_periods"
    )


@pytest.mark.parametrize(
    ("updates", "cap", "domains"),
    [
        (
            {"reported_operating_income": -1, "net_income": -1},
            "59.99",
            {"profitability"},
        ),
        ({"net_cash_from_operations": -1}, "59.99", {"cash_flow_quality"}),
        ({"scoring_total_debt": 200}, "59.99", {"leverage"}),
        (
            {"current_assets": 99, "net_cash_from_operations": -1},
            "39.99",
            {"liquidity", "cash_flow_quality"},
        ),
        ({"total_equity": -1}, "39.99", set()),
    ],
)
def test_risk_caps(updates, cap, domains):
    result = assess(facts(**updates))
    assert result["risk_cap"] == result["overall_score"] == cap
    assert result["grade"] == ("Watch" if cap == "59.99" else "High Risk")
    assert set(result["risk_evidence"]["stressed_domains"]) == domains
    if "total_equity" in updates:
        leverage = result["components"]["debt_to_equity"]
        assert leverage["value"] is None and leverage["component_score"] == "0"
    result = assess(facts(**updates), prior=None)
    assert result["provisional_bounds"]["upper"] == cap


@pytest.mark.parametrize(
    "metric", ("payment_default", "inability_to_meet_current_obligations")
)
def test_direct_evidence_required_for_severe_events(metric):
    data = facts(**{metric: 1})
    assert assess(data)["risk_cap"] is None
    row = ExtractedFinancial(
        id=uuid4(),
        value=D(1),
        metric_id=metric,
        source_page=6,
        resolution={"disclosure_type": "verified_financial_distress"},
    )
    data.values[metric, "2025"] = Amount(D(1), source=row)
    assert assess(data)["overall_score"] == "39.99"
    data.values.pop(("scoring_total_debt", "2025"))
    result = assess(data)
    assert result["overall_score"] is result["risk_cap"] is None
    assert metric in result["risk_evidence"]["severe_conditions"]


def test_versioned_reprocessing_preserves_v1_and_rolls_back_atomically(db_session):
    report = Report(
        owner=Profile(id=uuid4()),
        company_name="Infosys",
        original_filename="report.pdf",
        storage_path="report.pdf",
        reporting_period="FY2025",
        file_size=100,
    )
    db_session.add(report)
    db_session.flush()
    historical = FinancialHealthScore(
        report_id=report.id,
        scope="consolidated",
        reporting_period="2025",
        methodology_version="it_services_v1",
        overall_score=D("90.26"),
        grade="Strong",
    )
    db_session.add(historical)
    db_session.commit()
    historical_id = historical.id
    items = {
        "revenue": (1050, "income_statement"),
        "operating_income": (189, "income_statement"),
        "net_income": (126, "income_statement"),
        "net_cash_from_operations": ("157.5", "cash_flow_statement"),
        "current_assets": (175, "balance_sheet"),
        "current_liabilities": (100, "balance_sheet"),
        "total_debt": (25, "balance_sheet"),
        "total_equity": (100, "balance_sheet"),
        "parent_equity": (10, "balance_sheet"),
    }
    rows = [
        FinancialValue(
            StatementType(statement),
            metric,
            metric,
            D(value),
            year,
            f"31 March {year}",
            "INR",
            None,
            "crore",
            10,
            "p10-t1",
            ExtractionMethod.PDF_TEXT,
            scope=StatementScope.CONSOLIDATED,
        )
        for year in ("2025", "2024")
        for metric, (value, statement) in items.items()
    ]
    rows[-len(items)].value = D(1000)
    payload = PDFProcessingResult(
        None, {}, [], [], [], rows, document_type="annual_report"
    )
    for _ in range(2):
        health = run_financial_analysis(report.id, payload, db_session)["snapshot"][
            "health"
        ]
        assert health["overall_score"] == "80.00"
        assert health["components"]["debt_to_equity"]["inputs"][1]["source_page"] == 10
        db_session.commit()
    scores = {
        s.methodology_version: s
        for s in db_session.scalars(select(FinancialHealthScore))
    }
    assert scores["it_services_v1"].id == historical_id
    assert scores["it_services_v1"].overall_score == D("90.26")
    assert scores["it_services_v2"].overall_score == D(80)
    payload.values = rows[:1]
    assert not run_financial_analysis(report.id, payload, db_session)["score_available"]
    db_session.rollback()
    assert len(list(db_session.scalars(select(FinancialHealthScore)))) == 2
