"""Persistence and orchestration service for Phase 7 financial analysis.

Coordinates:
1. Scope determination
2. Bulk persistence of extracted financial values
3. In-memory metric resolution for duplicate/competing values
4. Multi-period ratio calculation
5. Rule-based risk detection
6. Health score computation
7. Idempotent persistence to relational database
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Sequence
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.modules.financial_analysis.models import (
    ExtractedFinancial,
    FinancialHealthScore,
    FinancialRatio,
    RiskFlag,
)
from app.modules.financial_analysis.ratios import RatioResult, compute_all_ratios
from app.modules.financial_analysis.risk import RiskFlagResult, detect_risks
from app.modules.financial_analysis.scoring import (
    HealthScoreResult,
    ScoringError,
    compute_health_score,
)
from app.modules.pdf_processing.models import (
    FinancialValue,
    PDFProcessingResult,
    StatementScope,
    ValidationStatus,
)
from app.modules.reports.models import Report, ReportStatus


class FinancialAnalysisError(Exception):
    """Raised when financial analysis execution or persistence fails."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _select_scope(
    values: Sequence[FinancialValue],
    scope_preference: str = "consolidated",
) -> str:
    """
    Select primary scope for ratio analysis.
    Prefers consolidated; falls back to standalone if no consolidated values exist.
    """
    scopes = {v.scope.value for v in values if v.value is not None}
    if scope_preference in scopes:
        return scope_preference
    if StatementScope.CONSOLIDATED.value in scopes:
        return StatementScope.CONSOLIDATED.value
    if StatementScope.STANDALONE.value in scopes:
        return StatementScope.STANDALONE.value
    return StatementScope.UNKNOWN.value


def _persist_extracted_financials(
    report_id: UUID,
    values: Sequence[FinancialValue],
    session: Session,
) -> None:
    """Bulk-insert all extracted values with full provenance. Idempotent."""
    session.execute(
        delete(ExtractedFinancial).where(ExtractedFinancial.report_id == report_id)
    )

    rows: list[dict[str, object]] = []
    for val in values:
        conf = (
            Decimal(str(round(val.confidence, 4)))
            if val.confidence is not None
            else None
        )
        warn_json = json.dumps(list(val.warnings)) if val.warnings else None

        rows.append(
            {
                "report_id": report_id,
                "statement_type": val.statement_type.value,
                "scope": val.scope.value,
                "metric_id": val.normalized_metric_id or "__unknown__",
                "metric_label": val.metric_label,
                "value": val.value,
                "value_unavailable": val.value is None,
                "reporting_period": val.reporting_period,
                "period_label": val.period_label,
                "currency": val.currency,
                "unit_scale": val.unit_scale,
                "source_page": val.source_page,
                "printed_page_number": val.printed_page_number,
                "source_table_ref": val.source_table_ref,
                "statement_id": val.statement_id,
                "extraction_method": val.extraction_method.value,
                "validation_status": val.validation_status.value,
                "confidence": conf,
                "warnings": warn_json,
            }
        )

    if rows:
        session.bulk_insert_mappings(ExtractedFinancial, rows)  # type: ignore[arg-type]


_PRIMARY_STATEMENTS: dict[str, str] = {
    "revenue": "income_statement",
    "cost_of_revenue": "income_statement",
    "gross_profit": "income_statement",
    "operating_expenses": "income_statement",
    "operating_income": "income_statement",
    "ebitda": "income_statement",
    "profit_before_tax": "income_statement",
    "tax_expense": "income_statement",
    "net_income": "income_statement",
    "finance_costs": "income_statement",
    "earnings_per_share": "income_statement",
    "shares_outstanding": "income_statement",
    "total_assets": "balance_sheet",
    "current_assets": "balance_sheet",
    "non_current_assets": "balance_sheet",
    "trade_receivables": "balance_sheet",
    "inventory": "balance_sheet",
    "cash_and_cash_equivalents": "balance_sheet",
    "total_equity": "balance_sheet",
    "share_capital": "balance_sheet",
    "reserves": "balance_sheet",
    "retained_earnings": "balance_sheet",
    "total_liabilities": "balance_sheet",
    "current_liabilities": "balance_sheet",
    "non_current_liabilities": "balance_sheet",
    "total_debt": "balance_sheet",
    "net_cash_from_operations": "cash_flow_statement",
    "net_cash_from_investing": "cash_flow_statement",
    "net_cash_from_financing": "cash_flow_statement",
    "capital_expenditure": "cash_flow_statement",
    "beginning_cash": "cash_flow_statement",
    "ending_cash": "cash_flow_statement",
    "net_change_in_cash": "cash_flow_statement",
}


