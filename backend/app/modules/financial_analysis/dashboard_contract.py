"""Attempt-scoped dashboard contract assembled from existing financial analysis."""

from copy import deepcopy
from datetime import date
from decimal import Decimal, localcontext
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.financial_analysis.availability import input_availability
from app.modules.financial_analysis.inputs import Amount, FinancialInputs
from app.modules.financial_analysis.periods import closing_date, fiscal_year
from app.modules.reports.models import ProcessingJob, ProcessingJobStatus, Report

VERSION = "fininsight_dashboard_v1"
STATEMENTS = {
    "income_statement": (
        "revenue",
        "gross_profit",
        "reported_operating_income",
        "ebitda",
        "finance_costs",
        "tax_expense",
        "net_income",
    ),
    "balance_sheet": (
        "current_assets",
        "total_assets",
        "cash_and_cash_equivalents",
        "trade_receivables",
        "inventory",
        "current_liabilities",
        "total_liabilities",
        "total_debt",
        "total_equity",
    ),
    "cash_flow_statement": (
        "net_cash_from_operations",
        "net_cash_from_investing",
        "net_cash_from_financing",
        "capital_expenditure",
        "free_cash_flow",
    ),
}
ADDITIONAL_STATEMENTS = {
    "tax_expense": "income_statement",
    "total_liabilities": "balance_sheet",
    "net_cash_from_investing": "cash_flow_statement",
    "net_cash_from_financing": "cash_flow_statement",
}

INDICATORS = (
    "revenue",
    "reported_operating_profit_margin",
    "net_income",
    "return_on_equity",
    "ocf_to_net_income",
    "net_cash",
)
TREND_METRICS = (
    "revenue",
    "net_income",
    "reported_operating_profit_margin",
    "management_adjusted_operating_profit_margin",
    "net_cash_from_operations",
    "free_cash_flow",
    "total_debt",
    "current_ratio",
    "net_cash",
)
INTERPRETATIONS = {
    "gross_profit_margin": "Revenue retained after direct costs.",
    "net_profit_margin": "After-tax profit earned per unit of revenue.",
    "operating_profit_margin": "Operating profit earned per unit of revenue on the stated basis.",
    "return_on_equity": "Profit relative to the equity used in the calculation.",
    "return_on_assets": "Profit generated relative to assets employed.",
    "ebitda_margin": "Earnings before interest, tax, depreciation and amortization relative to revenue.",
    "current_ratio": "Current assets available per unit of current liabilities.",
    "quick_ratio": "Current assets excluding inventory per unit of current liabilities.",
    "cash_ratio": "Cash and eligible liquid investments relative to current liabilities.",
    "debt_to_equity": "Interest-bearing debt relative to the equity used in the calculation.",
    "interest_coverage": "Operating earnings available to cover verified debt interest.",
    "debt_to_assets": "Share of assets financed by interest-bearing debt.",
    "asset_turnover": "Revenue generated per unit of assets employed.",
    "receivable_days": "Estimated average time to collect trade receivables.",
    "ocf_to_net_income": "Operating cash generated per unit of reported profit.",
    "free_cash_flow": "Operating cash flow after capital expenditure.",
    "capex_intensity": "Share of revenue spent on capital expenditure.",
    "revenue_growth": "Change in revenue from the comparable prior year.",
    "net_income_growth": "Change in net profit from the comparable prior year.",
    "ocf_growth": "Change in operating cash flow from the comparable prior year.",
    "operating_cash_flow_margin": "Operating cash generated per unit of sales.",
}
_RATIO_CATEGORIES = (
    "profitability",
    "liquidity",
    "leverage",
    "efficiency",
    "cash_flow_quality",
    "growth",
)


def _money(amount: Amount | None, reasons: list[str]) -> dict:
    if amount is None:
        return _unavailable("currency_unit", reasons)
    evidence = amount.evidence()
    return {
        "value": format(amount.value, "f"),
        "currency": amount.currency,
        "unit": "currency_unit",
        "availability": "verified",
        "origin": "derived" if amount.components else "reported",
        "basis": evidence.get("accounting_basis"),
        "method": amount.method,
        "zero_kind": ("derived" if amount.components else "reported")
        if amount.value == 0
        else None,
        "inputs": [evidence],
        "reason_codes": [],
    }


