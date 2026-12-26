"""The 20 deterministic Phase 7 financial calculations."""

from dataclasses import dataclass, field
from decimal import Decimal, localcontext

from app.modules.financial_analysis.inputs import Amount, FinancialInputs, as_inputs
from app.modules.financial_analysis.periods import fiscal_year, ordered_years


@dataclass
class RatioResult:
    ratio_id: str
    category: str
    display_name: str
    value: Decimal | None
    unit: str
    reporting_period: str
    scope: str
    numerator_ids: list[str] = field(default_factory=list)
    denominator_ids: list[str] = field(default_factory=list)
    missing_inputs: list[str] = field(default_factory=list)
    is_meaningful: bool = True
    reason: str | None = None
    assumptions: list[str] = field(default_factory=list)
    input_issues: dict[str, list[str]] = field(default_factory=dict)
    inputs: list[Amount] = field(default_factory=list)
    formula: str = ""
    currency: str | None = None


# (identifier, category, display name, unit, numerator inputs, denominator inputs, formula)
_DEFINITIONS = (
    (
        "gross_profit_margin",
        "profitability",
        "Gross Profit Margin",
        "percent",
        ("gross_profit",),
        ("revenue",),
        "Gross profit / Revenue × 100",
    ),
    (
        "net_profit_margin",
        "profitability",
        "Net Profit Margin",
        "percent",
        ("net_income",),
        ("revenue",),
        "Net profit / Revenue × 100",
    ),
    (
        "operating_profit_margin",
        "profitability",
        "Operating Profit Margin",
        "percent",
        ("operating_income",),
        ("revenue",),
        "Operating profit / Revenue × 100",
    ),
    (
        "return_on_equity",
        "profitability",
        "Return on Equity (ROE)",
        "percent",
        ("net_income",),
        ("total_equity",),
        "Net profit / Average shareholders' equity × 100",
    ),
    (
        "return_on_assets",
        "profitability",
        "Return on Assets (ROA)",
        "percent",
        ("net_income",),
        ("total_assets",),
        "Net profit / Average total assets × 100",
    ),
    (
        "ebitda_margin",
        "profitability",
        "EBITDA Margin",
        "percent",
        ("ebitda",),
        ("revenue",),
        "EBITDA / Revenue × 100",
    ),
    (
        "current_ratio",
        "liquidity",
        "Current Ratio",
        "ratio",
        ("current_assets",),
        ("current_liabilities",),
        "Current assets / Current liabilities",
    ),
    (
        "quick_ratio",
        "liquidity",
        "Quick Ratio",
        "ratio",
        ("current_assets", "inventory"),
        ("current_liabilities",),
        "(Current assets − Inventory) / Current liabilities",
    ),
    (
        "cash_ratio",
        "liquidity",
        "Cash Ratio",
        "ratio",
        ("cash_and_cash_equivalents", "eligible_liquid_investments"),
        ("current_liabilities",),
        "(Cash and cash equivalents + Eligible short-term liquid investments) / Current liabilities",
    ),
    (
        "debt_to_equity",
        "leverage",
        "Debt-to-Equity",
        "ratio",
        ("total_debt",),
        ("total_equity",),
        "Interest-bearing debt / Shareholders' equity",
    ),
    (
        "interest_coverage",
        "leverage",
        "Interest Coverage",
        "times",
        ("ebit",),
        ("interest_expense",),
        "EBIT / Interest expense",
    ),
    (
        "debt_to_assets",
        "leverage",
        "Debt-to-Assets",
        "ratio",
        ("total_debt",),
        ("total_assets",),
        "Interest-bearing debt / Total assets",
    ),
    (
        "asset_turnover",
        "efficiency",
        "Asset Turnover",
        "times",
        ("revenue",),
        ("total_assets",),
        "Revenue / Average total assets",
    ),
    (
        "receivable_days",
        "efficiency",
        "Receivable Days (DSO)",
        "days",
        ("trade_receivables",),
        ("revenue",),
        "Average trade receivables / Revenue × Days in reporting period",
    ),
    (
        "ocf_to_net_income",
        "cash_flow_quality",
        "Cash Conversion",
        "ratio",
        ("net_cash_from_operations",),
        ("net_income",),
        "Operating cash flow / Net profit",
    ),
    (
        "free_cash_flow",
        "cash_flow_quality",
        "Free Cash Flow",
        "currency",
        ("net_cash_from_operations", "capital_expenditure"),
        (),
        "Operating cash flow − Capital expenditure magnitude",
    ),
    (
        "capex_intensity",
        "cash_flow_quality",
        "CapEx Intensity",
        "percent",
        ("capital_expenditure",),
        ("revenue",),
        "Capital expenditure magnitude / Revenue × 100",
    ),
    (
        "revenue_growth",
        "growth",
        "Revenue Growth",
        "percent",
        ("revenue",),
        ("revenue",),
        "(Current revenue − Prior revenue) / Prior revenue × 100",
    ),
    (
        "net_income_growth",
        "growth",
        "Net Profit Growth",
        "percent",
        ("net_income",),
        ("net_income",),
        "(Current net profit − Prior net profit) / Prior net profit × 100",
    ),
    (
        "ocf_growth",
        "growth",
        "Operating Cash Flow Growth",
        "percent",
        ("net_cash_from_operations",),
        ("net_cash_from_operations",),
        "(Current operating cash flow − Prior operating cash flow) / Prior operating cash flow × 100",
    ),
)
_AVERAGED = {
    "return_on_equity": "total_equity",
    "return_on_assets": "total_assets",
    "asset_turnover": "total_assets",
    "receivable_days": "trade_receivables",
}
_NONNEGATIVE = {
    "revenue",
    "total_assets",
    "current_assets",
    "current_liabilities",
    "inventory",
    "trade_receivables",
    "cash_and_cash_equivalents",
    "eligible_liquid_investments",
    "total_debt",
    "depreciation_amortization",
}


