"""Resolve source evidence into comparable monetary inputs for analysis."""

import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, localcontext

from app.modules.financial_analysis.models import ExtractedFinancial
from app.modules.financial_analysis.periods import (
    closing_date,
    consecutive,
    fiscal_year,
)
from app.modules.pdf_processing.validation import (
    OCR_ANALYSIS_BLOCKERS,
    ocr_requires_review,
)

_UNIT_FACTORS = {
    "unit": 1,
    "one": 1,
    "rupee": 1,
    "rs": 1,
    "absolute": 1,
    "currency_unit": 1,
    "thousand": 1_000,
    "lakh": 100_000,
    "lac": 100_000,
    "million": 1_000_000,
    "crore": 10_000_000,
    "billion": 1_000_000_000,
}
_CURRENCIES = frozenset(
    {"INR", "USD", "EUR", "GBP", "JPY", "CNY", "CAD", "AUD", "CHF", "SGD"}
)
_PRIMARY_STATEMENTS = {
    **dict.fromkeys(
        (
            "revenue",
            "gross_profit",
            "cost_of_revenue",
            "total_operating_expenses",
            "operating_income",
            "ebit",
            "ebitda",
            "profit_before_tax",
            "non_operating_other_income",
            "finance_costs",
            "net_income",
            "net_income_attributable",
            "interest_expense",
            "depreciation_amortization",
        ),
        "income_statement",
    ),
    **dict.fromkeys(
        (
            "total_assets",
            "current_assets",
            "trade_receivables",
            "inventory",
            "cash_and_cash_equivalents",
            "eligible_liquid_investments",
            "total_equity",
            "parent_equity",
            "current_liabilities",
            "total_debt",
        ),
        "balance_sheet",
    ),
    **dict.fromkeys(
        (
            "net_cash_from_operations",
            "capital_expenditure",
            "ppe_cash_expenditure",
            "intangible_cash_expenditure",
        ),
        "cash_flow_statement",
    ),
}
_BLOCKERS = OCR_ANALYSIS_BLOCKERS - {
    "inconsistent_currency_or_unit",
    "duplicate_metric_period",
}
_BLOCKERS |= {
    "ambiguous_reporting_headers",
    "unreliable_hidden_text",
    "ambiguous_ocr_numeric_spacing",
}


def normalized_amount(
    value: Decimal | None, currency: str | None, unit: str | None
) -> Decimal | None:
    if (
        value is None
        or not value.is_finite()
        or not currency
        or currency.upper() not in _CURRENCIES
    ):
        return None
    scale = (unit or "").strip().lower()
    factor = _UNIT_FACTORS.get(scale) or _UNIT_FACTORS.get(scale.rstrip("s"))
    if factor is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 48
        return value * factor


@dataclass(frozen=True)
class Amount:
    value: Decimal
    currency: str | None = None
    end_date: date | None = None
    source: ExtractedFinancial | None = None
    method: str | None = None
    components: tuple["Amount", ...] = ()
    metric: str | None = None

    def evidence(self) -> dict:
        row = self.source
        if row is None:
            inputs = [component.evidence() for component in self.components]
            first = inputs[0] if inputs else {}
            return {
                "method": self.method,
                "currency": self.currency,
                "metric_id": self.metric,
                "period": first.get("period"),
                "scope": first.get("scope"),
                "normalized_value": format(self.value, "f"),
                "normalized_unit": "currency_unit",
                "accounting_basis": "reported_components",
                "inputs": inputs,
            }
        return {
            "extracted_financial_id": str(row.id),
            "metric_id": row.metric_id,
            "original_label": row.metric_label,
            "period": str(fiscal_year(row.reporting_period or "")),
            "period_label": row.period_label,
            "scope": row.scope,
            "comparison_basis": "reported",
            "source_page": row.source_page,
            "printed_page_number": row.printed_page_number,
            "source_table_ref": row.source_table_ref,
            "statement_type": row.statement_type,
            "extraction_method": row.extraction_method,
            "original_value": format(row.value, "f"),
            "original_unit": row.unit_scale,
            "normalized_value": format(self.value, "f"),
            "currency": self.currency,
            "normalized_unit": "currency_unit",
            "validation_status": row.validation_status,
            "warnings": json.loads(row.warnings) if row.warnings else [],
            "disclosure_type": "primary_statement",
            "accounting_basis": "reported",
            "method": "reported",
            **(row.resolution or {}),
            "confidence": format(row.confidence, "f")
            if row.confidence is not None
            else None,
        }