def _build_financials_dict(
    report_id: UUID,
    scope: str,
    session: Session,
) -> dict[str, dict[str, Decimal | None]]:
    """
    Query extracted financials and build mapping:
    {metric_id: {reporting_period: value}}

    Resolves multiple values for the same (metric_id, period) by:
    1. Primary statement type match (e.g. revenue from income_statement > notes)
    2. Validation status: valid > warning > others
    3. Positive sign for naturally positive metrics
    4. Top-level magnitude (e.g. consolidated total > footnote breakup)
    5. Earliest source page (main financial statements precede notes)
    """
    stmt = (
        select(ExtractedFinancial)
        .where(
            ExtractedFinancial.report_id == report_id,
            ExtractedFinancial.scope == scope,
            ExtractedFinancial.reporting_period.isnot(None),
        )
    )
    records = session.scalars(stmt).all()

    # Group by (metric_id, reporting_period)
    grouped: dict[tuple[str, str], list[ExtractedFinancial]] = {}
    for r in records:
        key = (r.metric_id, r.reporting_period)  # type: ignore[arg-type]
        grouped.setdefault(key, []).append(r)

    financials: dict[str, dict[str, Decimal | None]] = {}

    def _quality_score(item: ExtractedFinancial) -> tuple[int, int, int, Decimal, int]:
        status_rank = 0
        if item.validation_status == ValidationStatus.VALID.value:
            status_rank = 3
        elif item.validation_status == ValidationStatus.WARNING.value:
            status_rank = 2
        elif item.validation_status == ValidationStatus.MISSING.value:
            status_rank = 1

        expected_stmt = _PRIMARY_STATEMENTS.get(item.metric_id)
        stmt_match = 1 if expected_stmt and item.statement_type == expected_stmt else 0

        # Naturally positive metrics prefer positive values
        sign_bonus = 1 if item.value is not None and item.value > Decimal("0") else 0

        val = item.value if item.value is not None else Decimal("0")
        mag = (
            val
            if item.metric_id in (
                "revenue",
                "trade_receivables",
                "total_assets",
                "current_assets",
                "total_equity",
                "net_cash_from_operations",
            )
            else Decimal("0")
        )

        page_rank = -item.source_page if item.source_page is not None else 0
        return (stmt_match, status_rank, sign_bonus, mag, page_rank)

    for (metric_id, period), items in grouped.items():
        if metric_id == "__unknown__":
            continue
        # Pick highest quality candidate
        best = max(items, key=_quality_score)
        financials.setdefault(metric_id, {})[period] = best.value

    return financials


def _persist_ratios(
    report_id: UUID,
    ratios: Sequence[RatioResult],
    session: Session,
) -> None:
    """Persist computed ratios into financial_ratios table. Idempotent."""
    session.execute(
        delete(FinancialRatio).where(FinancialRatio.report_id == report_id)
    )

    rows: list[dict[str, object]] = []
    for r in ratios:
        rows.append(
            {
                "report_id": report_id,
                "scope": r.scope,
                "ratio_id": r.ratio_id,
                "category": r.category,
                "display_name": r.display_name,
                "value": r.value,
                "unit": r.unit,
                "reporting_period": r.reporting_period,
                "numerator_ids": json.dumps(r.numerator_ids),
                "denominator_ids": json.dumps(r.denominator_ids),
                "missing_inputs": json.dumps(r.missing_inputs),
                "is_meaningful": r.is_meaningful,
            }
        )

    if rows:
        session.bulk_insert_mappings(FinancialRatio, rows)  # type: ignore[arg-type]


def _persist_risk_flags(
    report_id: UUID,
    scope: str,
    period: str,
    flags: Sequence[RiskFlagResult],
    session: Session,
) -> None:
    """Persist triggered risk flags into risk_flags table. Idempotent."""
    session.execute(
        delete(RiskFlag).where(RiskFlag.report_id == report_id)
    )

    rows: list[dict[str, object]] = []
    for f in flags:
        # Convert metric values to string representations for JSON storage
        mv_json = {
            k: str(v) if v is not None else None for k, v in f.metric_values.items()
        }
        rows.append(
            {
                "report_id": report_id,
                "scope": scope,
                "reporting_period": period,
                "rule_id": f.rule_id,
                "severity": f.severity,
                "title": f.title,
                "description": f.description,
                "metric_ids": json.dumps(f.metric_ids),
                "metric_values": json.dumps(mv_json),
            }
        )

    if rows:
        session.bulk_insert_mappings(RiskFlag, rows)  # type: ignore[arg-type]


