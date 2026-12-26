"""Persist report evidence and deterministic Phase 7 outputs in the worker transaction."""

import json
from decimal import ROUND_HALF_UP, Decimal, localcontext
from uuid import UUID, uuid4

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.modules.financial_analysis.availability import (
    input_availability,
    limitation_messages,
    ratio_availability,
)
from app.modules.financial_analysis.dashboard_contract import (
    ADDITIONAL_STATEMENTS,
    INTERPRETATIONS,
    capture_financials,
    dashboard_ratio_value,
)
from app.modules.financial_analysis.inputs import (
    FinancialInputs,
    build_inputs,
    normalized_amount,
)
from app.modules.financial_analysis.it_services import (
    INDUSTRY,
    PROFILE_ID,
    supported_issuer,
)
from app.modules.financial_analysis.models import (
    ExtractedFinancial,
    FinancialHealthScore,
    FinancialRatio,
    RiskFlag,
)
from app.modules.financial_analysis.periods import fiscal_year, ordered_years
from app.modules.financial_analysis.ratios import RatioResult, compute_all_ratios
from app.modules.financial_analysis.resolution import resolve_disclosures
from app.modules.financial_analysis.risk import RiskFlagResult, assess_risks
from app.modules.financial_analysis.scoring import (
    HealthScoreResult,
    compute_health_score,
)
from app.modules.financial_analysis.scoring_v2 import PROFILE_ID as V2_PROFILE_ID
from app.modules.financial_analysis.scoring_v2 import compute_health_score_v2
from app.modules.pdf_processing.models import (
    ExtractionMethod,
    FinancialValue,
    PDFProcessingResult,
)
from app.modules.reports.models import Report, ReportStatus


class FinancialAnalysisError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _decimal_strings(values: dict) -> dict:
    return {
        key: format(value, "f") if isinstance(value, Decimal) else value
        for key, value in values.items()
    }


def _bounded_decimal(
    value: Decimal | None,
    precision: int,
    scale: int,
) -> tuple[Decimal | None, bool]:
    """Validate and round a Decimal to fit PostgreSQL Numeric(precision, scale).

    Returns ``(bounded_value, overflowed)``. Non-finite or out-of-range values
    return ``(None, True)`` so callers can flag them instead of failing the job.
    """
    if value is None:
        return None, False
    if not value.is_finite():
        return None, True
    quantizer = Decimal(10) ** -scale
    max_abs = Decimal(10) ** (precision - scale)
    with localcontext() as ctx:
        ctx.prec = max(48, precision + 10)
        rounded = value.quantize(quantizer, rounding=ROUND_HALF_UP)
    if abs(rounded) >= max_abs:
        return None, True
    return rounded, False


def _stored_ratio_value(value: Decimal | None) -> Decimal | None:
    bounded, _overflowed = _bounded_decimal(value, 48, 6)
    return bounded


def _persist_extracted_financials(
    report_id: UUID,
    values: list[FinancialValue],
    session: Session,
    *,
    processing_job_id: UUID | None = None,
) -> None:
    if processing_job_id is not None:
        session.execute(
            delete(ExtractedFinancial).where(
                ExtractedFinancial.processing_job_id == processing_job_id
            )
        )
    else:
        session.execute(
            delete(ExtractedFinancial).where(
                ExtractedFinancial.report_id == report_id,
                ExtractedFinancial.processing_job_id.is_(None),
            )
        )
    rows = []
    for item in values:
        confidence = item.confidence
        if confidence is not None and item.extraction_method is ExtractionMethod.OCR:
            confidence /= 100
        warnings = list(item.warnings)
        validation_status = item.validation_status.value
        value, value_overflow = _bounded_decimal(item.value, 25, 6)
        if value_overflow:
            warnings.append("numeric_overflow")
            validation_status = "invalid"
        raw_normalized = (
            normalized_amount(value, item.currency, item.unit_scale)
            if item.unit != "percent"
            else None
        )
        normalized, norm_overflow = _bounded_decimal(raw_normalized, 36, 6)
        if norm_overflow:
            warnings.append("normalized_numeric_overflow")
        rows.append(
            {
                "id": uuid4(),
                "report_id": report_id,
                "processing_job_id": processing_job_id,
                "statement_type": item.statement_type.value,
                "scope": item.scope.value,
                "metric_id": item.normalized_metric_id or "__unknown__",
                "metric_label": item.metric_label,
                "value": value,
                "value_unavailable": value is None,
                "normalized_value": normalized,
                "resolution": item.resolution or None,
                "reporting_period": item.reporting_period,
                "period_label": item.period_label,
                "currency": item.currency,
                "unit_scale": item.unit_scale,
                "source_page": item.source_page,
                "printed_page_number": item.printed_page_number,
                "source_table_ref": item.source_table_ref,
                "statement_id": item.statement_id,
                "extraction_method": item.extraction_method.value,
                "validation_status": validation_status,
                "confidence": Decimal(str(round(confidence, 4)))
                if confidence is not None and 0 <= confidence <= 1
                else None,
                "warnings": json.dumps(sorted(set(warnings))) if warnings else None,
            }
        )
    if rows:
        session.bulk_insert_mappings(ExtractedFinancial, rows)


