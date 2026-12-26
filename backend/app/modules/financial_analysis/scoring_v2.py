"""Fixed-weight IT services screening based on verified annual financial facts."""

from decimal import Decimal, localcontext

from app.modules.financial_analysis.inputs import FinancialInputs
from app.modules.financial_analysis.scoring import _grade, _interpolate_score, _round

PROFILE_ID = "it_services_v2"

# Metric, category, weight (%), numerator, denominator, unit, ascending thresholds.
METRICS = (
    (
        "operating_profit_margin",
        "profitability",
        15,
        "reported_operating_income",
        "revenue",
        "percent",
        "0 6 12 18 24",
    ),
    (
        "net_profit_margin",
        "profitability",
        10,
        "net_income",
        "revenue",
        "percent",
        "0 4 8 12 18",
    ),
    (
        "current_ratio",
        "liquidity",
        20,
        "current_assets",
        "current_liabilities",
        "times",
        ".75 1 1.25 1.75 2.5",
    ),
    (
        "debt_to_equity",
        "leverage",
        25,
        "scoring_total_debt",
        "total_equity",
        "times",
        "0 .25 .5 1 2",
    ),
    (
        "operating_cash_flow_margin",
        "cash_flow_quality",
        25,
        "net_cash_from_operations",
        "revenue",
        "percent",
        "0 5 10 15 20",
    ),
    ("revenue_growth", "growth", 5, "revenue", "revenue", "percent", "-10 -3 0 5 10"),
)