@dataclass
class FinancialInputs:
    values: dict[tuple[str, str], Amount] = field(default_factory=dict)
    rejected: dict[tuple[str, str], set[str]] = field(default_factory=dict)
    dated_periods: dict[str, date] = field(default_factory=dict)
    resolution_warnings: set[str] = field(default_factory=set)
    supporting_evidence: dict = field(default_factory=dict)

    def get(self, metric: str, period: str) -> Amount | None:
        return self.values.get((metric, str(fiscal_year(period))))

    def issues(self, metric: str, period: str) -> list[str]:
        return sorted(
            self.rejected.get((metric, str(fiscal_year(period))), {"missing_input"})
        )

    def comparable(self, current: str, prior: str) -> bool:
        if not consecutive(current, prior):
            return False
        first, second = (
            self.dated_periods.get(str(fiscal_year(p))) for p in (current, prior)
        )
        if first is None or second is None:
            return True
        return (first.month, first.day) == (second.month, second.day) or (
            first.month == second.month == 2 and {first.day, second.day} <= {28, 29}
        )


def as_inputs(
    financials: FinancialInputs | dict[str, dict[str, Decimal | None]],
) -> FinancialInputs:
    if isinstance(financials, FinancialInputs):
        return financials
    # Direct calculation callers supply already comparable major-unit values.
    return FinancialInputs(
        {
            (metric, str(fiscal_year(period))): Amount(value)
            for metric, periods in financials.items()
            for period, value in periods.items()
            if fiscal_year(period) is not None
            and value is not None
            and value.is_finite()
        }
    )


def build_inputs(
    rows: list[ExtractedFinancial], *, statements: dict[str, str] | None = None
) -> FinancialInputs:
    statements = _PRIMARY_STATEMENTS if statements is None else statements
    groups: dict[tuple[str, str], list[Amount]] = {}
    dates: dict[str, set[date]] = {}
    result = FinancialInputs()
    for row in rows:
        year = fiscal_year(row.reporting_period or "")
        if year is None or row.metric_id not in statements:
            continue
        period = str(year)
        key = (row.metric_id, period)
        if row.resolution:
            continue  # Supporting evidence is resolved after primary evidence.
        if statements[row.metric_id] != row.statement_type:
            result.rejected.setdefault(key, set()).add("non_primary_statement")
            continue
        warnings = set(json.loads(row.warnings)) if row.warnings else set()
        amount = row.normalized_value
        end = closing_date(row.period_label)
        reasons = warnings.intersection(_BLOCKERS)
        label = (row.period_label or "").casefold()
        if re.search(
            r"\b(?:restate\w*|re[- ]presented|reclassifi\w*|quarter\w*|(?:three|six|nine|3|6|9) months|5[23] weeks)\b",
            label,
        ):
            reasons.add("incompatible_reporting_basis")
        if end and end.year != year:
            reasons.add("incompatible_reporting_period")
        if row.validation_status in {"missing", "invalid"} or row.value is None:
            reasons.add(
                "invalid_input"
                if row.validation_status == "invalid"
                else "missing_input"
            )
            if "invalid_numeric_value" in warnings:
                reasons.add("invalid_numeric_value")
        elif amount is None:
            reasons.add("unknown_currency_or_unit")
        if row.extraction_method == "ocr" and ocr_requires_review(
            row.validation_status,
            float(row.confidence) * 100 if row.confidence is not None else None,
            list(
                warnings - {"duplicate_metric_period", "inconsistent_currency_or_unit"}
            ),
        ):
            reasons.add("unreliable_ocr")
        if reasons:
            result.rejected.setdefault(key, set()).update(reasons)
            continue
        if end:
            dates.setdefault(period, set()).add(end)
        groups.setdefault(key, []).append(
            Amount(amount, row.currency.upper(), end, row)
        )

    result.dated_periods = {
        period: next(iter(items)) for period, items in dates.items() if len(items) == 1
    }
    for key, candidates in groups.items():
        if (
            len(dates.get(key[1], ())) > 1
            or len({(a.value, a.currency) for a in candidates}) > 1
        ):
            result.rejected.setdefault(key, set()).add(
                "conflicting_period_or_metric_evidence"
            )
            continue
        result.values[key] = min(
            candidates,
            key=lambda a: (
                a.source.validation_status != "valid",
                a.source.extraction_method != "pdf_text",
                a.end_date is None,
                a.source.source_page,
                a.source.source_table_ref,
            ),
        )
        result.rejected.pop(key, None)
    return result