def _unavailable(unit: str, reasons: list[str]) -> dict:
    return {
        "value": None,
        "currency": None,
        "unit": unit,
        "availability": input_availability(reasons),
        "origin": None,
        "basis": None,
        "inputs": [],
        "reason_codes": reasons,
    }


def dashboard_ratio_value(value: str | None, unit: str, calculation: dict) -> dict:
    reasons = [calculation["reason"]] if calculation.get("reason") else []
    return {
        "value": value,
        "currency": calculation.get("currency"),
        "unit": unit,
        "availability": calculation.get(
            "availability",
            "verified" if value is not None else input_availability(reasons),
        ),
        "origin": "derived" if value is not None else None,
        "basis": None,
        "inputs": calculation.get("inputs", []),
        "reason_codes": reasons,
        "input_issues": calculation.get("input_issues", {}),
        "assumptions": calculation.get("assumptions", []),
    }


def capture_financials(
    data: FinancialInputs,
    additional: FinancialInputs,
    periods: list[str],
    ratios: list[dict],
    history: list[dict],
) -> dict:
    """Freeze only verified statement facts and ratio results with the producing attempt."""
    by_period = {period: {} for period in periods}
    for record in ratios:
        by_period[record["reporting_period"]][record["metric_id"]] = {
            **record["measurement"],
            "formula": record["formula"],
        }
    for row in history:
        period = row["reporting_period"]
        values = by_period[period]
        for fields in STATEMENTS.values():
            for metric in fields:
                if metric in values:
                    continue
                inputs = additional if metric in ADDITIONAL_STATEMENTS else data
                amount = inputs.get(metric, period)
                if (
                    amount
                    and amount.end_date
                    and period in data.dated_periods
                    and amount.end_date != data.dated_periods[period]
                ):
                    values[metric] = _unavailable(
                        "currency_unit", ["incompatible_reporting_periods"]
                    )
                    continue
                values[metric] = _money(amount, inputs.issues(metric, period))
        cash = row["net_cash"]
        cash_issues = {
            metric: data.issues(metric, period)
            for metric in ("cash_and_cash_equivalents", "total_debt")
            if data.get(metric, period) is None
        }
        values["net_cash"] = dashboard_ratio_value(
            cash.get("value"),
            "currency_unit",
            {
                **cash,
                "input_issues": cash_issues,
                "availability": "verified"
                if cash.get("value") is not None
                else input_availability(
                    data.issues("total_debt", period)
                    if data.get("total_debt", period) is None
                    else [cash["reason"]]
                ),
            },
        )
        revenue = data.get("revenue", period)
        fcf = values.get("free_cash_flow", {})
        ocf = data.get("net_cash_from_operations", period)
        if (
            values["capital_expenditure"]["value"] is None
            and ocf
            and fcf.get("value") is not None
        ):
            # The existing free cash flow calculation has verified both inputs.
            with localcontext() as context:
                context.prec = 48
                capex = ocf.value - Decimal(fcf["value"])
            values["capital_expenditure"] = {
                **dashboard_ratio_value(format(capex, "f"), "currency_unit", fcf),
                "formula": "Operating cash flow − Free cash flow",
            }
        operating = data.get("reported_operating_income", period)
        values["reported_operating_profit_margin"] = _unavailable(
            "percent",
            data.issues("reported_operating_income", period)
            if operating is None
            else data.issues("revenue", period),
        )
        if operating is not None and revenue is not None:
            if operating.currency != revenue.currency or (
                operating.end_date
                and revenue.end_date
                and operating.end_date != revenue.end_date
            ):
                values["reported_operating_profit_margin"] = _unavailable(
                    "percent", ["incompatible_operating_profit_inputs"]
                )
            elif revenue.value <= 0:
                values["reported_operating_profit_margin"] = _unavailable(
                    "percent", ["financially_inapplicable_denominator"]
                )
            else:
                with localcontext() as context:
                    context.prec = 48
                    value = format(operating.value / revenue.value * 100, "f")
                values["reported_operating_profit_margin"] = dashboard_ratio_value(
                    value,
                    "percent",
                    {
                        "currency": operating.currency,
                        "inputs": [operating.evidence(), revenue.evidence()],
                    },
                )
                values["reported_operating_profit_margin"]["basis"] = "reported"
                values["reported_operating_profit_margin"]["formula"] = (
                    "Reported operating profit / Revenue × 100"
                )
        selected = data.get("operating_income", period)
        if selected:
            values["operating_profit_margin"]["basis"] = selected.evidence().get(
                "accounting_basis"
            )
        if selected and selected.evidence().get("accounting_basis", "").startswith(
            "management_"
        ):
            values["management_adjusted_operating_profit_margin"] = {
                **values["operating_profit_margin"],
                "basis": selected.evidence()["accounting_basis"],
            }
    # Ratios are referenced by period and metric so their evidence is stored once here.
    return {
        "version": VERSION,
        "measurements": by_period,
        "ratio_catalog": [
            {
                key: value
                for key, value in row.items()
                if key not in {"measurement", "formula"}
            }
            for row in ratios
        ],
    }