def _calculate(result: RatioResult, data: FinancialInputs, prior: str | None) -> None:
    metric = result.ratio_id
    period = result.reporting_period

    def read(key: str, year: str = period) -> Decimal | None:
        amount = data.get(key, year)
        if amount is not None:
            result.inputs.append(amount)
            if key not in _NONNEGATIVE or amount.value >= 0:
                return amount.value
            issues = ["negative_input"]
        else:
            issues = data.issues(key, year)
        result.input_issues[f"{key}:{year}"] = issues
        result.missing_inputs.append(key)
        return None

    numerator = result.numerator_ids
    denominator = result.denominator_ids
    if (
        metric == "return_on_equity"
        and data.get("net_income_attributable", period)
        and data.get("parent_equity", period)
    ):
        numerator[:] = ["net_income_attributable"]
        denominator[:] = ["parent_equity"]
    elif (
        metric in {"return_on_equity", "debt_to_equity"}
        and result.scope == "consolidated"
    ):
        # Keep debt_to_equity aligned with scoring_v2 on total same-scope equity.
        result.assumptions.append(
            "total_group_equity_includes_noncontrolling_interests"
        )
    if metric in {"debt_to_equity", "debt_to_assets"} and data.get("scoring_total_debt", period):
        # Prefer verified lease-inclusive debt resolved for scoring when available.
        numerator[:] = ["scoring_total_debt"]
    if metric == "interest_coverage":
        interest = data.get("interest_expense", period)
        debt = data.get("total_debt", period)
        if (
            interest
            and interest.value == 0
            and debt
            and debt.value == 0
            and debt.currency == interest.currency
        ):
            result.inputs.extend((interest, debt))
            result.numerator_ids = ["total_debt"]
            result.reason = "not_applicable_no_debt_or_interest"
            return
        if interest and interest.value <= 0:
            result.inputs.append(interest)
            result.reason = (
                "zero_interest_expense"
                if interest.value == 0
                else "invalid_interest_expense"
            )
            return
        if not data.get("ebit", period):
            if interest and (interest.method or (interest.source and interest.source.resolution)):
                result.inputs.append(interest)
                result.input_issues[f"ebit:{period}"] = ["no_compatible_ebit_for_debt_service_interest"]
                result.reason = "invalid_or_unreliable_input"
                return
            numerator[:] = ["profit_before_tax", "interest_expense"]
            result.formula = "(Profit before tax + Interest expense) / Interest expense"
    if metric == "ebitda_margin" and not data.get("ebitda", period):
        if data.get("ebit", period):
            numerator[:] = ["ebit", "depreciation_amortization"]
            result.formula = "(EBIT + Depreciation and amortization) / Revenue × 100"
        elif data.get("profit_before_tax", period) and (interest := data.get("interest_expense", period)) and not (interest.method or (interest.source and interest.source.resolution)):
            numerator[:] = [
                "profit_before_tax",
                "interest_expense",
                "depreciation_amortization",
            ]
            result.formula = "(Profit before tax + Interest expense + Depreciation and amortization) / Revenue × 100"

    if metric in {"free_cash_flow", "capex_intensity"} and not data.get(
        "capital_expenditure", period
    ):
        ppe, intangibles = "ppe_cash_expenditure", "intangible_cash_expenditure"
        if data.get(ppe, period) or data.get(intangibles, period):
            numerator[-1:] = [ppe, intangibles]
            capex_formula = "(PPE cash expenditure magnitude + Intangible cash expenditure magnitude)"
            result.formula = (
                f"Operating cash flow − {capex_formula}"
                if metric == "free_cash_flow"
                else f"{capex_formula} / Revenue × 100"
            )

    top = [read(key) for key in numerator]
    growth = result.category == "growth"
    if growth and (prior is None or not data.comparable(period, prior)):
        result.reason = "non_comparable_period" if prior else "missing_prior_period"
        for key in denominator:
            result.input_issues[f"{key}:{prior or 'prior'}"] = [result.reason]
        return
    bottom = [read(key, prior if growth else period) for key in denominator]
    if any(value is None for value in (*top, *bottom)):
        problems = {
            problem for problems in result.input_issues.values() for problem in problems
        }
        result.reason = (
            "missing_input"
            if problems == {"missing_input"}
            else "invalid_or_unreliable_input"
        )
        return
    n = top[0]
    d = bottom[0] if bottom else None

    if metric in _AVERAGED:
        key = denominator[0] if metric != "receivable_days" else "trade_receivables"
        current_balance = n if metric == "receivable_days" else d
        opening = (
            data.get(key, prior) if prior and data.comparable(period, prior) else None
        )
        if opening is not None:
            result.inputs.append(opening)
            if (
                key in {"total_equity", "parent_equity", "total_assets"}
                and min(current_balance, opening.value) <= 0
            ) or (key == "trade_receivables" and opening.value < 0):
                result.reason = (
                    "nonpositive_equity"
                    if "equity" in key
                    else "invalid_opening_balance"
                )
                return
            average = (current_balance + opening.value) / 2
        elif (
            prior
            and data.comparable(period, prior)
            and data.rejected.get((key, str(fiscal_year(prior))), set())
            - {"missing_input"}
        ):
            result.input_issues[f"{key}:{prior}"] = data.issues(key, prior)
            result.reason = "invalid_opening_balance"
            return
        else:
            average = current_balance
            result.assumptions.append("closing_balance_approximation")
        if metric == "receivable_days":
            n = average
            # With no explicit date pair, disclose the standard 365-day convention.
            dates = [
                data.dated_periods.get(str(fiscal_year(p or "")))
                for p in (period, prior)
            ]
            if all(dates) and prior and data.comparable(period, prior):
                n *= (dates[0] - dates[1]).days
            else:
                n *= 365
                result.assumptions.append("365_day_annual_convention")
        else:
            d = average

    currencies = {a.currency for a in result.inputs if a.currency}
    if len(currencies) > 1:
        result.reason = "incompatible_currencies"
        return
    result.currency = next(iter(currencies), None)
    if metric in {"return_on_equity", "debt_to_equity"} and d <= 0:
        result.reason = "nonpositive_equity"
        return
    if metric == "ocf_to_net_income" and d <= 0:
        result.reason = "nonpositive_net_profit"
        return
    if growth:
        if d <= 0:
            result.reason = (
                "zero_baseline"
                if d == 0
                else (
                    "loss_to_profit"
                    if metric == "net_income_growth"
                    else "negative_to_positive_cash_flow"
                )
                if n > 0
                else "negative_baseline"
            )
            return
        if n < 0:
            result.reason = (
                "profit_to_loss"
                if metric == "net_income_growth"
                else "positive_to_negative_cash_flow"
            )
            return
        n -= d
    elif metric == "quick_ratio":
        if top[1] > n:
            result.reason = "inventory_exceeds_current_assets"
            return
        n -= top[1]
    elif metric == "cash_ratio":
        n += top[1]
    elif metric == "free_cash_flow":
        result.value = n - sum(abs(amount) for amount in top[1:])
        return
    elif metric == "capex_intensity":
        n = sum(abs(amount) for amount in top)
    elif metric in {"interest_coverage", "ebitda_margin"} and len(top) > 1:
        if len(top) == 3 and top[1] < 0:
            result.reason = "invalid_interest_expense"
            return
        n = sum(top)
    if d == 0:
        result.reason = "zero_denominator"
    elif d < 0:
        result.reason = "invalid_denominator"
    else:
        result.value = (n / d) * (100 if result.unit == "percent" else 1)


def compute_all_ratios(
    financials: FinancialInputs | dict[str, dict[str, Decimal | None]],
    scope: str,
    periods: list[str],
) -> list[RatioResult]:
    """Calculate all 20 metrics for each verified annual period in descending order."""
    data = as_inputs(financials)
    years = ordered_years(periods)
    results = []
    with localcontext() as ctx:
        ctx.prec = 48
        for index, period in enumerate(years):
            prior = years[index + 1] if index + 1 < len(years) else None
            for rid, category, name, unit, num, den, formula in _DEFINITIONS:
                result = RatioResult(
                    rid,
                    category,
                    name,
                    None,
                    unit,
                    period,
                    scope,
                    list(num),
                    list(den),
                    formula=formula,
                )
                _calculate(result, data, prior)
                result.is_meaningful = result.value is not None
                results.append(result)
    return results
