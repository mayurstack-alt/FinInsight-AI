"""Deterministic numerical risk rules for the IT services MVP."""

from dataclasses import dataclass, field
from decimal import Decimal
from itertools import pairwise

from app.modules.financial_analysis.inputs import Amount, FinancialInputs, as_inputs
from app.modules.financial_analysis.it_services import RISK_THRESHOLDS
from app.modules.financial_analysis.periods import ordered_years
from app.modules.financial_analysis.ratios import RatioResult

_RULES = {
    "negative_net_profit": (
        "High",
        "Negative Net Profit",
        "A net loss reduces the earnings available to absorb financial setbacks.",
    ),
    "declining_operating_margin": (
        "Medium",
        "Declining Operating Margin",
        "Less operating profit is retained from each unit of revenue.",
    ),
    "current_ratio_below_1": (
        "High",
        "Liquidity Risk",
        "Reported current assets cover less of the company's near-term liabilities.",
    ),
    "debt_stress": (
        "Medium",
        "Debt Stress",
        "High leverage and weak interest coverage reduce the cushion for servicing debt.",
    ),
    "earnings_quality_concern": (
        "High",
        "Earnings Quality Concern",
        "Reported profit did not generate positive operating cash flow in this period.",
    ),
    "collection_risk": (
        "Medium",
        "Collection Risk",
        "Longer collection periods can tie up cash in receivables.",
    ),
    "revenue_decline": (
        "High",
        "Revenue Decline",
        "Lower sales can reduce funds available to cover fixed costs and reinvest.",
    ),
}


@dataclass
class RiskFlagResult:
    rule_id: str
    severity: str
    title: str
    description: str
    metric_ids: list[str] = field(default_factory=list)
    metric_values: dict[str, Decimal | None] = field(default_factory=dict)
    thresholds: dict[str, Decimal | int] = field(default_factory=dict)
    inputs: list[Amount] = field(default_factory=list)
    reporting_period: str | None = None
    state: str = "detected"
    reason: str | None = None
    input_issues: dict[str, list[str]] = field(default_factory=dict)
    implications: str | None = None