def _compatible(
    previous: dict, current: dict, period_dates: dict, *, consecutive: bool
) -> bool:
    if not previous["period"] or not current["period"]:
        return False
    first = period_dates.get(previous["period"])
    second = period_dates.get(current["period"])
    return bool(
        first
        and second
        and (
            (first.month, first.day) == (second.month, second.day)
            or first.month == second.month == 2
            and {first.day, second.day} <= {28, 29}
        )
        and (not consecutive or second.year == first.year + 1)
        and previous["scope"]
        and previous["scope"] == current["scope"]
        and previous["currency"]
        and previous["currency"] == current["currency"]
        and previous["basis"] == current["basis"]
        and previous.get("formula") == current.get("formula")
        and previous["unit"] == current["unit"]
        and previous.get("assumptions", []) == current.get("assumptions", [])
    )


def _change(previous: dict | None, current: dict, period_dates: dict) -> dict | None:
    if (
        not previous
        or previous["value"] is None
        or current["value"] is None
        or not _compatible(previous, current, period_dates, consecutive=True)
    ):
        return None
    with localcontext() as context:
        context.prec = 48
        now, prior = Decimal(current["value"]), Decimal(previous["value"])
        delta = now - prior
        if current["unit"] == "percent":
            return {"value": format(delta, "f"), "unit": "percentage_points"}
        if current["unit"] in {"ratio", "times", "days"}:
            return {"value": format(delta, "f"), "unit": current["unit"]}
        if prior > 0 and now >= 0:
            return {"value": format(delta / prior * 100, "f"), "unit": "percent"}
        return {"value": format(delta, "f"), "unit": current["unit"]}


def _source_period_ends(inputs: list[dict], year: str) -> set[date]:
    ends = set()
    for item in inputs:
        end = closing_date(item.get("period_label"))
        if end and end.year == fiscal_year(year):
            ends.add(end)
        ends.update(_source_period_ends(item.get("inputs", []), year))
    return ends


