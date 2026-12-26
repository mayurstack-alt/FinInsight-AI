"""Deterministic scoring and availability for the IT services MVP."""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from itertools import pairwise

from app.modules.financial_analysis.it_services import (
    CATEGORY_WEIGHTS,
    ESSENTIAL_MINIMUM,
    FULL_COVERAGE,
    MINIMUM_COVERAGE,
    SCORING_BENCHMARKS,
    SCORING_METRICS,
)
from app.modules.financial_analysis.ratios import RatioResult


class ScoringError(Exception):
    """Invalid scoring configuration."""


@dataclass
class HealthScoreResult:
    overall_score: Decimal | None
    grade: str | None
    category_scores: dict[str, Decimal | None]
    score_inputs: dict[str, Decimal]
    weights_used: dict[str, Decimal]
    original_weights: dict[str, Decimal]
    coverage: Decimal
    status: str
    reasons: list[str]
    excluded_metrics: dict[str, str]
    category_coverage: dict[str, dict[str, int]]


DEFAULT_WEIGHTS = CATEGORY_WEIGHTS


def _interpolate_score(
    value: Decimal, breakpoints: list[tuple[Decimal, Decimal]], inverted: bool = False
) -> Decimal:
    """Interpolate between authored breakpoints, including descending scores."""
    if not breakpoints:
        return Decimal(0)
    if value <= breakpoints[0][0]:
        return breakpoints[0][1]
    for (x0, y0), (x1, y1) in pairwise(breakpoints):
        if value <= x1:
            return y0 + (value - x0) / (x1 - x0) * (y1 - y0)
    return breakpoints[-1][1]


def _round(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _grade(score: Decimal) -> str:
    if score >= 80:
        return "Strong"
    if score >= 60:
        return "Stable"
    return "Watch" if score >= 40 else "High Risk"


def compute_health_score(
    ratios: list[RatioResult],
    period: str | None,
    weights: dict[str, Decimal] = DEFAULT_WEIGHTS,
) -> HealthScoreResult:
    if weights.keys() != SCORING_METRICS.keys() or any(
        weight <= 0 for weight in weights.values()
    ):
        raise ScoringError("Every configured category requires a positive weight.")
    by_id = {r.ratio_id: r for r in ratios if r.reporting_period == period}
    scores: dict[str, Decimal] = {}
    excluded: dict[str, str] = {}
    categories: dict[str, Decimal | None] = {}
    category_coverage: dict[str, dict[str, int]] = {}
    reasons: list[str] = []
    for category, metrics in SCORING_METRICS.items():
        valid = []
        applicable = 0
        for metric in metrics:
            ratio = by_id.get(metric)
            reason = ratio.reason if ratio else None
            if reason == "not_applicable_no_debt_or_interest":
                excluded[metric] = reason
                continue
            applicable += 1
            if ratio is None or not ratio.is_meaningful or ratio.value is None:
                excluded[metric] = reason or "missing_input"
                continue
            if "closing_balance_approximation" in ratio.assumptions:
                excluded[metric] = "closing_balance_approximation"
                continue
            scores[metric] = _interpolate_score(
                ratio.value, *SCORING_BENCHMARKS[metric]
            )
            valid.append(scores[metric])
        categories[category] = sum(valid) / len(valid) if valid else None
        category_coverage[category] = {
            "valid": len(valid),
            "applicable": applicable,
            "configured": len(metrics),
        }
        if len(valid) < ESSENTIAL_MINIMUM.get(category, 0):
            reasons.append(f"insufficient_{category}_metrics")
    if "ocf_to_net_income" not in scores:
        reasons.append("cash_conversion_unavailable")
    if "current_ratio" not in scores:
        reasons.append("current_ratio_unavailable")
    if not {"net_profit_margin", "operating_profit_margin"}.intersection(scores):
        reasons.append("margin_unavailable")
    if len({by_id[metric].currency for metric in scores if by_id[metric].currency}) > 1:
        reasons.append("incompatible_scoring_currencies")

    coverage = (
        Decimal(100)
        * sum(
            weight * counts["valid"] / counts["applicable"]
            for category, weight in weights.items()
            if (counts := category_coverage[category])["applicable"]
        )
        / sum(weights.values())
    )
    if coverage < MINIMUM_COVERAGE:
        reasons.append("coverage_below_60_percent")
    available = {
        category: weights[category]
        for category, score in categories.items()
        if score is not None
    }
    applied = dict.fromkeys(weights, Decimal(0))
    overall = None
    grade = None
    if reasons:
        status = "unavailable"
    else:
        status = "provisional" if coverage < FULL_COVERAGE else "available"
        if status == "provisional":
            reasons.append("limited_data_coverage")
        total = sum(available.values())
        applied.update(
            {category: weight / total for category, weight in available.items()}
        )
        overall = _round(
            sum(categories[category] * applied[category] for category in available)
        )
        grade = _grade(overall)
    return HealthScoreResult(
        overall,
        grade,
        {k: _round(v) if v is not None else None for k, v in categories.items()},
        scores,
        applied,
        dict(weights),
        _round(coverage),
        status,
        reasons,
        excluded,
        category_coverage,
    )