def _number(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def compute_health_score_v2(
    data: FinancialInputs, period: str | None, prior: str | None
) -> dict:
    """Produce the JSON-ready, auditable assessment stored on the processing attempt."""
    components = {}
    category_weights = {}
    category_coverage = {}
    contributions = {}
    stress = {}
    severe = {}
    currencies = set()
    covered = 0
    with localcontext() as context:
        context.prec = 48
        for (
            metric,
            category,
            weight,
            numerator,
            denominator,
            unit,
            thresholds,
        ) in METRICS:
            growth = metric == "revenue_growth"
            baseline = prior if growth else period
            top = data.get(numerator, period) if period else None
            bottom = data.get(denominator, baseline) if baseline else None
            issues = {
                f"{key}:{year or 'unavailable'}": data.issues(key, year)
                if year
                else ["missing_reporting_period"]
                for key, year, fact in (
                    (numerator, period, top),
                    (denominator, baseline, bottom),
                )
                if fact is None
            }
            reason = None
            points = value = None
            evidence = [fact.evidence() for fact in (top, bottom) if fact is not None]
            if growth and not prior:
                reason = "missing_prior_period"
            elif top is None or bottom is None:
                reason = "unresolved_financial_inputs"
            elif not top.currency or top.currency != bottom.currency:
                reason = "incompatible_currencies"
            elif len({item["scope"] for item in evidence if item.get("scope")}) > 1:
                reason = "incompatible_statement_scope"
            elif (
                growth
                and not data.comparable(period, prior)
                or (
                    not growth
                    and top.end_date
                    and bottom.end_date
                    and top.end_date != bottom.end_date
                )
            ):
                reason = "incompatible_reporting_periods"
            elif category in {"liquidity", "leverage"} and top.value < 0:
                reason = "invalid_negative_balance"
            elif category == "leverage" and bottom.value <= 0:
                reason = "verified_nonpositive_equity"
                points = Decimal(0)
            elif bottom.value <= 0 or (growth and top.value < 0):
                reason = (
                    "financially_inapplicable_denominator"
                    if bottom.value <= 0
                    else "invalid_negative_revenue"
                )
            else:
                value = (
                    (top.value - bottom.value) / bottom.value
                    if growth
                    else top.value / bottom.value
                )
                if unit == "percent":
                    value *= 100
                y = (
                    (100, 80, 60, 40, 0)
                    if category == "leverage"
                    else (0, 40, 60, 80, 100)
                )
                points = _interpolate_score(
                    value,
                    list(
                        zip(
                            map(Decimal, thresholds.split()),
                            map(Decimal, y),
                            strict=True,
                        )
                    ),
                )

            formula = (
                f"({numerator}_current - {denominator}_prior) / {denominator}_prior"
                if growth
                else f"{numerator} / {denominator}"
            )
            contribution = points * weight / 100 if points is not None else None
            components[metric] = {
                "category": category,
                "weight_percent": weight,
                "unit": unit,
                "formula": formula + (" * 100" if unit == "percent" else ""),
                "value": _number(value),
                "component_score": _number(points),
                "weighted_contribution": _number(contribution),
                "reason": reason,
                "input_issues": issues,
                "inputs": evidence,
                "verified_zero_inputs": [
                    f"{key}:{year}"
                    for key, year, fact in (
                        (numerator, period, top),
                        (denominator, baseline, bottom),
                    )
                    if fact is not None and fact.value == 0
                ],
            }
            category_weights[category] = category_weights.get(category, 0) + weight
            counts = category_coverage.setdefault(
                category, {"valid": 0, "configured": 0}
            )
            counts["configured"] += 1
            if points is not None:
                counts["valid"] += 1
                covered += weight
                currencies.add(top.currency)
                contributions[category] = (
                    contributions.get(category, Decimal(0)) + contribution
                )
            if category == "leverage" and bottom is not None and bottom.value <= 0:
                severe["verified_nonpositive_equity"] = [bottom.evidence()]
            if value is not None and (
                (category in {"profitability", "cash_flow_quality"} and value < 0)
                or (category == "liquidity" and value < 1)
                or (category == "leverage" and value >= 2)
            ):
                stress.setdefault(category, {})[metric] = components[metric]

        for key in ("payment_default", "inability_to_meet_current_obligations"):
            fact = data.get(key, period) if period else None
            if (
                fact
                and fact.value == 1
                and fact.source
                and (fact.source.resolution or {}).get("disclosure_type")
                == "verified_financial_distress"
            ):
                severe[key] = [fact.evidence()]

        reasons = [
            metric + ":" + details["reason"]
            for metric, details in components.items()
            if details["component_score"] is None
        ]
        incompatible = len(currencies) > 1
        if incompatible:
            reasons.append("incompatible_scoring_currencies")
        mandatory_missing = any(
            metric != "revenue_growth" and item["component_score"] is None
            for metric, item in components.items()
        )
        status = (
            "unavailable"
            if mandatory_missing or incompatible
            else "available"
            if covered == 100
            else "provisional"
        )
        cap = None
        raw = score = grade = bounds = raw_bounds = None
        if status != "unavailable":
            if severe or len(stress) >= 2:
                cap = Decimal("39.99")
            elif stress:
                cap = Decimal("59.99")
            total = sum(contributions.values(), Decimal(0))
            if status == "available":
                raw = total
                score = _round(min(total, cap) if cap is not None else total)
                grade = _grade(score)
            else:
                raw_bounds = {"lower": _number(total), "upper": _number(total + 5)}
                lower, upper = (
                    _round(min(x, cap) if cap is not None else x)
                    for x in (total, total + 5)
                )
                bounds = {
                    "lower": _number(lower),
                    "upper": _number(upper),
                    "lower_grade": _grade(lower),
                    "upper_grade": _grade(upper),
                }

        return {
            "methodology_version": PROFILE_ID,
            "overall_score": _number(score),
            "raw_score": _number(raw),
            "grade": grade,
            "status": status,
            "availability": "complete" if status == "available" else status,
            "coverage_percent": str(covered),
            "reasons": reasons,
            "components": components,
            "category_coverage": category_coverage,
            "category_scores": {
                key: _number(_round(contributions[key] * 100 / weight))
                if key in contributions
                and category_coverage[key]["valid"]
                == category_coverage[key]["configured"]
                else None
                for key, weight in category_weights.items()
            },
            "original_weights": {
                key: _number(Decimal(weight) / 100)
                for key, weight in category_weights.items()
            },
            "applied_weights": {
                key: _number(Decimal(weight) / 100)
                for key, weight in category_weights.items()
            },
            "component_scores": {
                key: item["component_score"]
                for key, item in components.items()
                if item["component_score"] is not None
            },
            "excluded_metrics": {
                key: item["reason"]
                for key, item in components.items()
                if item["component_score"] is None
            },
            "provisional_bounds": bounds,
            "raw_provisional_bounds": raw_bounds,
            "risk_cap": _number(cap),
            "risk_evidence": {"stressed_domains": stress, "severe_conditions": severe},
        }