def build_dashboard_contract(
    snapshot: dict,
    report_id: UUID,
    attempt_id: UUID,
    *,
    technical_status: str = "completed",
    report_status: str | None = None,
) -> dict:
    """Read a successful attempt snapshot without recalculating ratios or scores."""
    overview = snapshot.get("overview") or {}
    health = deepcopy(snapshot.get("health") or {})
    assessment_rows = deepcopy(snapshot.get("risk_assessments") or [])
    stored = snapshot.get("dashboard_financials")
    if stored is not None and stored.get("version") != VERSION:
        raise ValueError("Unsupported dashboard financial contract version")
    legacy = stored is None
    stored = stored or {}
    periods = {row["reporting_period"]: row for row in snapshot.get("history", [])}
    chronological = sorted(periods, key=lambda year: fiscal_year(year) or 0)
    measurements = stored.get("measurements", {})
    period_dates = {}
    for year, row in periods.items():
        dates = {
            end
            for metric in (
                "revenue",
                "reported_operating_income",
                "current_assets",
                "net_cash_from_operations",
                *ADDITIONAL_STATEMENTS,
            )
            for end in _source_period_ends(
                measurements.get(year, {}).get(metric, {}).get("inputs", []), year
            )
        }
        if row.get("period_end"):
            dates.add(date.fromisoformat(row["period_end"]))
        period_dates[year] = next(iter(dates)) if len(dates) == 1 else None
    scope = overview.get("scope")
    latest = overview.get("financial_year")
    revenue = (
        measurements.get(latest, {}).get("revenue")
        or periods.get(latest, {}).get("revenue")
        or {}
    )
    evidence = revenue.get("inputs") or (
        [revenue["source"]] if revenue.get("source") else []
    )
    reporting_calendar = {
        year: end.isoformat() if end else None for year, end in period_dates.items()
    }

    def point(metric, year, unit="currency_unit"):
        value = measurements.get(year, {}).get(metric)
        if value is None and legacy:
            prior = periods.get(year, {}).get(metric)
            if prior and prior.get("value") is not None:
                source = (
                    [prior["source"]]
                    if prior.get("source")
                    else prior.get("inputs", [])
                )
                value = {
                    **dashboard_ratio_value(
                        prior["value"],
                        prior.get("unit", unit),
                        {**prior, "inputs": source},
                    ),
                    "origin": "reported" if prior.get("source") else "derived",
                }
        if value is None:
            value = _unavailable(
                unit,
                ["legacy_snapshot_missing_evidence" if legacy else "missing_input"],
            )
        return {
            **deepcopy(value),
            "metric_id": metric,
            "period": year,
            "period_end": reporting_calendar.get(year),
            "scope": scope,
        }

    indicators = {}
    for metric in INDICATORS:
        unit = (
            "percent"
            if metric in {"reported_operating_profit_margin", "return_on_equity"}
            else "ratio"
            if metric == "ocf_to_net_income"
            else "currency_unit"
        )
        current = point(metric, latest, unit)
        if current["value"] is None:
            current["limitation"] = (
                "Net cash could not be calculated from verified cash and debt."
                if metric == "net_cash"
                else "This indicator could not be calculated from verified financial evidence."
            )
        preceding = next(
            (
                year
                for year in periods
                if latest and fiscal_year(year) == (fiscal_year(latest) or 0) - 1
            ),
            None,
        )
        candidate = point(metric, preceding, unit) if preceding else None
        previous = (
            candidate
            if candidate
            and candidate["value"] is not None
            and _compatible(
                candidate,
                current
                if current["value"] is not None
                else {
                    **candidate,
                    "period": latest,
                    "currency": revenue.get("currency"),
                },
                period_dates,
                consecutive=True,
            )
            else None
        )
        indicators[metric] = {
            "latest": current,
            "previous": previous,
            "year_over_year": _change(previous, current, period_dates),
            "comparison_availability": "comparable"
            if previous and current["value"] is not None
            else "unavailable",
        }
    adjusted = point("management_adjusted_operating_profit_margin", latest, "percent")
    if adjusted["value"] is not None:
        indicators["reported_operating_profit_margin"]["management_adjusted"] = adjusted

    grouped_ratios = {category: [] for category in _RATIO_CATEGORIES}
    for row in stored.get("ratio_catalog", []):
        year = row["reporting_period"]
        grouped_ratios[row["category"]].append({**row, **point(row["metric_id"], year)})
    cash_margin = health.get("components", {}).get("operating_cash_flow_margin")
    if cash_margin:
        margin_currencies = {
            item["currency"]
            for item in cash_margin.get("inputs", [])
            if item.get("currency")
        }
        grouped_ratios["cash_flow_quality"].append(
            {
                **cash_margin,
                "metric_id": "operating_cash_flow_margin",
                "name": "Operating Cash Flow Margin",
                "interpretation": INTERPRETATIONS["operating_cash_flow_margin"],
                "period": health.get("reporting_period"),
                "scope": scope,
                "currency": next(iter(margin_currencies))
                if len(margin_currencies) == 1
                else None,
                "reason_codes": [cash_margin["reason"]]
                if cash_margin.get("reason")
                else [],
                "origin": "derived" if cash_margin.get("value") is not None else None,
                "scoring_only": True,
            }
        )

    trends = {}
    for metric in TREND_METRICS:
        points = [point(metric, year) for year in chronological]
        series = []
        for item in points:
            previous = series[-1][-1] if series and series[-1] else None
            if (
                previous is None
                or item["value"] is None
                or previous["value"] is None
                or not _compatible(previous, item, period_dates, consecutive=True)
            ):
                series.append([])
            series[-1].append(item)
        trends[metric] = series
    version = health.get("methodology_version") or snapshot.get("profile")
    score_period = health.get("reporting_period") or latest
    trends["financial_health"] = (
        [
            {
                "methodology_version": version,
                "period": score_period,
                "period_end": reporting_calendar.get(score_period),
                "scope": scope,
                "currency": measurements.get(score_period, {})
                .get("revenue", {})
                .get("currency")
                or revenue.get("currency"),
                "value": health["overall_score"],
                "grade": health.get("grade"),
            }
        ]
        if health.get("overall_score") is not None
        and health.get("status") == "available"
        else []
    )

    limitations = list(snapshot.get("analysis_limitations", []))
    trend_limitations: list[str] = []
    if legacy:
        limitations.append(
            "This analysis predates the dashboard data contract. Some financial details are unavailable for this attempt."
        )
    if len(trends["financial_health"]) < 2:
        trend_message = (
            "This analysis attempt contains fewer than two comparable health scores. A score trend is unavailable."
        )
        trend_limitations.append(trend_message)
        limitations.append(trend_message)
    trends["limitations"] = trend_limitations
    reasons = health.get("reasons", [])
    health["methodology_version"] = version
    health["availability"] = (
        snapshot.get("health_score_availability")
        or health.get("availability")
        or {"available": "complete"}.get(health.get("status"), health.get("status"))
    )
    health["limitations"] = [
        message
        for message in limitations
        if "health score" in message and message not in trend_limitations
    ]
    if (
        not health["limitations"]
        and reasons
        and health["availability"] in {"unavailable", "provisional"}
    ):
        health["limitations"] = [
            "Some required financial evidence was unavailable for this health assessment."
        ]
    health["cap_explanations"] = []
    health.setdefault("overall_score", None)
    health.setdefault("grade", None)
    health.setdefault("provisional_bounds", None)
    health.setdefault("components", {})
    health.setdefault("risk_cap", None)
    health["categories"] = [
        {
            "category": category,
            "score": (health.get("category_scores") or {}).get(category),
            "weight": (health.get("original_weights") or {}).get(category),
            "component_ids": [
                key
                for key, metric in health["components"].items()
                if metric.get("category") == category
            ],
        }
        for category in _RATIO_CATEGORIES
        if category != "efficiency"
    ]
    if health.get("risk_cap"):
        cap_evidence = health.get("risk_evidence", {})
        for key in cap_evidence.get("stressed_domains", {}):
            health["cap_explanations"].append(
                f"The score is capped because the {key.replace('_', ' ')} assessment indicates financial stress."
            )
        explanations = {
            "verified_nonpositive_equity": "Verified equity is zero or negative.",
            "payment_default": "A payment default is documented in the financial disclosures.",
            "inability_to_meet_current_obligations": "The financial disclosures document an inability to meet current obligations.",
        }
        health["cap_explanations"].extend(
            explanations[key]
            for key in cap_evidence.get("severe_conditions", {})
            if key in explanations
        )
    diagnostics = {
        key: health.pop(key)
        for key in ("coverage_percent", "category_coverage")
        if key in health
    }
    severity = {}
    for item in assessment_rows:
        if item["state"] == "detected":
            level = item["severity"]
            severity[level] = severity.get(level, 0) + 1

    return {
        "version": VERSION,
        "report_id": str(report_id),
        "processing_attempt_id": str(attempt_id),
        "overview": {
            "company_name": overview.get("company_name"),
            "company_name_source": "user_provided",
            "verified_company_name": None,
            "industry": overview.get("industry"),
            "industry_source": "analysis_profile",
            "financial_year": latest,
            "declared_reporting_period": overview.get("reported_financial_year"),
            "verified_period_end": reporting_calendar.get(latest),
            "reporting_currency": revenue.get("currency"),
            "source_monetary_scale": evidence[0].get("original_unit")
            if evidence
            else None,
            "normalized_monetary_unit": "currency_unit",
            "scope": scope,
            "technical_status": technical_status,
            "report_status": report_status or technical_status,
            "attempt_status": "succeeded",
            "analysis_outcome": overview.get("analysis_outcome"),
        },
        "indicators": indicators,
        "health": health,
        "statements": {
            statement: [
                {
                    "period": year,
                    "period_end": reporting_calendar[year],
                    "scope": scope,
                    "values": [point(metric, year) for metric in fields],
                }
                for year in chronological
            ]
            for statement, fields in STATEMENTS.items()
        },
        "ratios": grouped_ratios,
        "trends": trends,
        "risks": {
            "availability": snapshot.get("risk_assessment_availability"),
            "counts": snapshot.get("risk_assessment_counts"),
            "detected_severity": severity if "risk_assessments" in snapshot else None,
            "assessments": assessment_rows,
        },
        "limitations": limitations,
        "diagnostics": {
            **diagnostics,
            "legacy_snapshot": legacy,
            "warning_codes": snapshot.get("warning_codes", []),
            "extraction_warnings": snapshot.get("extraction_warnings", []),
        },
    }


