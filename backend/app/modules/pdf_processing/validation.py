"""Financial-data checks that report discrepancies without changing extracted values."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from app.modules.pdf_processing.models import (
    FinancialTable,
    FinancialValue,
    ProcessingWarning,
    StatementType,
    ValidationStatus,
)

OCR_ANALYSIS_BLOCKERS = frozenset({
    "low_ocr_confidence", "ocr_layout_unverified", "duplicate_metric_period",
    "balance_sheet_equation_mismatch", "asset_subtotal_mismatch",
    "liability_subtotal_mismatch", "gross_profit_subtotal_mismatch",
    "profit_after_tax_mismatch", "cash_flow_subtotal_mismatch",
    "cash_rollforward_mismatch", "cross_statement_cash_mismatch",
    "currency_not_identified", "ambiguous_currency_symbol", "multiple_currencies_detected",
    "unit_scale_not_identified",
    "inconsistent_currency_or_unit",
})


def ocr_requires_review(
    status: str, confidence: float | None, warnings: list[str]
) -> bool:
    return (
        status in {ValidationStatus.INVALID, ValidationStatus.MISSING}
        or confidence is None
        or confidence < 60
        or bool(OCR_ANALYSIS_BLOCKERS.intersection(warnings))
    )


def _source(value: FinancialValue) -> dict[str, object]:
    return {
        "page_number": value.source_page,
        "printed_page_number": value.printed_page_number,
        "table_ref": value.source_table_ref,
        "metric_label": value.metric_label,
        "value": format(value.value, "f") if value.value is not None else None,
    }


def _warn_value(value: FinancialValue, code: str) -> None:
    if code not in value.warnings:
        value.warnings.append(code)
    if value.validation_status is ValidationStatus.VALID:
        value.validation_status = ValidationStatus.WARNING


def _mismatch_warning(
    code: str, message: str, values: list[FinancialValue]
) -> ProcessingWarning:
    first = values[0]
    return ProcessingWarning(
        code=code,
        message=message,
        page_number=first.source_page,
        table_ref=first.source_table_ref,
        source_references=[_source(value) for value in values],
    )


def _tolerance(value: Decimal) -> Decimal:
    return max(Decimal("0.01"), abs(value) * Decimal("0.005"))


def _reconcile(
    *,
    metrics: dict[str, list[FinancialValue]],
    components: tuple[str, ...],
    total_name: str,
    code: str,
    message: str,
    warnings: list[ProcessingWarning],
) -> None:
    required = (*components, total_name)
    if any(len(metrics.get(name, [])) != 1 for name in required):
        return
    selected = [metrics[name][0] for name in required]
    if any(value.value is None for value in selected) or len({
        (value.currency, value.unit_scale) for value in selected
    }) != 1:
        return
    total = metrics[total_name][0].value
    if total is None:
        return
    component_sum = sum(
        (metrics[name][0].value or Decimal(0) for name in components), Decimal(0)
    )
    if abs(component_sum - total) > _tolerance(total):
        for value in selected:
            _warn_value(value, code)
        warnings.append(_mismatch_warning(code, message, selected))


def validate_financial_values(
    values: list[FinancialValue], tables: list[FinancialTable]
) -> list[ProcessingWarning]:
    warnings: list[ProcessingWarning] = []
    for table in tables:
        if table.warnings:
            warnings.append(
                ProcessingWarning(
                    code="inconsistent_statement_columns",
                    message="One or more rows do not align with the detected statement columns.",
                    page_number=table.page_number,
                    table_ref=table.table_ref,
                    source_references=[
                        {"page_number": table.page_number, "table_ref": table.table_ref}
                    ],
                )
            )

    by_metric_period: dict[tuple[object, ...], list[FinancialValue]] = defaultdict(list)
    statement_groups: dict[tuple[object, ...], dict[str, list[FinancialValue]]] = (
        defaultdict(lambda: defaultdict(list))
    )
    statement_period_metadata: dict[tuple[object, ...], list[FinancialValue]] = (
        defaultdict(list)
    )
    for value in values:
        metric_key = value.normalized_metric_id or " ".join(
            value.metric_label.casefold().split()
        )
        base = (
            value.statement_type,
            value.scope,
            value.statement_id,
            value.reporting_period,
        )
        key = (*base, metric_key, value.currency, value.unit_scale)
        by_metric_period[key].append(value)
        statement_groups[base][metric_key].append(value)
        statement_period_metadata[base].append(value)
        if value.validation_status is ValidationStatus.INVALID:
            warnings.append(
                ProcessingWarning(
                    code="invalid_numeric_value",
                    message="A table cell did not contain a valid financial number.",
                    severity="error",
                    page_number=value.source_page,
                    table_ref=value.source_table_ref,
                    source_references=[_source(value)],
                )
            )
        elif value.validation_status is ValidationStatus.MISSING:
            warnings.append(
                ProcessingWarning(
                    code="missing_financial_value",
                    message="A financial table cell is blank or marked as unavailable.",
                    page_number=value.source_page,
                    table_ref=value.source_table_ref,
                    source_references=[_source(value)],
                )
            )
        for code in value.warnings:
            if code in {
                "negative_value_review",
                "low_ocr_confidence",
                "ambiguous_currency_symbol",
                "currency_not_identified",
                "multiple_currencies_detected",
                "unit_scale_not_identified",
                "ambiguous_reporting_headers",
                "period_columns_unmapped",
            }:
                warnings.append(
                    ProcessingWarning(
                        code=code,
                        message="An extracted value has an uncertainty or review flag.",
                        page_number=value.source_page,
                        table_ref=value.source_table_ref,
                        source_references=[_source(value)],
                    )
                )

    for same_key in by_metric_period.values():
        if len(same_key) > 1:
            for value in same_key:
                _warn_value(value, "duplicate_metric_period")
            warnings.append(
                _mismatch_warning(
                    "duplicate_metric_period",
                    "More than one value was extracted for the same statement, metric, period, currency, and unit; none was selected automatically.",
                    same_key,
                )
            )

    for base, metrics in statement_groups.items():
        statement_type, _scope, _statement_id, period = base
        all_values = statement_period_metadata[base]
        currencies = {value.currency for value in all_values if value.currency}
        scales = {value.unit_scale for value in all_values if value.unit_scale}
        if len(currencies) > 1 or len(scales) > 1:
            for value in all_values:
                if value.extraction_method.value == "ocr":
                    _warn_value(value, "inconsistent_currency_or_unit")
            warnings.append(
                _mismatch_warning(
                    "inconsistent_currency_or_unit",
                    "A statement period contains multiple detected currencies or unit scales; values were kept separate.",
                    all_values,
                )
            )

        if statement_type is StatementType.BALANCE_SHEET:
            _reconcile(
                metrics=metrics,
                components=("total_liabilities", "total_equity"),
                total_name="total_assets",
                code="balance_sheet_equation_mismatch",
                message=f"Balance Sheet totals do not reconcile for reporting period {period or 'unknown'}.",
                warnings=warnings,
            )
            _reconcile(
                metrics=metrics,
                components=("current_assets", "non_current_assets"),
                total_name="total_assets",
                code="asset_subtotal_mismatch",
                message=f"Current and non-current assets do not reconcile to total assets for period {period or 'unknown'}.",
                warnings=warnings,
            )
            _reconcile(
                metrics=metrics,
                components=("current_liabilities", "non_current_liabilities"),
                total_name="total_liabilities",
                code="liability_subtotal_mismatch",
                message=f"Current and non-current liabilities do not reconcile to total liabilities for period {period or 'unknown'}.",
                warnings=warnings,
            )
        elif statement_type is StatementType.INCOME_STATEMENT:
            revenue = metrics.get("revenue", [])
            cost = metrics.get("cost_of_revenue", [])
            gross = metrics.get("gross_profit", [])
            if len(revenue) == len(cost) == len(gross) == 1 and all(
                item.value is not None for item in (revenue[0], cost[0], gross[0])
            ):
                selected = [revenue[0], cost[0], gross[0]]
                expected_gross = (revenue[0].value or Decimal(0)) - abs(
                    cost[0].value or Decimal(0)
                )
                actual_gross = gross[0].value
                if actual_gross is not None and abs(
                    expected_gross - actual_gross
                ) > _tolerance(actual_gross):
                    for value in selected:
                        _warn_value(value, "gross_profit_subtotal_mismatch")
                    warnings.append(
                        _mismatch_warning(
                            "gross_profit_subtotal_mismatch",
                            f"Revenue, cost of revenue, and gross profit do not reconcile for period {period or 'unknown'}.",
                            selected,
                        )
                    )
            _reconcile(
                metrics=metrics,
                components=("tax_expense", "net_income"),
                total_name="profit_before_tax",
                code="profit_after_tax_mismatch",
                message=f"Profit before tax, tax expense, and net income do not reconcile for period {period or 'unknown'}.",
                warnings=warnings,
            )
        elif statement_type is StatementType.CASH_FLOW_STATEMENT:
            _reconcile(
                metrics=metrics,
                components=(
                    "net_cash_from_operations",
                    "net_cash_from_investing",
                    "net_cash_from_financing",
                ),
                total_name="net_change_in_cash",
                code="cash_flow_subtotal_mismatch",
                message=f"Cash flow subtotals do not reconcile for period {period or 'unknown'}.",
                warnings=warnings,
            )

        opening = metrics.get("beginning_cash", [])
        change = metrics.get("net_change_in_cash", [])
        closing = metrics.get("ending_cash", [])
        if len(opening) == len(change) == len(closing) == 1:
            selected = [opening[0], change[0], closing[0]]
            if all(item.value is not None for item in selected) and len({
                (item.currency, item.unit_scale) for item in selected
            }) == 1:
                expected = (opening[0].value or Decimal(0)) + (
                    change[0].value or Decimal(0)
                )
                actual = closing[0].value
                exchange = metrics.get("cash_exchange_effect", [])
                if exchange and (len(exchange) != 1 or exchange[0].value is None or
                                 (exchange[0].currency, exchange[0].unit_scale) !=
                                 (selected[0].currency, selected[0].unit_scale)):
                    continue
                # Some statements include FX in the change line; others show it separately.
                fx = exchange[0].value if exchange else Decimal(0)
                if actual is not None and fx is not None and min(abs(expected - actual), abs(expected + fx - actual)) > _tolerance(actual):
                    for item in selected:
                        _warn_value(item, "cash_rollforward_mismatch")
                    warnings.append(
                        _mismatch_warning(
                            "cash_rollforward_mismatch",
                            f"Opening cash plus net cash movement does not match closing cash for period {period or 'unknown'}.",
                            selected,
                        )
                    )

    # Cross-statement closing cash comparison, isolated by reporting scope and period.
    cash_groups: dict[tuple[object, ...], dict[str, list[FinancialValue]]] = (
        defaultdict(lambda: defaultdict(list))
    )
    for value in values:
        key = (value.reporting_period, value.currency, value.unit_scale, value.scope)
        if (
            value.normalized_metric_id == "cash_and_cash_equivalents"
            and value.statement_type is StatementType.BALANCE_SHEET
        ):
            cash_groups[key]["balance_sheet_cash"].append(value)
        elif (
            value.normalized_metric_id == "ending_cash"
            and value.statement_type is StatementType.CASH_FLOW_STATEMENT
        ):
            cash_groups[key]["cash_flow_ending_cash"].append(value)
    for (period, _currency, _scale, _scope), metrics in cash_groups.items():
        if (
            len(metrics.get("balance_sheet_cash", [])) != 1
            or len(metrics.get("cash_flow_ending_cash", [])) != 1
        ):
            continue
        balance_cash = metrics["balance_sheet_cash"][0]
        cash_flow = metrics["cash_flow_ending_cash"][0]
        if balance_cash.value is None or cash_flow.value is None:
            continue
        if abs(balance_cash.value - cash_flow.value) > _tolerance(balance_cash.value):
            _warn_value(balance_cash, "cross_statement_cash_mismatch")
            _warn_value(cash_flow, "cross_statement_cash_mismatch")
            warnings.append(
                _mismatch_warning(
                    "cross_statement_cash_mismatch",
                    f"Closing cash values differ across statements for reporting period {period or 'unknown'}.",
                    [balance_cash, cash_flow],
                )
            )

    periods_by_statement: dict[tuple[StatementType, object], set[str]] = defaultdict(
        set
    )
    for value in values:
        if value.reporting_period:
            periods_by_statement[(value.statement_type, value.scope)].add(
                value.reporting_period
            )
    for (statement_type, _scope), periods in periods_by_statement.items():
        if len(periods) > 8:
            warnings.append(
                ProcessingWarning(
                    code="too_many_reporting_periods",
                    message=f"{statement_type.value} contains an unusually large number of reporting periods.",
                )
            )
    return warnings