def _report_inputs(
    report_id: UUID,
    scope: str,
    session: Session,
    *,
    processing_job_id: UUID | None = None,
) -> FinancialInputs:
    stmt = select(ExtractedFinancial).where(
        ExtractedFinancial.report_id == report_id,
        ExtractedFinancial.scope == scope,
        ExtractedFinancial.reporting_period.is_not(None),
    )
    if processing_job_id is not None:
        stmt = stmt.where(ExtractedFinancial.processing_job_id == processing_job_id)
    else:
        stmt = stmt.where(ExtractedFinancial.processing_job_id.is_(None))
    rows = list(session.scalars(stmt))
    return resolve_disclosures(build_inputs(rows), rows)


def _ratio_details(result: RatioResult) -> dict:
    return {
        "formula": result.formula,
        "reason": result.reason,
        "assumptions": result.assumptions,
        "currency": result.currency,
        "input_issues": result.input_issues,
        "availability": ratio_availability(result),
        "verified_zero_inputs": [
            a.evidence()
            for a in dict.fromkeys(result.inputs)
            if a.value == 0 and (a.source or a.components)
        ],
        "inputs": [
            a.evidence()
            for a in dict.fromkeys(result.inputs)
            if a.source or a.components
        ],
    }


def _persist_ratios(
    report_id: UUID,
    ratios: list[RatioResult],
    session: Session,
    *,
    processing_job_id: UUID | None = None,
) -> None:
    if processing_job_id is not None:
        session.execute(
            delete(FinancialRatio).where(
                FinancialRatio.processing_job_id == processing_job_id
            )
        )
    else:
        session.execute(
            delete(FinancialRatio).where(
                FinancialRatio.report_id == report_id,
                FinancialRatio.processing_job_id.is_(None),
            )
        )
    if ratios:
        payloads = []
        for r in ratios:
            stored_val, overflow = _bounded_decimal(r.value, 48, 6)
            calc = _ratio_details(r)
            if overflow:
                calc["availability"] = "extraction_failed"
                calc["reason"] = "numeric_overflow"
            payloads.append(
                {
                    "report_id": report_id,
                    "processing_job_id": processing_job_id,
                    "scope": r.scope,
                    "ratio_id": r.ratio_id,
                    "category": r.category,
                    "display_name": r.display_name,
                    "value": stored_val,
                    "unit": r.unit,
                    "reporting_period": r.reporting_period,
                    "is_meaningful": r.is_meaningful and not overflow,
                    "numerator_ids": json.dumps(r.numerator_ids),
                    "denominator_ids": json.dumps(r.denominator_ids),
                    "missing_inputs": json.dumps(sorted(set(r.missing_inputs))),
                    "calculation": calc,
                }
            )
        session.bulk_insert_mappings(FinancialRatio, payloads)


def _persist_risk_flags(
    report_id: UUID,
    scope: str,
    flags: list[RiskFlagResult],
    session: Session,
    *,
    processing_job_id: UUID | None = None,
) -> None:
    if processing_job_id is not None:
        session.execute(
            delete(RiskFlag).where(RiskFlag.processing_job_id == processing_job_id)
        )
    else:
        session.execute(
            delete(RiskFlag).where(
                RiskFlag.report_id == report_id,
                RiskFlag.processing_job_id.is_(None),
            )
        )
    if flags:
        session.bulk_insert_mappings(
            RiskFlag,
            [
                {
                    "report_id": report_id,
                    "processing_job_id": processing_job_id,
                    "scope": scope,
                    "reporting_period": flag.reporting_period,
                    "rule_id": flag.rule_id,
                    "severity": flag.severity,
                    "title": flag.title,
                    "description": flag.description,
                    "metric_ids": json.dumps(flag.metric_ids),
                    "metric_values": json.dumps(_decimal_strings(flag.metric_values)),
                    "evidence": {
                        "thresholds": _decimal_strings(flag.thresholds),
                        "implications": flag.implications,
                        "inputs": [
                            amount.evidence()
                            for amount in flag.inputs
                            if amount.source or amount.components
                        ],
                    },
                }
                for flag in flags
            ],
        )