def load_dashboard_contract(
    session: Session, report_id: UUID, owner_id: UUID, *, attempt_id: UUID | None = None
) -> dict | None:
    """Use the verified owner ID and read only a successful attempt's frozen output."""
    query = (
        select(ProcessingJob.id, ProcessingJob.analysis_snapshot, Report.status)
        .join(Report, Report.id == ProcessingJob.report_id)
        .where(
            Report.id == report_id,
            Report.user_id == owner_id,
            Report.deleted_at.is_(None),
            ProcessingJob.status == ProcessingJobStatus.SUCCEEDED,
        )
    )
    if attempt_id is not None:
        query = query.where(ProcessingJob.id == attempt_id)
    row = session.execute(
        query.order_by(
            ProcessingJob.completed_at.desc().nulls_last(),
            ProcessingJob.created_at.desc(),
            ProcessingJob.id.desc(),
        ).limit(1)
    ).first()
    if row is None or not row.analysis_snapshot:
        return None
    return build_dashboard_contract(
        row.analysis_snapshot, report_id, row.id, report_status=row.status.value
    )


def load_recent_dashboard_contracts(
    session: Session, report_ids: list[UUID], owner_id: UUID
) -> dict[UUID, dict]:
    """Read only the latest successful frozen contract per owned, active report."""
    if not report_ids:
        return {}
    ranked = (
        select(
            ProcessingJob.report_id.label("report_id"),
            ProcessingJob.id.label("job_id"),
            ProcessingJob.analysis_snapshot.label("analysis_snapshot"),
            Report.status.label("report_status"),
            func.row_number()
            .over(
                partition_by=ProcessingJob.report_id,
                order_by=(
                    ProcessingJob.completed_at.desc().nulls_last(),
                    ProcessingJob.created_at.desc(),
                    ProcessingJob.id.desc(),
                ),
            )
            .label("rn"),
        )
        .join(Report, Report.id == ProcessingJob.report_id)
        .where(
            Report.id.in_(report_ids),
            Report.user_id == owner_id,
            Report.deleted_at.is_(None),
            ProcessingJob.status == ProcessingJobStatus.SUCCEEDED,
        )
        .subquery()
    )
    rows = session.execute(
        select(
            ranked.c.report_id,
            ranked.c.job_id,
            ranked.c.analysis_snapshot,
            ranked.c.report_status,
        ).where(ranked.c.rn == 1)
    ).all()
    result = {}
    for row in rows:
        if row.analysis_snapshot:
            result[row.report_id] = build_dashboard_contract(
                row.analysis_snapshot,
                row.report_id,
                row.job_id,
                report_status=row.report_status.value
                if hasattr(row.report_status, "value")
                else str(row.report_status),
            )
    return result
