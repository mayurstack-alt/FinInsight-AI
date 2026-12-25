"""Risk detection engine for Phase 7 financial analysis.

Implements 7 rule-based financial warning indicators:
1. negative_net_profit (High)
2. declining_operating_margin (Medium)
3. current_ratio_below_1 (High)
4. debt_stress (Medium)
5. earnings_quality_concern (High)
6. collection_risk (Medium)
7. revenue_decline (High)

Deterministic evaluation against numerical thresholds and trend signals.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from app.modules.financial_analysis.ratios import RatioResult


@dataclass
class RiskFlagResult:
    rule_id: str
    severity: str  # "Low", "Medium", "High"
    title: str
    description: str
    metric_ids: list[str] = field(default_factory=list)
    metric_values: dict[str, Decimal | None] = field(default_factory=dict)


def _get_ratio_value(
    ratios: list[RatioResult], ratio_id: str, period: str
) -> Decimal | None:
    """Fetch a computed ratio's value by ratio_id and period.
    Returns None if not found or is_meaningful is False.
    """
    for r in ratios:
        if r.ratio_id == ratio_id and r.reporting_period == period and r.is_meaningful:
            return r.value
    return None


def _get_metric(
    financials: dict[str, dict[str, Decimal | None]], metric_id: str, period: str
) -> Decimal | None:
    return financials.get(metric_id, {}).get(period)


# ---------------------------------------------------------------------------
# Individual Risk Rules
# ---------------------------------------------------------------------------


def _check_negative_net_profit(
    financials: dict[str, dict[str, Decimal | None]],
    latest_period: str,
) -> RiskFlagResult | None:
    net_income = _get_metric(financials, "net_income", latest_period)
    if net_income is None:
        return None

    if net_income < Decimal("0"):
        return RiskFlagResult(
            rule_id="negative_net_profit",
            severity="High",
            title="Negative Net Profit",
            description=(
                f"Net income of {net_income} indicates the company is operating at a net loss "
                f"in period {latest_period}."
            ),
            metric_ids=["net_income"],
            metric_values={"net_income": net_income},
        )
    return None


def _check_declining_operating_margin(
    ratios: list[RatioResult],
    latest_period: str,
    prior_period: str | None,
) -> RiskFlagResult | None:
    if not prior_period:
        return None

    latest_margin = _get_ratio_value(ratios, "operating_profit_margin", latest_period)
    prior_margin = _get_ratio_value(ratios, "operating_profit_margin", prior_period)

    if latest_margin is None or prior_margin is None:
        return None

    decline = prior_margin - latest_margin
    # Trigger condition: decline > 2 percentage points
    if decline > Decimal("2.0"):
        return RiskFlagResult(
            rule_id="declining_operating_margin",
            severity="Medium",
            title="Declining Operating Margin",
            description=(
                f"Operating margin contracted by {decline:.2f}% points "
                f"(from {prior_margin:.2f}% in {prior_period} to {latest_margin:.2f}% in {latest_period}), "
                "indicating core operational margin compression."
            ),
            metric_ids=["operating_income", "revenue"],
            metric_values={
                "latest_operating_margin": latest_margin,
                "prior_operating_margin": prior_margin,
                "decline_pp": decline,
            },
        )
    return None


def _check_current_ratio_below_1(
    ratios: list[RatioResult],
    latest_period: str,
) -> RiskFlagResult | None:
    cr = _get_ratio_value(ratios, "current_ratio", latest_period)
    if cr is None:
        return None

    if cr < Decimal("1.0"):
        return RiskFlagResult(
            rule_id="current_ratio_below_1",
            severity="High",
            title="Liquidity Stress (Current Ratio Below 1.0)",
            description=(
                f"Current ratio of {cr:.2f} is below 1.0 in period {latest_period}, "
                "indicating short-term liabilities exceed current assets."
            ),
            metric_ids=["current_assets", "current_liabilities"],
            metric_values={"current_ratio": cr},
        )
    return None


def _check_debt_stress(
    ratios: list[RatioResult],
    latest_period: str,
) -> RiskFlagResult | None:
    de = _get_ratio_value(ratios, "debt_to_equity", latest_period)
    ic = _get_ratio_value(ratios, "interest_coverage", latest_period)

    if de is None or ic is None:
        return None

    # Compound condition: High D/E (> 2.0) AND Low interest coverage (< 2.0)
    if de > Decimal("2.0") and ic < Decimal("2.0"):
        return RiskFlagResult(
            rule_id="debt_stress",
            severity="Medium",
            title="High Debt Stress",
            description=(
                f"Elevated debt-to-equity ratio ({de:.2f}) combined with low interest coverage "
                f"({ic:.2f}x) in period {latest_period} signals heightened debt servicing risk."
            ),
            metric_ids=["total_debt", "total_equity", "operating_income", "finance_costs"],
            metric_values={"debt_to_equity": de, "interest_coverage": ic},
        )
    return None


def _check_earnings_quality_concern(
    financials: dict[str, dict[str, Decimal | None]],
    latest_period: str,
) -> RiskFlagResult | None:
    net_income = _get_metric(financials, "net_income", latest_period)
    ocf = _get_metric(financials, "net_cash_from_operations", latest_period)

    if net_income is None or ocf is None:
        return None

    # Clean, strong signal: Net profit is positive, but operating cash flow is negative
    if net_income > Decimal("0") and ocf < Decimal("0"):
        return RiskFlagResult(
            rule_id="earnings_quality_concern",
            severity="High",
            title="Earnings Quality Concern (Negative Cash Flow with Positive Profit)",
            description=(
                f"Company reported positive net profit ({net_income}) but negative operating "
                f"cash flow ({ocf}) in period {latest_period}, indicating accounting profits "
                "are not being converted into cash."
            ),
            metric_ids=["net_income", "net_cash_from_operations"],
            metric_values={"net_income": net_income, "net_cash_from_operations": ocf},
        )
    return None


def _check_collection_risk(
    ratios: list[RatioResult],
    all_periods: list[str],
) -> RiskFlagResult | None:
    """
    Checks if receivable days has lengthened consecutively across at least 3 periods.
    all_periods is ordered latest first: [P0, P1, P2, ...]
    Consecutive increase means: P0 > P1 > P2.
    """
    if len(all_periods) < 3:
        return None

    days_values: list[tuple[str, Decimal]] = []
    for p in all_periods:
        val = _get_ratio_value(ratios, "receivable_days", p)
        if val is None:
            break
        days_values.append((p, val))

    if len(days_values) < 3:
        return None

    # Check if days_values are strictly decreasing as we go back in time
    # (i.e. P0 > P1 > P2, meaning DSO is growing over time)
    is_consecutive_rise = True
    for i in range(len(days_values) - 1):
        curr_p, curr_val = days_values[i]
        prev_p, prev_val = days_values[i + 1]
        if curr_val <= prev_val:
            is_consecutive_rise = False
            break

    if is_consecutive_rise:
        trend_summary = " -> ".join(
            f"{p}: {val:.1f}d" for p, val in reversed(days_values)
        )
        return RiskFlagResult(
            rule_id="collection_risk",
            severity="Medium",
            title="Customer Collection Risk (Consecutively Rising DSO)",
            description=(
                f"Receivable days (DSO) has lengthened consecutively across {len(days_values)} "
                f"reporting periods ({trend_summary}), signaling potential payment collection delays."
            ),
            metric_ids=["trade_receivables", "revenue"],
            metric_values={
                "latest_receivable_days": days_values[0][1],
                "oldest_receivable_days": days_values[-1][1],
            },
        )
    return None


def _check_revenue_decline(
    ratios: list[RatioResult],
    latest_period: str,
) -> RiskFlagResult | None:
    growth = _get_ratio_value(ratios, "revenue_growth", latest_period)
    if growth is None:
        return None

    if growth < Decimal("0"):
        return RiskFlagResult(
            rule_id="revenue_decline",
            severity="High",
            title="Revenue Contraction",
            description=(
                f"Revenue contracted by {abs(growth):.2f}% in period {latest_period} compared to prior period, "
                "indicating top-line business contraction."
            ),
            metric_ids=["revenue"],
            metric_values={"revenue_growth": growth},
        )
    return None


# ---------------------------------------------------------------------------
# Main Entry Point
# ---------------------------------------------------------------------------


def detect_risks(
    financials: dict[str, dict[str, Decimal | None]],
    ratios: list[RatioResult],
    latest_period: str,
    prior_period: str | None,
    all_periods: list[str],
) -> list[RiskFlagResult]:
    """Apply all 7 risk detection rules. Returns only triggered flags."""
    flags: list[RiskFlagResult] = []

    # 1. Negative Net Profit
    r1 = _check_negative_net_profit(financials, latest_period)
    if r1:
        flags.append(r1)

    # 2. Declining Operating Margin
    r2 = _check_declining_operating_margin(ratios, latest_period, prior_period)
    if r2:
        flags.append(r2)

    # 3. Current Ratio Below 1.0
    r3 = _check_current_ratio_below_1(ratios, latest_period)
    if r3:
        flags.append(r3)

    # 4. Debt Stress
    r4 = _check_debt_stress(ratios, latest_period)
    if r4:
        flags.append(r4)

    # 5. Earnings Quality Concern
    r5 = _check_earnings_quality_concern(financials, latest_period)
    if r5:
        flags.append(r5)

    # 6. Collection Risk
    r6 = _check_collection_risk(ratios, all_periods)
    if r6:
        flags.append(r6)

    # 7. Revenue Decline
    r7 = _check_revenue_decline(ratios, latest_period)
    if r7:
        flags.append(r7)

    return flags

