"""Deterministic financial ratio calculation engine for Phase 7.

Calculates 17 standard financial ratios across 6 categories:
- Profitability (6 ratios)
- Liquidity (3 ratios)
- Leverage (3 ratios)
- Efficiency (2 ratios)
- Cash Flow Quality (3 ratios)
- Growth (3 ratios)

All calculations use Python decimal.Decimal. No LLM or floating-point arithmetic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation


@dataclass
class RatioResult:
    ratio_id: str
    category: str
    display_name: str
    value: Decimal | None
    unit: str  # "percent", "ratio", "days", "times", "currency"
    reporting_period: str
    scope: str
    numerator_ids: list[str] = field(default_factory=list)
    denominator_ids: list[str] = field(default_factory=list)
    missing_inputs: list[str] = field(default_factory=list)
    is_meaningful: bool = True


def _safe_divide(
    numerator: Decimal | None,
    denominator: Decimal | None,
    num_ids: list[str],
    den_ids: list[str],
    multiplier: Decimal = Decimal("1"),
) -> tuple[Decimal | None, list[str], bool]:
    """
    Safely divide numerator by denominator and multiply by multiplier.
    Returns (value, missing_inputs, is_meaningful).

    Rules:
    - If numerator is None: returns (None, [missing num_ids], False)
    - If denominator is None: returns (None, [missing den_ids], False)
    - If denominator is 0: returns (None, [], False) - not missing, but invalid division
    - Otherwise returns ((numerator / denominator) * multiplier, [], True)
    """
    missing: list[str] = []
    if numerator is None:
        missing.extend(num_ids)
    if denominator is None:
        missing.extend(den_ids)

    if missing:
        return None, missing, False

    assert numerator is not None and denominator is not None

    if denominator == Decimal("0"):
        return None, [], False

    try:
        result = (numerator / denominator) * multiplier
        return result, [], True
    except (ZeroDivisionError, InvalidOperation):
        return None, [], False


def _get_val(
    financials: dict[str, dict[str, Decimal | None]],
    metric_id: str,
    period: str,
) -> Decimal | None:
    """Retrieve metric value for period, returning None if missing."""
    return financials.get(metric_id, {}).get(period)


def _get_average(
    financials: dict[str, dict[str, Decimal | None]],
    metric_id: str,
    current_period: str,
    prior_period: str | None,
) -> tuple[Decimal | None, list[str]]:
    """
    Calculate average of current and prior period values: (open + close) / 2.
    If prior period is missing or unavailable, falls back to current period value.
    Returns (average_value, missing_inputs).
    """
    curr = _get_val(financials, metric_id, current_period)
    if curr is None:
        return None, [metric_id]

    if prior_period:
        prev = _get_val(financials, metric_id, prior_period)
        if prev is not None:
            return (curr + prev) / Decimal("2"), []

    return curr, []


# ---------------------------------------------------------------------------
# Ratio Computations
# ---------------------------------------------------------------------------


def _compute_profitability(
    financials: dict[str, dict[str, Decimal | None]],
    scope: str,
    period: str,
    prior_period: str | None,
) -> list[RatioResult]:
    results: list[RatioResult] = []

    revenue = _get_val(financials, "revenue", period)
    gross_profit = _get_val(financials, "gross_profit", period)
    net_income = _get_val(financials, "net_income", period)
    operating_income = _get_val(financials, "operating_income", period)

    # 1. Gross Profit Margin
    val, missing, meaningful = _safe_divide(
        gross_profit, revenue, ["gross_profit"], ["revenue"], Decimal("100")
    )
    results.append(
        RatioResult(
            ratio_id="gross_profit_margin",
            category="profitability",
            display_name="Gross Profit Margin",
            value=val,
            unit="percent",
            reporting_period=period,
            scope=scope,
            numerator_ids=["gross_profit"],
            denominator_ids=["revenue"],
            missing_inputs=missing,
            is_meaningful=meaningful,
        )
    )

    # 2. Net Profit Margin
    val, missing, meaningful = _safe_divide(
        net_income, revenue, ["net_income"], ["revenue"], Decimal("100")
    )
    results.append(
        RatioResult(
            ratio_id="net_profit_margin",
            category="profitability",
            display_name="Net Profit Margin",
            value=val,
            unit="percent",
            reporting_period=period,
            scope=scope,
            numerator_ids=["net_income"],
            denominator_ids=["revenue"],
            missing_inputs=missing,
            is_meaningful=meaningful,
        )
    )

    # 3. Operating Profit Margin
    val, missing, meaningful = _safe_divide(
        operating_income, revenue, ["operating_income"], ["revenue"], Decimal("100")
    )
    results.append(
        RatioResult(
            ratio_id="operating_profit_margin",
            category="profitability",
            display_name="Operating Profit Margin",
            value=val,
            unit="percent",
            reporting_period=period,
            scope=scope,
            numerator_ids=["operating_income"],
            denominator_ids=["revenue"],
            missing_inputs=missing,
            is_meaningful=meaningful,
        )
    )

    # 4. Return on Equity (ROE) using average equity
    avg_equity, missing_equity = _get_average(
        financials, "total_equity", period, prior_period
    )
    if avg_equity is None:
        val, missing, meaningful = None, ["total_equity"] + (["net_income"] if net_income is None else []), False
    else:
        val, missing, meaningful = _safe_divide(
            net_income, avg_equity, ["net_income"], ["total_equity"], Decimal("100")
        )
    results.append(
        RatioResult(
            ratio_id="return_on_equity",
            category="profitability",
            display_name="Return on Equity (ROE)",
            value=val,
            unit="percent",
            reporting_period=period,
            scope=scope,
            numerator_ids=["net_income"],
            denominator_ids=["total_equity"],
            missing_inputs=missing,
            is_meaningful=meaningful,
        )
    )

    # 5. Return on Assets (ROA) using average assets
    avg_assets, missing_assets = _get_average(
        financials, "total_assets", period, prior_period
    )
    if avg_assets is None:
        val, missing, meaningful = None, ["total_assets"] + (["net_income"] if net_income is None else []), False
    else:
        val, missing, meaningful = _safe_divide(
            net_income, avg_assets, ["net_income"], ["total_assets"], Decimal("100")
        )
    results.append(
        RatioResult(
            ratio_id="return_on_assets",
            category="profitability",
            display_name="Return on Assets (ROA)",
            value=val,
            unit="percent",
            reporting_period=period,
            scope=scope,
            numerator_ids=["net_income"],
            denominator_ids=["total_assets"],
            missing_inputs=missing,
            is_meaningful=meaningful,
        )
    )

    # 6. EBITDA Margin
    ebitda = _get_val(financials, "ebitda", period)
    dna = _get_val(financials, "depreciation_amortization", period)
    if ebitda is None and operating_income is not None and dna is not None:
        ebitda = operating_income + dna

    if ebitda is None:
        val, missing, meaningful = None, ["ebitda"], False
        if revenue is None:
            missing.append("revenue")
    else:
        val, missing, meaningful = _safe_divide(
            ebitda, revenue, ["ebitda"], ["revenue"], Decimal("100")
        )
    results.append(
        RatioResult(
            ratio_id="ebitda_margin",
            category="profitability",
            display_name="EBITDA Margin",
            value=val,
            unit="percent",
            reporting_period=period,
            scope=scope,
            numerator_ids=["ebitda"],
            denominator_ids=["revenue"],
            missing_inputs=missing,
            is_meaningful=meaningful,
        )
    )

    return results


def _compute_liquidity(
    financials: dict[str, dict[str, Decimal | None]],
    scope: str,
    period: str,
) -> list[RatioResult]:
    results: list[RatioResult] = []

    current_assets = _get_val(financials, "current_assets", period)
    current_liabilities = _get_val(financials, "current_liabilities", period)
    cash = _get_val(financials, "cash_and_cash_equivalents", period)
    inventory = _get_val(financials, "inventory", period)

    # 7. Current Ratio
    val, missing, meaningful = _safe_divide(
        current_assets, current_liabilities, ["current_assets"], ["current_liabilities"]
    )
    results.append(
        RatioResult(
            ratio_id="current_ratio",
            category="liquidity",
            display_name="Current Ratio",
            value=val,
            unit="ratio",
            reporting_period=period,
            scope=scope,
            numerator_ids=["current_assets"],
            denominator_ids=["current_liabilities"],
            missing_inputs=missing,
            is_meaningful=meaningful,
        )
    )

    # 8. Quick Ratio — only meaningful when inventory is present and > 0
    if inventory is not None and inventory > Decimal("0") and current_assets is not None:
        quick_assets = current_assets - inventory
        val, missing, meaningful = _safe_divide(
            quick_assets,
            current_liabilities,
            ["current_assets", "inventory"],
            ["current_liabilities"],
        )
    else:
        # For IT services with zero or missing inventory, quick ratio is not meaningful
        val = None
        missing = []
        meaningful = False

    results.append(
        RatioResult(
            ratio_id="quick_ratio",
            category="liquidity",
            display_name="Quick Ratio",
            value=val,
            unit="ratio",
            reporting_period=period,
            scope=scope,
            numerator_ids=["current_assets", "inventory"],
            denominator_ids=["current_liabilities"],
            missing_inputs=missing,
            is_meaningful=meaningful,
        )
    )

    # 9. Cash Ratio
    val, missing, meaningful = _safe_divide(
        cash, current_liabilities, ["cash_and_cash_equivalents"], ["current_liabilities"]
    )
    results.append(
        RatioResult(
            ratio_id="cash_ratio",
            category="liquidity",
            display_name="Cash Ratio",
            value=val,
            unit="ratio",
            reporting_period=period,
            scope=scope,
            numerator_ids=["cash_and_cash_equivalents"],
            denominator_ids=["current_liabilities"],
            missing_inputs=missing,
            is_meaningful=meaningful,
        )
    )

    return results


def _compute_leverage(
    financials: dict[str, dict[str, Decimal | None]],
    scope: str,
    period: str,
) -> list[RatioResult]:
    results: list[RatioResult] = []

    total_debt = _get_val(financials, "total_debt", period)
    total_equity = _get_val(financials, "total_equity", period)
    total_assets = _get_val(financials, "total_assets", period)
    operating_income = _get_val(financials, "operating_income", period)
    finance_costs = _get_val(financials, "finance_costs", period)
    if finance_costs is None:
        finance_costs = _get_val(financials, "interest_expense", period)

    # 10. Debt-to-Equity
    val, missing, meaningful = _safe_divide(
        total_debt, total_equity, ["total_debt"], ["total_equity"]
    )
    results.append(
        RatioResult(
            ratio_id="debt_to_equity",
            category="leverage",
            display_name="Debt-to-Equity Ratio",
            value=val,
            unit="ratio",
            reporting_period=period,
            scope=scope,
            numerator_ids=["total_debt"],
            denominator_ids=["total_equity"],
            missing_inputs=missing,
            is_meaningful=meaningful,
        )
    )

    # 11. Interest Coverage Ratio
    val, missing, meaningful = _safe_divide(
        operating_income, finance_costs, ["operating_income"], ["finance_costs"]
    )
    results.append(
        RatioResult(
            ratio_id="interest_coverage",
            category="leverage",
            display_name="Interest Coverage Ratio",
            value=val,
            unit="times",
            reporting_period=period,
            scope=scope,
            numerator_ids=["operating_income"],
            denominator_ids=["finance_costs"],
            missing_inputs=missing,
            is_meaningful=meaningful,
        )
    )

    # 12. Debt-to-Assets (Debt Ratio)
    val, missing, meaningful = _safe_divide(
        total_debt, total_assets, ["total_debt"], ["total_assets"]
    )
    results.append(
        RatioResult(
            ratio_id="debt_to_assets",
            category="leverage",
            display_name="Debt-to-Assets Ratio",
            value=val,
            unit="ratio",
            reporting_period=period,
            scope=scope,
            numerator_ids=["total_debt"],
            denominator_ids=["total_assets"],
            missing_inputs=missing,
            is_meaningful=meaningful,
        )
    )

    return results


def _compute_efficiency(
    financials: dict[str, dict[str, Decimal | None]],
    scope: str,
    period: str,
    prior_period: str | None,
) -> list[RatioResult]:
    results: list[RatioResult] = []

    revenue = _get_val(financials, "revenue", period)
    avg_assets, _ = _get_average(financials, "total_assets", period, prior_period)
    avg_receivables, _ = _get_average(financials, "trade_receivables", period, prior_period)

    # 13. Asset Turnover
    if avg_assets is None:
        val, missing, meaningful = None, ["total_assets"] + (["revenue"] if revenue is None else []), False
    else:
        val, missing, meaningful = _safe_divide(
            revenue, avg_assets, ["revenue"], ["total_assets"]
        )
    results.append(
        RatioResult(
            ratio_id="asset_turnover",
            category="efficiency",
            display_name="Asset Turnover",
            value=val,
            unit="ratio",
            reporting_period=period,
            scope=scope,
            numerator_ids=["revenue"],
            denominator_ids=["total_assets"],
            missing_inputs=missing,
            is_meaningful=meaningful,
        )
    )

    # 14. Receivable Days (DSO) = (avg_receivables / revenue) * 365
    if avg_receivables is None:
        val, missing, meaningful = None, ["trade_receivables"] + (["revenue"] if revenue is None else []), False
    else:
        val, missing, meaningful = _safe_divide(
            avg_receivables, revenue, ["trade_receivables"], ["revenue"], Decimal("365")
        )
    results.append(
        RatioResult(
            ratio_id="receivable_days",
            category="efficiency",
            display_name="Receivable Days (DSO)",
            value=val,
            unit="days",
            reporting_period=period,
            scope=scope,
            numerator_ids=["trade_receivables"],
            denominator_ids=["revenue"],
            missing_inputs=missing,
            is_meaningful=meaningful,
        )
    )

    return results


def _compute_cash_flow_quality(
    financials: dict[str, dict[str, Decimal | None]],
    scope: str,
    period: str,
) -> list[RatioResult]:
    results: list[RatioResult] = []

    ocf = _get_val(financials, "net_cash_from_operations", period)
    net_income = _get_val(financials, "net_income", period)
    capex = _get_val(financials, "capital_expenditure", period)
    revenue = _get_val(financials, "revenue", period)

    # 15. OCF to Net Income
    val, missing, meaningful = _safe_divide(
        ocf, net_income, ["net_cash_from_operations"], ["net_income"]
    )
    results.append(
        RatioResult(
            ratio_id="ocf_to_net_income",
            category="cash_flow_quality",
            display_name="Operating Cash Flow / Net Income",
            value=val,
            unit="ratio",
            reporting_period=period,
            scope=scope,
            numerator_ids=["net_cash_from_operations"],
            denominator_ids=["net_income"],
            missing_inputs=missing,
            is_meaningful=meaningful,
        )
    )

    # 16. Free Cash Flow = OCF - CapEx (currency amount)
    missing_fcf: list[str] = []
    if ocf is None:
        missing_fcf.append("net_cash_from_operations")
    if capex is None:
        missing_fcf.append("capital_expenditure")

    if missing_fcf:
        fcf_val = None
        fcf_meaningful = False
    else:
        assert ocf is not None and capex is not None
        # Note: In cash flow statements, capex can be reported positive (outflow amount)
        # or negative. CapEx is an outflow: FCF = OCF - abs(capex) if capex > 0, or OCF + capex if negative.
        # Standard convention: if capex is positive, subtract it; if negative, add it.
        # i.e., FCF = OCF - abs(capex)
        fcf_val = ocf - abs(capex)
        fcf_meaningful = True

    results.append(
        RatioResult(
            ratio_id="free_cash_flow",
            category="cash_flow_quality",
            display_name="Free Cash Flow",
            value=fcf_val,
            unit="currency",
            reporting_period=period,
            scope=scope,
            numerator_ids=["net_cash_from_operations", "capital_expenditure"],
            denominator_ids=[],
            missing_inputs=missing_fcf,
            is_meaningful=fcf_meaningful,
        )
    )

    # 17. CapEx Intensity = (CapEx / Revenue) * 100
    capex_abs = abs(capex) if capex is not None else None
    val, missing, meaningful = _safe_divide(
        capex_abs, revenue, ["capital_expenditure"], ["revenue"], Decimal("100")
    )
    results.append(
        RatioResult(
            ratio_id="capex_intensity",
            category="cash_flow_quality",
            display_name="CapEx Intensity",
            value=val,
            unit="percent",
            reporting_period=period,
            scope=scope,
            numerator_ids=["capital_expenditure"],
            denominator_ids=["revenue"],
            missing_inputs=missing,
            is_meaningful=meaningful,
        )
    )

    return results


def _compute_growth(
    financials: dict[str, dict[str, Decimal | None]],
    scope: str,
    period: str,
    prior_period: str | None,
) -> list[RatioResult]:
    results: list[RatioResult] = []

    if not prior_period:
        # Single period available; growth cannot be calculated
        for ratio_id, display in [
            ("revenue_growth", "Revenue Growth (YoY)"),
            ("net_income_growth", "Net Profit Growth (YoY)"),
            ("ocf_growth", "Operating Cash Flow Growth (YoY)"),
        ]:
            results.append(
                RatioResult(
                    ratio_id=ratio_id,
                    category="growth",
                    display_name=display,
                    value=None,
                    unit="percent",
                    reporting_period=period,
                    scope=scope,
                    numerator_ids=[],
                    denominator_ids=[],
                    missing_inputs=["prior_period_data"],
                    is_meaningful=False,
                )
            )
        return results

    # Growth helper: (curr - prev) / abs(prev) * 100
    def _growth(metric_id: str, ratio_id: str, display_name: str) -> RatioResult:
        curr = _get_val(financials, metric_id, period)
        prev = _get_val(financials, metric_id, prior_period)

        missing: list[str] = []
        if curr is None:
            missing.append(f"{metric_id}_current")
        if prev is None:
            missing.append(f"{metric_id}_prior")

        if missing or prev == Decimal("0"):
            return RatioResult(
                ratio_id=ratio_id,
                category="growth",
                display_name=display_name,
                value=None,
                unit="percent",
                reporting_period=period,
                scope=scope,
                numerator_ids=[metric_id],
                denominator_ids=[metric_id],
                missing_inputs=missing,
                is_meaningful=False,
            )

        assert curr is not None and prev is not None
        diff = curr - prev
        val = (diff / abs(prev)) * Decimal("100")
        return RatioResult(
            ratio_id=ratio_id,
            category="growth",
            display_name=display_name,
            value=val,
            unit="percent",
            reporting_period=period,
            scope=scope,
            numerator_ids=[metric_id],
            denominator_ids=[metric_id],
            missing_inputs=[],
            is_meaningful=True,
        )

    results.append(_growth("revenue", "revenue_growth", "Revenue Growth (YoY)"))
    results.append(_growth("net_income", "net_income_growth", "Net Profit Growth (YoY)"))
    results.append(_growth("net_cash_from_operations", "ocf_growth", "Operating Cash Flow Growth (YoY)"))

    return results


# ---------------------------------------------------------------------------
# Main Entry Point
# ---------------------------------------------------------------------------


def compute_all_ratios(
    financials: dict[str, dict[str, Decimal | None]],
    scope: str,
    periods: list[str],
) -> list[RatioResult]:
    """
    Compute all 17 financial ratios for all periods provided.
    periods must be ordered descending (latest period first).
    """
    if not periods:
        return []

    all_results: list[RatioResult] = []

    for idx, period in enumerate(periods):
        prior_period = periods[idx + 1] if idx + 1 < len(periods) else None

        all_results.extend(_compute_profitability(financials, scope, period, prior_period))
        all_results.extend(_compute_liquidity(financials, scope, period))
        all_results.extend(_compute_leverage(financials, scope, period))
        all_results.extend(_compute_efficiency(financials, scope, period, prior_period))
        all_results.extend(_compute_cash_flow_quality(financials, scope, period))
        all_results.extend(_compute_growth(financials, scope, period, prior_period))

    return all_results

