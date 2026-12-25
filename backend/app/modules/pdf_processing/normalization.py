"""Normalize financial table rows without guessing missing units or values."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation

import pandas as pd

from app.modules.pdf_processing.models import (
    FinancialTable,
    FinancialValue,
    ProcessingWarning,
    ValidationStatus,
)

_METRIC_ALIASES = {
    "revenue": (
        "revenue",
        "total revenue",
        "net sales",
        "turnover",
        "sales revenue",
        "revenue from operations",
    ),
    "cost_of_revenue": ("cost of revenue", "cost of sales", "cost of goods sold"),
    "operating_expenses": (
        "operating expenses",
        "total operating expenses",
        "total expenses",
    ),
    "operating_income": (
        "operating income",
        "operating profit",
        "profit before exceptional items and tax",
        "profit before exceptional items",
        "operating profit before working capital changes",
    ),
    "profit_before_tax": (
        "profit before tax",
        "income before tax",
        "earnings before tax",
    ),
    "net_income": (
        "net income",
        "net profit",
        "profit for the year",
        "profit for the period",
    ),
    "total_assets": ("total assets",),
    "total_liabilities": ("total liabilities",),
    "total_equity": (
        "total equity",
        "total shareholders equity",
        "total stockholders equity",
        "equity attributable to owners",
        "equity attributable to shareholders",
        "equity attributable to shareholders of the company",
    ),
    "cash_and_cash_equivalents": (
        "cash and cash equivalents",
        "cash and equivalents",
        "cash equivalents",
    ),
    "net_cash_from_operations": (
        "net cash from operating activities",
        "net cash flows generated from operating activities",
        "cash generated from operations",
        "cash flows generated from operations",
        "cash flows from operating activities",
        "net cash provided by operating activities",
    ),
    "net_cash_from_investing": (
        "net cash from investing activities",
        "net cash used in investing activities",
        "net cash flows used in investing activities",
        "net cash flows from investing activities",
    ),
    "net_cash_from_financing": (
        "net cash from financing activities",
        "net cash used in financing activities",
        "net cash flows used in financing activities",
        "net cash flows from financing activities",
    ),
    "ending_cash": (
        "cash and cash equivalents at end of period",
        "cash and cash equivalents at the end of the year",
        "cash and cash equivalents at end of year",
        "cash and cash equivalents at the end of period",
        "cash at end of period",
    ),
    "current_assets": ("total current assets", "current assets"),
    "non_current_assets": (
        "total non current assets",
        "non current assets",
        "non-current assets",
    ),
    "current_liabilities": ("total current liabilities", "current liabilities"),
    "non_current_liabilities": (
        "total non current liabilities",
        "non current liabilities",
        "non-current liabilities",
    ),
    "gross_profit": ("gross profit", "gross margin"),
    "total_expenses": ("total expenses", "total expenditure"),
    "net_change_in_cash": (
        "net increase in cash",
        "increase in cash and cash equivalents",
        "net decrease in cash",
        "decrease in cash and cash equivalents",
        "net change in cash and cash equivalents",
    ),
    "beginning_cash": (
        "cash and cash equivalents at beginning of period",
        "cash and cash equivalents at the beginning of the year",
        "cash and cash equivalents at beginning of year",
        "cash and cash equivalents at the beginning of period",
        "cash at beginning of period",
    ),
    "tax_expense": (
        "income tax expense",
        "tax expense",
        "taxation",
        "total tax expense",
    ),
    "finance_costs": (
        "finance costs",
        "finance expense",
        "borrowing costs",
    ),
    "share_capital": ("share capital", "issued share capital"),
    "reserves": ("reserves", "other reserves"),
    "retained_earnings": ("retained earnings", "accumulated profits"),
    "dividends": ("dividends", "dividend declared", "dividend paid"),
    "other_comprehensive_income": ("other comprehensive income",),
    "opening_balance": ("opening balance", "balance at beginning of period"),
    "closing_balance": ("closing balance", "balance at end of period"),
    # ── Phase 7 additions: required for ratio engine ──────────────────────────
    "trade_receivables": (
        "trade receivables",
        "accounts receivable",
        "sundry debtors",
        "debtors",
        "trade and other receivables",
        "trade receivables billed",
        "billed",
    ),
    "capital_expenditure": (
        "capital expenditure",
        "purchase of property plant and equipment",
        "payment for purchase of property plant and equipment",
        "purchase of ppe",
        "additions to fixed assets",
        "capex",
        "acquisition of property plant equipment",
    ),
    "total_debt": (
        "total debt",
        "borrowings",
        "total borrowings",
        "long term borrowings",
        "short term borrowings",
        "total financial liabilities",
    ),
    "inventory": (
        "inventories",
        "inventory",
        "stock in trade",
        "work in progress",
    ),
    "interest_expense": (
        "interest expense",
        "interest paid",
        "interest on borrowings",
        "finance costs paid",
    ),
    "depreciation_amortization": (
        "depreciation and amortization",
        "depreciation and amortisation",
        "depreciation and amortisation expense",
        "depreciation and amortization expense",
        "depreciation amortisation",
        "depreciation amortization",
        "depreciation",
        "amortization",
        "amortisation",
        "d&a",
    ),
    "ebitda": (
        "ebitda",
        "earnings before interest tax depreciation amortization",
    ),
    "dividend_per_share": (
        "dividend per share",
        "dps",
        "interim dividend per share",
        "final dividend per share",
    ),
    "earnings_per_share": (
        "earnings per share",
        "eps",
        "basic eps",
        "diluted eps",
        "basic earnings per share",
        "diluted earnings per share",
        "earnings per equity share",
    ),
    "shares_outstanding": (
        "weighted average shares outstanding",
        "weighted average number of shares",
        "number of shares outstanding",
        "shares outstanding",
    ),
}
_ALIAS_TO_METRIC = {
    re.sub(r"[^a-z0-9]+", " ", alias.casefold()).strip(): metric
    for metric, aliases in _METRIC_ALIASES.items()
    for alias in aliases
}
_COMPACT_ALIAS_TO_METRIC = {
    re.sub(r"[^a-z0-9]+", "", alias.casefold()): metric
    for metric, aliases in _METRIC_ALIASES.items()
    for alias in aliases
}
_CURRENCY_CODES = ("USD", "INR", "EUR", "GBP", "JPY", "CNY", "CAD", "AUD", "CHF", "SGD")
_PERIOD = re.compile(r"\b(?:FY\s*)?(20\d{2})(?:\s*[-/]\s*(\d{2,4}))?\b", re.IGNORECASE)
_QUARTER = re.compile(r"\b(Q[1-4])\s*[- ]?\s*(20\d{2})\b", re.IGNORECASE)
_VALUE = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)")
_GROUPED_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+")
_INDIAN_GROUPED_NUMBER = re.compile(r"\d{1,3}(?:,\d{2})+,\d{3}")


def normalize_metric_label(label: str) -> str | None:
    # Footnote markers commonly follow statement labels, e.g. "Revenue (Note 4)".
    label = re.sub(r"\s*\((?:note\s*)?\d+[a-z]?\)\s*$", "", label, flags=re.IGNORECASE)
    label = re.sub(r"\s*\[\d+[a-z]?\]\s*$", "", label, flags=re.IGNORECASE)
    normalized = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode()
    cleaned = re.sub(r"[^a-z0-9]+", " ", normalized.casefold()).strip()
    direct = _ALIAS_TO_METRIC.get(cleaned)
    if direct:
        return direct
    # Fallback to compact (handles PDF font kerning artifacts like "N et", "eq uity", "in come")
    compact = re.sub(r"[^a-z0-9]+", "", normalized.casefold())
    return _COMPACT_ALIAS_TO_METRIC.get(compact)


def parse_reporting_period(label: str | None) -> str | None:
    if not label:
        return None
    quarter = _QUARTER.search(label)
    if quarter:
        return f"{quarter.group(1).upper()}-{quarter.group(2)}"
    match = _PERIOD.search(label)
    if not match:
        return None
    start, end = match.groups()
    if end:
        end_year = f"20{end}" if len(end) == 2 else end
        return f"FY{start}-{end_year}"
    return start


def _currency_and_symbol(context: str) -> tuple[str | None, str | None, list[str]]:
    upper = context.upper()
    codes = [code for code in _CURRENCY_CODES if re.search(rf"\b{code}\b", upper)]
    if len(codes) > 1:
        return None, None, ["multiple_currencies_detected"]
    if codes:
        code = codes[0]
        return (
            code,
            {
                "USD": "$",
                "INR": "₹",
                "EUR": "€",
                "GBP": "£",
                "JPY": "¥",
                "CNY": "¥",
            }.get(code),
            [],
        )
    if re.search(r"US\$|US DOLLARS?", upper):
        return "USD", "$", []
    if re.search(r"\b(?:INDIAN RUPEES?|RUPEES?)\b|\bRS\.?\s", upper):
        return "INR", "₹", []
    if re.search(r"\bEUROS?\b", upper):
        return "EUR", "€", []
    if re.search(r"\bPOUNDS? STERLING\b", upper):
        return "GBP", "£", []
    symbols = [symbol for symbol in ("₹", "€", "£", "¥", "$", "₩") if symbol in context]
    if symbols:
        if len(symbols) > 1:
            return None, None, ["multiple_currencies_detected"]
        symbol = symbols[0]
        if symbol == "₹":
            return "INR", symbol, []
        if symbol == "€":
            return "EUR", symbol, []
        if symbol == "£":
            return "GBP", symbol, []
        return None, symbol, ["ambiguous_currency_symbol"]
    return None, None, ["currency_not_identified"]


def _unit_scale(context: str) -> str | None:
    text = context.casefold()
    patterns = {
        "crore": r"\b(?:in\s+)?crores?\b",
        "lakh": r"\b(?:in\s+)?lakhs?\b",
        "billion": r"\b(?:in\s+)?billions?\b",
        "million": r"\b(?:in\s+)?millions?\b",
        "thousand": r"\b(?:in\s+)?thousands?\b",
        "hundred": r"\b(?:in\s+)?hundreds?\b",
    }
    matches = [scale for scale, pattern in patterns.items() if re.search(pattern, text)]
    return matches[0] if len(matches) == 1 else None


def _parse_number(
    raw: str | None,
) -> tuple[Decimal | None, ValidationStatus, list[str]]:
    if (
        raw is None
        or not raw.strip()
        or raw.strip().casefold() in {"-", "—", "–", "n/a", "na", "nil"}
    ):
        return None, ValidationStatus.MISSING, ["missing_value"]
    text = raw.strip().replace("−", "-").replace("–", "-").replace("—", "-")
    negative_parentheses = text.startswith("(") and text.endswith(")")
    if negative_parentheses:
        text = text[1:-1].strip()
    text = re.sub(
        r"\b(?:USD|INR|EUR|GBP|JPY|CNY|CAD|AUD|CHF|SGD)\b",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"[$₹€£¥₩%\s]", "", text)
    warnings: list[str] = []
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        if text.count(",") == 1 and re.fullmatch(r"0,\d{3}", text):
            text = text.replace(",", ".")
            warnings.append("decimal_comma_format")
        elif _GROUPED_NUMBER.fullmatch(text) or _INDIAN_GROUPED_NUMBER.fullmatch(text):
            text = text.replace(",", "")
        elif text.count(",") == 1 and re.fullmatch(r"\d+,\d{1,2}", text):
            text = text.replace(",", ".")
            warnings.append("decimal_comma_format")
        else:
            return None, ValidationStatus.INVALID, ["ambiguous_numeric_separator"]
    match = _VALUE.fullmatch(text)
    if not match:
        return None, ValidationStatus.INVALID, ["invalid_numeric_value"]
    try:
        value = Decimal(match.group())
    except InvalidOperation:
        return None, ValidationStatus.INVALID, ["invalid_numeric_value"]
    if negative_parentheses:
        value = -abs(value)
    if value < 0:
        warnings.append("negative_value_review")
    return (
        value,
        ValidationStatus.WARNING if warnings else ValidationStatus.VALID,
        warnings,
    )


def normalize_financial_tables(
    tables: list[FinancialTable],
) -> tuple[list[FinancialValue], list[ProcessingWarning]]:
    values: list[FinancialValue] = []
    warnings: list[ProcessingWarning] = []
    for table in tables:
        context = " ".join([table.context, *[header or "" for header in table.headers]])
        currency, currency_symbol, currency_warnings = _currency_and_symbol(context)
        scale = _unit_scale(context)
        try:
            frame = pd.DataFrame(table.rows, columns=table.headers)
        except (ValueError, TypeError):
            warnings.append(
                ProcessingWarning(
                    code="table_shape_invalid",
                    message="The table rows do not match the detected columns.",
                    page_number=table.page_number,
                    table_ref=table.table_ref,
                )
            )
            continue

        for row_index, row in frame.iterrows():
            cells = [
                None if pd.isna(value) else str(value).strip() for value in row.tolist()
            ]
            if (
                not cells
                or not cells[0]
                or re.search(
                    r"\b(?:particulars|description|notes?)\b", cells[0], re.IGNORECASE
                )
            ):
                continue
            label = cells[0]
            metric_id = normalize_metric_label(label)
            if metric_id is None:
                warnings.append(
                    ProcessingWarning(
                        code="unmapped_financial_label",
                        message="A financial row label could not be mapped confidently.",
                        page_number=table.page_number,
                        table_ref=table.table_ref,
                    )
                )
            for column_index, raw_value in enumerate(cells[1:], start=1):
                header_candidate = (
                    table.headers[column_index]
                    if column_index < len(table.headers)
                    else None
                )
                col_period_candidate = (
                    table.column_periods[column_index]
                    if column_index < len(table.column_periods)
                    else None
                )
                period = parse_reporting_period(header_candidate) or parse_reporting_period(col_period_candidate)
                period_label = header_candidate or col_period_candidate
                if raw_value is None and period is None:
                    continue
                parsed, validation_status, value_warnings = _parse_number(raw_value)
                value_warnings.extend(currency_warnings)
                if currency_warnings and validation_status is ValidationStatus.VALID:
                    validation_status = ValidationStatus.WARNING
                if not period:
                    value_warnings.append("reporting_period_not_identified")
                    if validation_status is ValidationStatus.VALID:
                        validation_status = ValidationStatus.WARNING
                if scale is None:
                    value_warnings.append("unit_scale_not_identified")
                    if validation_status is ValidationStatus.VALID:
                        validation_status = ValidationStatus.WARNING
                if metric_id is None:
                    value_warnings.append("metric_not_mapped")
                    if validation_status is ValidationStatus.VALID:
                        validation_status = ValidationStatus.WARNING
                if table.extraction_method.value == "ocr":
                    if table.confidence is None or table.confidence < 60:
                        value_warnings.append("low_ocr_confidence")
                    if validation_status is ValidationStatus.VALID:
                        validation_status = ValidationStatus.WARNING
                values.append(
                    FinancialValue(
                        statement_type=table.statement_type,
                        metric_label=label,
                        normalized_metric_id=metric_id,
                        value=parsed,
                        reporting_period=period,
                        period_label=period_label,
                        currency=currency,
                        currency_symbol=currency_symbol,
                        unit_scale=scale,
                        source_page=table.page_number,
                        source_table_ref=table.table_ref,
                        extraction_method=table.extraction_method,
                        validation_status=validation_status,
                        confidence=table.confidence,
                        unit="percent"
                        if raw_value and raw_value.strip().endswith("%")
                        else None,
                        warnings=sorted(set(value_warnings)),
                        scope=table.scope,
                        statement_id=table.statement_id,
                        printed_page_number=table.printed_page_number,
                    )
                )
    return values, warnings
