"""Stable availability labels and user-facing financial limitations."""

from app.modules.financial_analysis.it_services import SUPPORTED_ISSUER_LABELS
from app.modules.financial_analysis.ratios import RatioResult
from app.modules.financial_analysis.risk import RiskFlagResult

_MISSING = {
    "missing_input",
    "missing_value",
    "missing_financial_value",
    "missing_ratio",
    "missing_prior_period",
    "missing_reporting_period",
}
_EXTRACTION = {
    "ocr_failed",
    "unreliable_ocr",
    "unreliable_hidden_text",
    "ambiguous_reporting_headers",
    "ambiguous_ocr_numeric_spacing",
    "invalid_numeric_value",
    "table_extraction_uncertain",
    "supporting_disclosures_unreadable",
}
_INAPPLICABLE = {
    "not_applicable_no_debt_or_interest",
    "zero_interest_expense",
    "zero_denominator",
    "nonpositive_equity",
    "verified_nonpositive_equity",
    "nonpositive_net_profit",
    "financially_inapplicable_denominator",
    "zero_baseline",
    "negative_baseline",
    "loss_to_profit",
    "profit_to_loss",
    "negative_to_positive_cash_flow",
    "positive_to_negative_cash_flow",
}


def input_availability(codes: list[str]) -> str:
    if any(code in _EXTRACTION for code in codes):
        return "extraction_failed"
    if any(
        code.startswith(("incompatible_", "non_comparable"))
        or code == "unknown_currency_or_unit"
        for code in codes
    ):
        return "incompatible"
    if any(
        code in _INAPPLICABLE or code.startswith("not_applicable_") for code in codes
    ):
        return "financially_inapplicable"
    if any(
        any(
            word in code
            for word in (
                "unresolved",
                "unclassified",
                "incomplete",
                "requires_reconciliation",
                "not_disclosed_as_resolved",
            )
        )
        for code in codes
    ):
        return "unresolved_disclosure"
    return "missing_or_undisclosed" if not set(codes) - _MISSING else "unreliable"


def ratio_availability(ratio: RatioResult) -> str:
    if ratio.is_meaningful and ratio.value is not None:
        return "verified"
    reasons = [code for codes in ratio.input_issues.values() for code in codes]
    if ratio.reason and (not reasons or ratio.reason != "invalid_or_unreliable_input"):
        reasons.append(ratio.reason)
    return input_availability(reasons)


def limitation_messages(
    health: dict,
    ratios: list[RatioResult],
    risks: list[RiskFlagResult],
    period: str | None,
    outcome: str,
) -> list[str]:
    if outcome == "unsupported":
        supported = ", ".join(SUPPORTED_ISSUER_LABELS)
        return [
            f"This report is outside the supported five-company IT services MVP scope ({supported})."
        ]
    messages = []
    if outcome == "insufficient_data":
        messages.append(
            "The report was processed, but there was too little verified financial data to calculate ratios."
        )
    status = health["status"]
    if status == "provisional" and health.get("provisional_bounds"):
        messages.append(
            "A provisional health score range is available because comparable prior-year revenue could not be established."
        )
    elif status == "provisional":
        messages.append(
            "The financial health score is provisional because some financial inputs could not be verified."
        )
    elif status == "unavailable":
        leverage = health.get("components", {}).get("debt_to_equity", {})
        if (
            any(
                key.startswith("scoring_total_debt:")
                for key in leverage.get("input_issues", {})
            )
            and period
        ):
            messages.append(
                "The financial health score is unavailable because the company's total debt could not be verified."
            )
        else:
            messages.append(
                "The financial health score is unavailable because required financial evidence could not be verified."
            )
    interest = next(
        (
            r
            for r in ratios
            if r.reporting_period == period and r.ratio_id == "interest_coverage"
        ),
        None,
    )
    if interest and ratio_availability(interest) != "verified":
        if interest.reason == "not_applicable_no_debt_or_interest":
            messages.append(
                "Interest coverage is inapplicable because verified debt and interest expense are both zero."
            )
        elif any(key.startswith("interest_expense:") for key in interest.input_issues):
            messages.append(
                "Interest coverage could not be assessed because debt-related interest expenses could not be verified."
            )
        else:
            messages.append(
                "Interest coverage is unavailable for this reporting period."
            )
    for risk in risks:
        if risk.state != "not_assessed":
            continue
        if risk.rule_id == "collection_risk" and risk.reason in {
            "insufficient_historical_periods",
            "incompatible_reporting_periods",
        }:
            messages.append(
                "Collection risk could not be assessed because sufficient comparable historical data was unavailable."
            )
        else:
            messages.append(
                f"{risk.title} could not be assessed because the required financial evidence was unavailable or incompatible."
            )
    return messages
