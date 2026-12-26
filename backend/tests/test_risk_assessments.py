from datetime import date
from decimal import Decimal as D
from uuid import uuid4

from app.modules.financial_analysis.availability import (
    input_availability,
    limitation_messages,
    ratio_availability,
)
from app.modules.financial_analysis.inputs import Amount, FinancialInputs, build_inputs
from app.modules.financial_analysis.models import ExtractedFinancial
from app.modules.financial_analysis.ratios import RatioResult, compute_all_ratios
from app.modules.financial_analysis.risk import assess_risks, detect_risks


def by_rule(data, ratios=(), years=("2026", "2025")):
    return {
        r.rule_id: r
        for r in assess_risks(
            data,
            list(ratios),
            years[0],
            years[1] if len(years) > 1 else None,
            list(years),
        )
    }


def test_missing_zero_and_detected_loss_are_distinct():
    data = FinancialInputs()
    assert len(by_rule(data)) == 7
    assert {r.state for r in by_rule(data).values()} == {"not_assessed"}
    data.values["net_income", "2026"] = Amount(D(0), "INR")
    assert by_rule(data)["negative_net_profit"].state == "not_detected"
    row = ExtractedFinancial(
        id=uuid4(),
        reporting_period="2026",
        scope="consolidated",
        metric_id="net_income",
        value=D(-2),
        source_page=167,
    )
    data.values["net_income", "2026"] = Amount(D(-2), "INR", source=row)
    result = detect_risks(data, [], "2026", "2025", ["2026", "2025"])[0]
    assert result.state == "detected" and result.severity == "High"
    assert result.thresholds == {"net_income_below": D(0)}
    assert result.inputs[0].evidence()["source_page"] == 167
    assert result.implications


def test_incompatible_history_currency_and_unknown_unit_prevent_assessment():
    data = FinancialInputs(
        values={
            ("net_income", "2026"): Amount(D(20), "USD"),
            ("net_cash_from_operations", "2026"): Amount(D(-2), "INR"),
        },
        dated_periods={"2026": date(2026, 3, 31), "2025": date(2025, 12, 31)},
    )
    current_asset = ExtractedFinancial(
        reporting_period="2026",
        statement_type="balance_sheet",
        metric_id="current_assets",
        value=D(50),
        normalized_value=None,
        currency="INR",
        unit_scale="unknown",
        validation_status="valid",
    )
    data.rejected.update(build_inputs([current_asset]).rejected)
    ratios = compute_all_ratios(data, "consolidated", ["2026", "2025"])
    assessed = by_rule(data, ratios)
    assert assessed["revenue_decline"].reason == "incompatible_reporting_periods"
    assert assessed["earnings_quality_concern"].reason == "incompatible_currencies"
    assert assessed["current_ratio_below_1"].input_issues["current_assets:2026"] == [
        "unknown_currency_or_unit"
    ]
    assert input_availability(["unknown_currency_or_unit"]) == "incompatible"


def test_same_debt_rule_requires_both_inputs_even_when_leverage_is_low():
    ratio = RatioResult(
        "debt_to_equity", "leverage", "Debt", D("0.1"), "times", "2026", "consolidated"
    )
    interest = RatioResult(
        "interest_coverage",
        "leverage",
        "Interest",
        None,
        "times",
        "2026",
        "consolidated",
        is_meaningful=False,
        reason="invalid_or_unreliable_input",
        input_issues={
            "interest_expense:2026": ["interest_components_incomplete_or_unclassified"]
        },
    )
    risk = by_rule({}, [ratio, interest])["debt_stress"]
    assert risk.state == "not_assessed" and risk.metric_values == {
        "debt_to_equity": D("0.1")
    }
    assert ratio_availability(interest) == "unresolved_disclosure"
    assert input_availability(["ocr_failed"]) == "extraction_failed"
    assert input_availability(["zero_denominator"]) == "financially_inapplicable"
    assert input_availability(["missing_input"]) == "missing_or_undisclosed"
    health = {
        "status": "unavailable",
        "components": {
            "debt_to_equity": {
                "input_issues": {"scoring_total_debt:2026": ["missing_input"]}
            }
        },
    }
    messages = limitation_messages(
        health,
        [interest],
        list(by_rule({}, [ratio, interest]).values()),
        "2026",
        "partial",
    )
    assert any("total debt could not be verified" in m for m in messages)
    assert any("debt-related interest expenses" in m for m in messages)
    assert any("sufficient comparable historical data" in m for m in messages)
    assert (
        "provisional health score range"
        in limitation_messages(
            {
                "status": "provisional",
                "provisional_bounds": {"lower": "76", "upper": "81"},
            },
            [],
            [],
            "2026",
            "partial",
        )[0]
    )