def _persist_health_score(
    report_id: UUID,
    scope: str,
    period: str,
    score: HealthScoreResult,
    session: Session,
) -> None:
    """Persist or upsert financial health score for report. Idempotent."""
    session.execute(
        delete(FinancialHealthScore).where(
            FinancialHealthScore.report_id == report_id,
            FinancialHealthScore.scope == scope,
        )
    )

    score_inputs_json = json.dumps({k: str(v) for k, v in score.score_inputs.items()})

    fhs = FinancialHealthScore(
        report_id=report_id,
        scope=scope,
        reporting_period=period,
        overall_score=score.overall_score,
        grade=score.grade,
        profitability_score=score.category_scores.get("profitability"),
        liquidity_score=score.category_scores.get("liquidity"),
        leverage_score=score.category_scores.get("leverage"),
        cash_flow_quality_score=score.category_scores.get("cash_flow_quality"),
        growth_score=score.category_scores.get("growth"),
        profitability_weight=score.weights_used.get("profitability", Decimal("0.30")),
        liquidity_weight=score.weights_used.get("liquidity", Decimal("0.20")),
        leverage_weight=score.weights_used.get("leverage", Decimal("0.25")),
        cash_flow_quality_weight=score.weights_used.get("cash_flow_quality", Decimal("0.15")),
        growth_weight=score.weights_used.get("growth", Decimal("0.10")),
        score_inputs=score_inputs_json,
    )
    session.add(fhs)


# ---------------------------------------------------------------------------
# Main Pipeline Entry Point
# ---------------------------------------------------------------------------


def run_financial_analysis(
    report_id: UUID,
    processing_result: PDFProcessingResult,
    session: Session,
    scope_preference: str = "consolidated",
) -> None:
    """
    Executes Phase 7 financial analysis pipeline for a report:
    1. Persist all FinancialValue records to extracted_financials
    2. Determine primary scope (consolidated vs standalone)
    3. Build in-memory normalized financials dictionary
    4. Compute 17 financial ratios across all detected reporting periods
    5. Detect financial risks using the 7 rule-based risk detectors
    6. Compute weighted health score and grade
    7. Update Report status to COMPLETED
    """
    report = session.get(Report, report_id)
    if report is None or report.deleted_at is not None:
        raise FinancialAnalysisError(
            code="report_not_found",
            message=f"Report {report_id} does not exist or has been deleted.",
        )

    # 1. Persist raw extracted values
    _persist_extracted_financials(report_id, processing_result.values, session)

    # 2. Select primary scope
    scope = _select_scope(processing_result.values, scope_preference)

    # 3. Build normalized financials dict
    financials = _build_financials_dict(report_id, scope, session)

    # Collect and sort all distinct reporting periods descending
    all_periods_set: set[str] = set()
    for periods_dict in financials.values():
        all_periods_set.update(periods_dict.keys())

    # Fallback to report.reporting_period if no explicit period extracted
    if not all_periods_set:
        all_periods = [report.reporting_period]
    else:
        # Sort periods descending (e.g. FY2024 before FY2023)
        all_periods = sorted(list(all_periods_set), reverse=True)

    latest_period = all_periods[0]
    prior_period = all_periods[1] if len(all_periods) > 1 else None

    # 4. Compute all ratios across all periods
    ratios = compute_all_ratios(financials, scope, all_periods)
    _persist_ratios(report_id, ratios, session)

    # 5. Detect risks for latest period
    flags = detect_risks(financials, ratios, latest_period, prior_period, all_periods)
    _persist_risk_flags(report_id, scope, latest_period, flags, session)

    # 6. Compute health score for latest period
    try:
        health_score = compute_health_score(ratios, latest_period)
        _persist_health_score(report_id, scope, latest_period, health_score, session)
    except ScoringError:
        # If no categories could be scored (e.g. sparse non-financial PDF),
        # log warning and leave health score unpopulated rather than aborting.
        pass

    # 7. Mark report status as completed
    report.status = ReportStatus.COMPLETED
    session.flush()

