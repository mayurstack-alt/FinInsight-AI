import json
from decimal import Decimal as D
from uuid import uuid4

import pytest

from app.modules.financial_analysis.inputs import build_inputs
from app.modules.financial_analysis.models import ExtractedFinancial
from app.modules.financial_analysis.resolution import resolve_disclosures
from app.modules.pdf_processing.disclosures import _UNIT_CAPTION, _metric
from app.modules.pdf_processing.normalization import normalize_metric_label


def fact(
    metric,
    value,
    kind=None,
    *,
    unit="crore",
    currency="INR",
    year="2025",
    scope="consolidated",
    status="valid",
):
    balance = (
        "lease_liabilities" in metric
        or "borrowings" in metric
        or metric == "total_debt"
    )
    return ExtractedFinancial(
        id=uuid4(),
        metric_id=metric,
        metric_label=metric.replace("_", " "),
        statement_type="balance_sheet" if balance else "income_statement",
        source_page=12,
        source_table_ref="p12-table-1",
        scope=scope,
        reporting_period=year,
        period_label=f"March 31, {year}",
        currency=currency,
        unit_scale=unit,
        value=D(value),
        normalized_value=D(value) * {"crore": 10_000_000, "million": 1_000_000}[unit],
        validation_status=status,
        extraction_method="pdf_text",
        resolution={"disclosure_type": kind, "accounting_basis": "reported"}
        if kind
        else None,
    )


def resolve(*facts):
    return resolve_disclosures(build_inputs(list(facts)), facts)


def test_primary_operating_profit_wins_and_management_earnings_cannot_become_ebitda():
    primary = fact("operating_income", 100)
    review = fact("operating_income", 125, "management_review")
    depreciation = fact("depreciation_amortization", 20)
    data = resolve(primary, review, depreciation)
    assert data.get("operating_income", "2025").source is primary
    assert "conflicting_support_preserved_primary" in data.resolution_warnings
    assert data.get("ebitda", "2025") is None


def test_derivations_preserve_financial_basis_and_exact_contributions():
    data = resolve(
        fact("revenue", 1000),
        fact("cost_of_revenue", 600, "function_wise_statement"),
        fact("total_operating_expenses", 180, "function_wise_statement"),
        fact("profit_before_tax", 216),
        fact("finance_costs", 18),
        fact("non_operating_other_income", 14),
        fact("depreciation_amortization", 300, "primary_income_detail", unit="million"),
    )
    assert data.get("gross_profit", "2025").value == D(4_000_000_000)
    assert data.get("operating_income", "2025").value == D(2_200_000_000)
    evidence = data.get("ebitda", "2025").evidence()
    assert evidence["metric_id"] == "ebitda"
    assert evidence["normalized_value"] == "2500000000"
    assert evidence["inputs"][1]["source_page"] == 12
    assert evidence["inputs"][1]["original_unit"] == "million"
    json.dumps(evidence)


@pytest.mark.parametrize(("borrowings", "expected"), [(0, 15), (7, 22), (None, None)])
def test_debt_uses_verified_borrowings_and_leases_once(borrowings, expected):
    rows = [
        fact("revenue", 1000),
        fact("current_lease_liabilities", 3, "balance_sheet_detail"),
        fact("non_current_lease_liabilities", 12, "balance_sheet_detail"),
        fact("total_lease_liabilities", 15, "lease_note"),
    ]
    if borrowings is not None:
        rows.append(fact("total_borrowings", borrowings, "borrowings_note"))
    data = resolve(*rows)
    debt = data.get("total_debt", "2025")
    assert (debt.value / D(10_000_000) if debt else None) == expected


@pytest.mark.parametrize(
    "incompatible",
    [
        {"currency": "USD"},
        {"year": "2024"},
        {"scope": "standalone"},
        {"status": "invalid"},
    ],
)
def test_incompatible_components_do_not_establish_debt(incompatible):
    data = resolve(
        fact("revenue", 1000),
        fact("total_borrowings", 5, "balance_sheet_detail"),
        fact("total_lease_liabilities", 12, "lease_note", **incompatible),
    )
    assert data.get("total_debt", "2025") is None


def test_interest_excludes_tax_and_requires_complete_classification():
    rows = [
        fact("revenue", 1000),
        fact("lease_interest", 6, "finance_cost_note"),
        fact("borrowing_interest", 0, "finance_cost_note"),
        fact("tax_interest", 2, "finance_cost_note"),
    ]
    assert resolve(*rows).get("interest_expense", "2025").value == 60_000_000
    assert (
        resolve(*rows, fact("unclassified_interest", 5, "finance_cost_note")).get(
            "interest_expense", "2025"
        )
        is None
    )
    assert resolve(rows[0], rows[1]).get("interest_expense", "2025") is None


def test_investment_eligibility_and_gross_profit_require_positive_evidence():
    assert (
        _metric("Mutual fund units (quoted)", "investment_note", "current_investments")
        == "quoted_current_funds"
    )
    assert (
        _metric(
            "Restricted short-term liquid investments",
            "investment_note",
            "current_investments",
        )
        is None
    )
    assert (
        _metric(
            "Unrestricted short-term liquid investments excluding cash and cash equivalents",
            "investment_note",
            "current_investments",
        )
        == "eligible_liquid_investments"
    )
    assert normalize_metric_label("Total liabilities") != "total_debt"
    data = resolve(
        fact("revenue", 1000), fact("quoted_current_funds", 4, "investment_note")
    )
    assert data.get("gross_profit", "2025") is None
    assert "investment_eligibility_or_restrictions_unresolved" in data.issues(
        "eligible_liquid_investments", "2025"
    )


def test_unit_caption_with_long_share_data_exception():
    caption = "(In ₹ crore, except equity share and per equity share data)"
    assert _UNIT_CAPTION.findall(caption) == [caption]