def _persist_health_score(
    report_id: UUID,
    scope: str,
    period: str | None,
    health: dict,
    session: Session,
    profile: str,
    *,
    processing_job_id: UUID | None = None,
) -> None:
    if processing_job_id is not None:
        session.execute(
            delete(FinancialHealthScore).where(
                FinancialHealthScore.processing_job_id == processing_job_id,
                FinancialHealthScore.methodology_version == profile,
            )
        )
    else:
        session.execute(
            delete(FinancialHealthScore).where(
                FinancialHealthScore.report_id == report_id,
                FinancialHealthScore.processing_job_id.is_(None),
                FinancialHealthScore.methodology_version == profile,
            )
        )
    if health["overall_score"] is None:
        return
    session.add(
        FinancialHealthScore(
            report_id=report_id,
            processing_job_id=processing_job_id,
            scope=scope,
            reporting_period=period,
            methodology_version=profile,
            overall_score=Decimal(health["overall_score"]),
            grade=health["grade"],
            score_inputs=json.dumps(health["component_scores"]),
            **{
                f"{key}_score": Decimal(value) if value is not None else None
                for key, value in health["category_scores"].items()
            },
            **{
                f"{key}_weight": Decimal(value)
                for key, value in health["applied_weights"].items()
            },
        )
    )


def _cash_position(data: FinancialInputs, period: str) -> dict:
    cash = data.get("cash_and_cash_equivalents", period)
    debt = data.get("total_debt", period)
    if cash is None or debt is None:
        return {"value": None, "reason": "missing_or_unreliable_cash_or_debt"}
    if cash.value < 0 or debt.value < 0 or cash.currency != debt.currency:
        return {"value": None, "reason": "incompatible_cash_or_debt"}
    net_cash = cash.value - debt.value
    return {
        "value": format(net_cash, "f"),
        "unit": "currency_unit",
        "currency": cash.currency,
        "classification": "net_cash"
        if net_cash > 0
        else "net_debt"
        if net_cash < 0
        else "balanced",
        "inputs": [cash.evidence(), debt.evidence()],
    }


def _snapshot(
    report,
    data,
    periods,
    scope,
    health,
    ratios,
    outcome,
    warning_codes,
    processing_result,
    supported,
    profile,
) -> dict:
    history = []
    ratio_index = {(r.ratio_id, r.reporting_period): r for r in ratios}
    for index, period in enumerate(periods):
        row = {
            "reporting_period": period,
            "comparable_to_previous_year": (
                data.comparable(period, periods[index + 1])
                if index + 1 < len(periods)
                else None
            ),
            "period_end": (
                data.dated_periods[period].isoformat()
                if period in data.dated_periods
                else None
            ),
        }
        for metric in (
            "revenue",
            "net_income",
            "total_debt",
            "net_cash_from_operations",
        ):
            amount = data.get(metric, period)
            row[metric] = (
                _decimal_strings(
                    {
                        "value": amount.value,
                        "currency": amount.currency,
                        "unit": "currency_unit",
                        "source": amount.evidence(),
                    }
                )
                if amount
                else {"value": None, "input_issues": data.issues(metric, period)}
            )
        for metric in (
            "operating_profit_margin",
            "net_profit_margin",
            "return_on_equity",
            "current_ratio",
            "free_cash_flow",
            "ocf_to_net_income",
        ):
            ratio = ratio_index[(metric, period)]
            row[metric] = _decimal_strings(
                {
                    "value": _stored_ratio_value(ratio.value),
                    "unit": ratio.unit,
                    "currency": ratio.currency,
                    "reason": ratio.reason,
                    "assumptions": ratio.assumptions,
                }
            )
        row["net_cash"] = _cash_position(data, period)
        history.append(row)
    return {
        "profile": profile,
        "overview": {
            "company_name": report.company_name,
            "industry": INDUSTRY if supported else None,
            "reported_financial_year": report.reporting_period,
            "financial_year": periods[0] if periods else None,
            "scope": scope,
            "report_status": ReportStatus.COMPLETED.value,
            "analysis_outcome": outcome,
        },
        "history": history,
        "latest_indicators": history[0] if history else None,
        "health": health,
        "warning_codes": sorted(warning_codes),
        "financial_input_evidence": data.supporting_evidence,
        "extraction_warnings": [
            {
                "code": w.code,
                "page": w.page_number,
                "table": w.table_ref,
                "severity": w.severity,
            }
            for w in processing_result.warnings
        ],
    }