def assess_risks(
    financials: FinancialInputs | dict[str, dict[str, Decimal | None]],
    ratios: list[RatioResult],
    latest_period: str | None,
    prior_period: str | None,
    all_periods: list[str],
    *,
    thresholds: dict[str, dict[str, Decimal | int]] = RISK_THRESHOLDS,
    unavailable_reason: str | None = None,
) -> list[RiskFlagResult]:
    data = as_inputs(financials)
    lookup = {(r.ratio_id, r.reporting_period): r for r in ratios}
    assessments = []

    def assess(rule, facts=(), metrics=(), *, reason=None, evaluate):
        severity, title, implication = _RULES[rule]
        evidence = []
        issues = {}
        values = {}
        required = set(facts)
        for key in facts:
            amount = data.get(key, latest_period) if latest_period else None
            if amount is None:
                issues[f"{key}:{latest_period or 'unknown'}"] = (
                    data.issues(key, latest_period)
                    if latest_period
                    else ["missing_reporting_period"]
                )
            else:
                evidence.append(amount)
                values[key] = amount.value
        used_ratios = []
        for alias, metric, period in metrics:
            ratio = lookup.get((metric, period))
            if ratio:
                evidence.extend(ratio.inputs)
                required.update(ratio.numerator_ids + ratio.denominator_ids)
            else:
                required.add(metric)
            if ratio is None or not ratio.is_meaningful or ratio.value is None:
                issues[f"{metric}:{period or 'unknown'}"] = [
                    (ratio.reason if ratio else None) or "missing_ratio"
                ]
                if ratio:
                    issues.update(ratio.input_issues)
            else:
                used_ratios.append(ratio)
                values[alias] = ratio.value

        reason = unavailable_reason or reason
        if not reason and issues:
            reason = "financial_inputs_unavailable"
        currencies = {a.currency for a in evidence if a.currency}
        currencies.update(r.currency for r in used_ratios if r.currency)
        scopes = {r.scope for r in used_ratios}
        scopes.update(a.source.scope for a in evidence if a.source)
        if not reason and (len(currencies) > 1 or len(scopes) > 1):
            reason = (
                "incompatible_currencies"
                if len(currencies) > 1
                else "incompatible_statement_scope"
            )
        if (
            not reason
            and len({a.end_date for a in evidence if a.end_date}) > 1
            and rule == "earnings_quality_concern"
        ):
            reason = "incompatible_reporting_periods"

        state = "not_assessed"
        description = f"{title} could not be assessed."
        if not reason:
            triggered, description = evaluate(values, thresholds[rule])
            state = "detected" if triggered else "not_detected"
            if not triggered:
                description = f"{title} was not detected under this rule."
        references = list(dict.fromkeys(evidence))
        assessments.append(
            RiskFlagResult(
                rule,
                severity,
                title,
                description,
                sorted(required | {a.source.metric_id for a in references if a.source}),
                values,
                thresholds[rule],
                references,
                latest_period,
                state,
                reason,
                issues,
                implication if state == "detected" else None,
            )
        )

    def check_profit(v, limit):
        return (
            v["net_income"] < limit["net_income_below"],
            f"Net profit was {v['net_income']:f} in reporting-currency units in {latest_period}, a net loss.",
        )

    def check_margin(v, limit):
        decline = v["prior_operating_margin"] - v["latest_operating_margin"]
        v["decline_pp"] = decline
        return (
            decline > limit["decline_pp_above"],
            f"Operating margin fell by {decline:.2f} percentage points from {prior_period} to {latest_period}.",
        )

    def check_liquidity(v, limit):
        return (
            v["current_ratio"] < limit["current_ratio_below"],
            f"Current ratio was {v['current_ratio']:.2f}× in {latest_period}, below the {limit['current_ratio_below']}× threshold.",
        )

    def check_debt(v, limit):
        return (
            v["debt_to_equity"] >= limit["debt_to_equity_above"]
            and v["interest_coverage"] < limit["interest_coverage_below"],
            f"Debt-to-equity was {v['debt_to_equity']:.2f}× (threshold >= {limit['debt_to_equity_above']}×) and interest coverage was {v['interest_coverage']:.2f}× (threshold < {limit['interest_coverage_below']}×) in {latest_period}.",
        )

    def check_earnings(v, limit):
        return (
            v["net_income"] > limit["net_income_above"]
            and v["net_cash_from_operations"] < limit["operating_cash_flow_below"],
            f"In {latest_period}, net profit was positive and operating cash flow was negative.",
        )

    def check_collection(v, _limit):
        series = ", ".join(
            f"{year} at {v[f'receivable_days_{year}']:.1f} days"
            for year in reversed(window)
        )
        return all(
            a > b for a, b in pairwise(v.values())
        ), f"Receivable days increased across {minimum} consecutive years ({series})."

    def check_growth(v, limit):
        return (
            v["revenue_growth"] < limit["revenue_growth_below"],
            f"Revenue growth was {v['revenue_growth']:.2f}% in {latest_period} compared with {prior_period}.",
        )

    comparison_reason = (
        "missing_prior_period"
        if not prior_period
        else "incompatible_reporting_periods"
        if not latest_period or not data.comparable(latest_period, prior_period)
        else None
    )
    assess("negative_net_profit", facts=("net_income",), evaluate=check_profit)
    assess(
        "declining_operating_margin",
        metrics=(
            ("latest_operating_margin", "operating_profit_margin", latest_period),
            ("prior_operating_margin", "operating_profit_margin", prior_period),
        ),
        reason=comparison_reason,
        evaluate=check_margin,
    )
    assess(
        "current_ratio_below_1",
        metrics=(("current_ratio", "current_ratio", latest_period),),
        evaluate=check_liquidity,
    )
    assess(
        "debt_stress",
        metrics=(
            (key, key, latest_period) for key in ("debt_to_equity", "interest_coverage")
        ),
        evaluate=check_debt,
    )
    assess(
        "earnings_quality_concern",
        facts=("net_income", "net_cash_from_operations"),
        evaluate=check_earnings,
    )

    minimum = int(thresholds["collection_risk"]["minimum_consecutive_periods"])
    window = ordered_years(all_periods)[:minimum]
    collection_reason = None
    if minimum < 3 or len(window) < minimum or not window or window[0] != latest_period:
        collection_reason = "insufficient_historical_periods"
    elif not all(data.comparable(a, b) for a, b in pairwise(window)):
        collection_reason = "incompatible_reporting_periods"
    else:
        methods = {
            "closing_balance_approximation" in ratio.assumptions
            for year in window
            if (ratio := lookup.get(("receivable_days", year))) and ratio.is_meaningful
        }
        if len(methods) > 1:
            collection_reason = "incompatible_receivable_days_methods"
    assess(
        "collection_risk",
        metrics=(
            (f"receivable_days_{year}", "receivable_days", year) for year in window
        ),
        reason=collection_reason,
        evaluate=check_collection,
    )
    assess(
        "revenue_decline",
        metrics=(("revenue_growth", "revenue_growth", latest_period),),
        reason=comparison_reason,
        evaluate=check_growth,
    )
    return assessments


def detect_risks(
    financials: FinancialInputs | dict[str, dict[str, Decimal | None]],
    ratios: list[RatioResult],
    latest_period: str,
    prior_period: str | None,
    all_periods: list[str],
    *,
    thresholds: dict[str, dict[str, Decimal | int]] = RISK_THRESHOLDS,
) -> list[RiskFlagResult]:
    """Compatibility entry point for callers that only consume detected flags."""
    return [
        item
        for item in assess_risks(
            financials,
            ratios,
            latest_period,
            prior_period,
            all_periods,
            thresholds=thresholds,
        )
        if item.state == "detected"
    ]