def _v1_health_snapshot(score: HealthScoreResult) -> dict:
    return {
        "methodology_version": PROFILE_ID,
        **_decimal_strings(
            {
                "overall_score": score.overall_score,
                "coverage_percent": score.coverage,
            }
        ),
        "grade": score.grade,
        "status": score.status,
        "reasons": score.reasons,
        "category_scores": _decimal_strings(score.category_scores),
        "original_weights": _decimal_strings(score.original_weights),
        "applied_weights": _decimal_strings(score.weights_used),
        "category_coverage": score.category_coverage,
        "excluded_metrics": score.excluded_metrics,
        "component_scores": _decimal_strings(score.score_inputs),
    }


def run_financial_analysis(
    report_id: UUID,
    processing_result: PDFProcessingResult,
    session: Session,
    scope_preference: str = "consolidated",
    *,
    profile: str = V2_PROFILE_ID,
    processing_job_id: UUID | None = None,
) -> dict:
    """Persist results scoped to one processing attempt. The worker owns commit and status."""
    if profile not in {PROFILE_ID, V2_PROFILE_ID}:
        raise ValueError("Unsupported scoring methodology version")
    report = session.scalar(
        select(Report).where(Report.id == report_id).with_for_update()
    )
    if report is None or report.deleted_at is not None:
        raise FinancialAnalysisError(
            "report_not_found", "Report does not exist or has been deleted."
        )

    _persist_extracted_financials(
        report_id,
        processing_result.values,
        session,
        processing_job_id=processing_job_id,
    )
    source_supported = processing_result.document_type not in {
        "mixed_period_financial_results",
        "unsupported",
    }
    issuer_supported = supported_issuer(report.company_name)
    supported = source_supported and issuer_supported
    data = FinancialInputs()
    scope = None
    if supported:
        for candidate in dict.fromkeys(
            (scope_preference, "consolidated", "standalone")
        ):
            if candidate not in {"consolidated", "standalone"}:
                continue
            inputs = _report_inputs(
                report_id,
                candidate,
                session,
                processing_job_id=processing_job_id,
            )
            if inputs.values:
                scope, data = candidate, inputs
                break
            if inputs.rejected and not data.rejected:
                data = inputs

    periods = ordered_years([period for _, period in data.values])
    latest = periods[0] if periods else None
    declared_year = fiscal_year(report.reporting_period or "")
    extracted_year = fiscal_year(latest or "")
    period_mismatch = bool(
        supported and declared_year is not None and extracted_year is not None and declared_year != extracted_year
    )
    ratios = compute_all_ratios(data, scope or "unknown", periods)
    if profile == V2_PROFILE_ID:
        # Always align score_period with latest verified extracted year so ratios, risks, and score stay coherent.
        score_period = latest
        prior = str(int(score_period) - 1) if score_period else None
        if prior not in periods:
            prior = None
        health = compute_health_score_v2(
            data, score_period if supported else None, prior
        )
        health["reporting_period"] = score_period
    else:
        score_period = latest
        health = _v1_health_snapshot(compute_health_score(ratios, latest))
    assessments = assess_risks(
        data,
        ratios,
        latest,
        periods[1] if len(periods) > 1 else None,
        periods,
        unavailable_reason="unsupported_report" if not supported else None,
    )
    flags = [risk for risk in assessments if risk.state == "detected"]
    _persist_ratios(report_id, ratios, session, processing_job_id=processing_job_id)
    _persist_risk_flags(
        report_id,
        scope or "unknown",
        flags,
        session,
        processing_job_id=processing_job_id,
    )
    _persist_health_score(
        report_id,
        scope or "unknown",
        score_period,
        health,
        session,
        profile,
        processing_job_id=processing_job_id,
    )

    meaningful = sum(r.is_meaningful for r in ratios)
    warning_codes = {w.code for w in processing_result.warnings}
    warning_codes.update(data.resolution_warnings)
    warning_codes.update(
        reason
        for issues in data.rejected.values()
        for reason in issues
        if reason != "missing_input"
    )
    warning_codes.update(
        r.reason
        for r in ratios
        if r.reason in {"incompatible_currencies", "non_comparable_period"}
    )
    if not issuer_supported:
        warning_codes.add("unsupported_mvp_issuer")
    if period_mismatch:
        warning_codes.add("period_mismatch")
    if supported and not meaningful:
        warning_codes.add("insufficient_reliable_financial_data")
    if supported and health["status"] != "available":
        warning_codes.add(
            "limited_score_coverage"
            if health["status"] == "provisional"
            else "health_score_unavailable"
        )

    outcome = "available"
    if not supported:
        outcome = "unsupported"
    elif not meaningful:
        outcome = "insufficient_data"
    elif processing_result.status != "completed" or health["status"] != "available":
        outcome = "partial"

    report.status = ReportStatus.COMPLETED
    session.flush()
    available_ratios = sorted(
        {
            r.ratio_id
            for r in ratios
            if r.reporting_period == latest and r.is_meaningful and r.value is not None
        }
    )
    counts = {
        state: sum(risk.state == state for risk in assessments)
        for state in ("detected", "not_detected", "not_assessed")
    }
    risk_availability = (
        "unavailable"
        if counts["not_assessed"] == len(assessments)
        else "partial"
        if counts["not_assessed"]
        else "complete"
    )
    limitations = limitation_messages(health, ratios, assessments, latest, outcome)
    if period_mismatch:
        limitations.append(
            f"The uploaded report period ({report.reporting_period}) differs from the latest extracted annual period ({latest}); analysis used {latest}."
        )
    summary = {
        "health_score_availability": health.get(
            "availability",
            "complete" if health["status"] == "available" else health["status"],
        ),
        "risk_assessment_availability": risk_availability,
        "risk_assessment_counts": counts,
        "available_ratio_ids": available_ratios,
        "analysis_limitations": limitations,
    }
    snapshot = _snapshot(
        report,
        data,
        periods,
        scope,
        health,
        ratios,
        outcome,
        warning_codes,
        processing_result,
        issuer_supported,
        profile,
    )
    snapshot.update(summary)
    snapshot["latest_ratio_availability"] = {
        r.ratio_id: {
            "state": ratio_availability(r),
            "reason": r.reason,
            "input_issues": r.input_issues,
        }
        for r in ratios
        if r.reporting_period == latest
    }
    snapshot["risk_assessments"] = [
        {
            "rule_id": risk.rule_id,
            "state": risk.state,
            "name": risk.title,
            "severity": risk.severity,
            "description": risk.description,
            "implications": risk.implications,
            "reporting_period": risk.reporting_period,
            "reason": risk.reason,
            "thresholds": _decimal_strings(risk.thresholds),
            "metric_values": _decimal_strings(risk.metric_values),
            "metric_ids": risk.metric_ids,
            "input_issues": risk.input_issues,
            "input_availability": {
                key: input_availability(codes)
                for key, codes in risk.input_issues.items()
            },
            "inputs": [a.evidence() for a in risk.inputs],
        }
        for risk in assessments
    ]
    for component in health.get("components", {}).values():
        component["availability"] = (
            "verified"
            if component["component_score"] is not None
            and component["value"] is not None
            else input_availability(
                [code for codes in component["input_issues"].values() for code in codes]
                or [component["reason"]]
            )
        )
    supplemental = FinancialInputs()
    if scope:
        supp_stmt = select(ExtractedFinancial).where(
            ExtractedFinancial.report_id == report_id,
            ExtractedFinancial.scope == scope,
            ExtractedFinancial.metric_id.in_(ADDITIONAL_STATEMENTS),
        )
        if processing_job_id is not None:
            supp_stmt = supp_stmt.where(
                ExtractedFinancial.processing_job_id == processing_job_id
            )
        else:
            supp_stmt = supp_stmt.where(
                ExtractedFinancial.processing_job_id.is_(None)
            )
        supplemental = build_inputs(
            list(session.scalars(supp_stmt)),
            statements=ADDITIONAL_STATEMENTS,
        )
    snapshot["dashboard_financials"] = capture_financials(
        data,
        supplemental,
        periods,
        [
            {
                "metric_id": r.ratio_id,
                "reporting_period": r.reporting_period,
                "category": r.category,
                "name": r.display_name,
                "formula": r.formula,
                "interpretation": INTERPRETATIONS[r.ratio_id],
                "measurement": dashboard_ratio_value(
                    format(r.value, "f") if r.value is not None else None,
                    r.unit,
                    _ratio_details(r),
                ),
            }
            for r in ratios
        ],
        snapshot["history"],
    )
    return {
        "document_type": processing_result.document_type,
        "document_format": processing_result.document_format,
        "outcome": outcome,
        "meaningful_ratios": meaningful,
        "score_available": health["overall_score"] is not None,
        "analysis_profile": profile,
        "warning_codes": sorted(warning_codes),
        **summary,
        "snapshot": snapshot,
    }
