"""Financial Health Scoring Engine for Phase 7.

Computes a deterministic 0-100 composite health score and grade:
- Strong (80-100)
- Stable (60-79)
- Watch (40-59)
- High Risk (< 40)

Uses linear interpolation across sector-benchmarked breakpoints,
unweighted average within categories, and weighted aggregation with
proportional redistribution when categories lack computable inputs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP

from app.modules.financial_analysis.ratios import RatioResult


class ScoringError(Exception):
    """Raised when health scoring cannot be performed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class HealthScoreResult:
    overall_score: Decimal
    grade: str
    category_scores: dict[str, Decimal | None]  # category -> score
    score_inputs: dict[str, Decimal]  # ratio_id -> component score
    weights_used: dict[str, Decimal]  # actual weights used


DEFAULT_WEIGHTS: dict[str, Decimal] = {
    "profitability": Decimal("0.30"),
    "liquidity": Decimal("0.20"),
    "leverage": Decimal("0.25"),
    "cash_flow_quality": Decimal("0.15"),
    "growth": Decimal("0.10"),
}

# ---------------------------------------------------------------------------
# Breakpoint Definitions: (metric_value, score)
# Ordered by metric_value ascending
# ---------------------------------------------------------------------------

SCORING_BENCHMARKS: dict[str, tuple[list[tuple[Decimal, Decimal]], bool]] = {
    # Profitability (higher is better)
    "net_profit_margin": (
        [
            (Decimal("0"), Decimal("0")),
            (Decimal("5"), Decimal("40")),
            (Decimal("10"), Decimal("60")),
            (Decimal("15"), Decimal("80")),
            (Decimal("20"), Decimal("100")),
        ],
        False,
    ),
    "return_on_equity": (
        [
            (Decimal("0"), Decimal("0")),
            (Decimal("6"), Decimal("40")),
            (Decimal("12"), Decimal("60")),
            (Decimal("18"), Decimal("80")),
            (Decimal("25"), Decimal("100")),
        ],
        False,
    ),
    "operating_profit_margin": (
        [
            (Decimal("0"), Decimal("0")),
            (Decimal("6"), Decimal("40")),
            (Decimal("12"), Decimal("60")),
            (Decimal("18"), Decimal("80")),
            (Decimal("25"), Decimal("100")),
        ],
        False,
    ),
    "ebitda_margin": (
        [
            (Decimal("0"), Decimal("0")),
            (Decimal("8"), Decimal("40")),
            (Decimal("15"), Decimal("60")),
            (Decimal("22"), Decimal("80")),
            (Decimal("30"), Decimal("100")),
        ],
        False,
    ),
    "return_on_assets": (
        [
            (Decimal("0"), Decimal("0")),
            (Decimal("3"), Decimal("40")),
            (Decimal("6"), Decimal("60")),
            (Decimal("10"), Decimal("80")),
            (Decimal("15"), Decimal("100")),
        ],
        False,
    ),
    "gross_profit_margin": (
        [
            (Decimal("0"), Decimal("0")),
            (Decimal("10"), Decimal("40")),
            (Decimal("20"), Decimal("60")),
            (Decimal("28"), Decimal("80")),
            (Decimal("35"), Decimal("100")),
        ],
        False,
    ),
    # Liquidity (higher is better)
    "current_ratio": (
        [
            (Decimal("0.5"), Decimal("0")),
            (Decimal("1.0"), Decimal("40")),
            (Decimal("1.5"), Decimal("60")),
            (Decimal("2.0"), Decimal("80")),
            (Decimal("2.5"), Decimal("100")),
        ],
        False,
    ),
    "cash_ratio": (
        [
            (Decimal("0.1"), Decimal("0")),
            (Decimal("0.3"), Decimal("40")),
            (Decimal("0.5"), Decimal("60")),
            (Decimal("0.7"), Decimal("80")),
            (Decimal("1.0"), Decimal("100")),
        ],
        False,
    ),
    # Leverage (lower is better, inverted)
    "debt_to_equity": (
        [
            (Decimal("0.1"), Decimal("100")),
            (Decimal("0.3"), Decimal("80")),
            (Decimal("0.6"), Decimal("60")),
            (Decimal("1.5"), Decimal("40")),
            (Decimal("3.0"), Decimal("0")),
        ],
        True,
    ),
    "interest_coverage": (
        [
            (Decimal("1.0"), Decimal("0")),
            (Decimal("3.0"), Decimal("40")),
            (Decimal("5.0"), Decimal("60")),
            (Decimal("7.0"), Decimal("80")),
            (Decimal("10.0"), Decimal("100")),
        ],
        False,
    ),
    "debt_to_assets": (
        [
            (Decimal("0.10"), Decimal("100")),
            (Decimal("0.20"), Decimal("80")),
            (Decimal("0.35"), Decimal("60")),
            (Decimal("0.50"), Decimal("40")),
            (Decimal("0.70"), Decimal("0")),
        ],
        True,
    ),
    # Cash Flow Quality
    "ocf_to_net_income": (
        [
            (Decimal("0"), Decimal("0")),
            (Decimal("0.5"), Decimal("40")),
            (Decimal("0.8"), Decimal("60")),
            (Decimal("1.0"), Decimal("80")),
            (Decimal("1.2"), Decimal("100")),
        ],
        False,
    ),
    "capex_intensity": (
        [
            (Decimal("2.0"), Decimal("100")),
            (Decimal("4.0"), Decimal("80")),
            (Decimal("6.0"), Decimal("60")),
            (Decimal("10.0"), Decimal("40")),
            (Decimal("15.0"), Decimal("0")),
        ],
        True,
    ),
    # Growth (higher is better)
    "revenue_growth": (
        [
            (Decimal("-5.0"), Decimal("0")),
            (Decimal("2.0"), Decimal("40")),
            (Decimal("7.0"), Decimal("60")),
            (Decimal("12.0"), Decimal("80")),
            (Decimal("20.0"), Decimal("100")),
        ],
        False,
    ),
    "net_income_growth": (
        [
            (Decimal("-10.0"), Decimal("0")),
            (Decimal("2.0"), Decimal("40")),
            (Decimal("8.0"), Decimal("60")),
            (Decimal("15.0"), Decimal("80")),
            (Decimal("25.0"), Decimal("100")),
        ],
        False,
    ),
}


# ---------------------------------------------------------------------------
# Scoring Algorithms
# ---------------------------------------------------------------------------


def _interpolate_score(
    value: Decimal,
    breakpoints: list[tuple[Decimal, Decimal]],
    inverted: bool = False,
) -> Decimal:
    """
    Linear interpolation between (metric_value, component_score) breakpoints.
    Handles standard (higher is better) and inverted (lower is better) scales.
    Returns 0-100 clamped.
    """
    if not breakpoints:
        return Decimal("0")

    min_x, min_y = breakpoints[0]
    max_x, max_y = breakpoints[-1]

    if not inverted:
        # Standard: lower x has lower score
        if value <= min_x:
            return Decimal("0")
        if value >= max_x:
            return Decimal("100")

        for i in range(len(breakpoints) - 1):
            x0, y0 = breakpoints[i]
            x1, y1 = breakpoints[i + 1]
            if x0 <= value <= x1:
                fraction = (value - x0) / (x1 - x0)
                score = y0 + fraction * (y1 - y0)
                return max(Decimal("0"), min(Decimal("100"), score))
    else:
        # Inverted: lower x has higher score
        if value <= min_x:
            return Decimal("100")
        if value >= max_x:
            return Decimal("0")

        for i in range(len(breakpoints) - 1):
            x0, y0 = breakpoints[i]
            x1, y1 = breakpoints[i + 1]
            if x0 <= value <= x1:
                fraction = (value - x0) / (x1 - x0)
                score = y0 + fraction * (y1 - y0)
                return max(Decimal("0"), min(Decimal("100"), score))

    return Decimal("0")


def _grade(score: Decimal) -> str:
    """Map 0-100 score to health grade string."""
    if score >= Decimal("80"):
        return "Strong"
    if score >= Decimal("60"):
        return "Stable"
    if score >= Decimal("40"):
        return "Watch"
    return "High Risk"


def compute_health_score(
    ratios: list[RatioResult],
    period: str,
    weights: dict[str, Decimal] = DEFAULT_WEIGHTS,
) -> HealthScoreResult:
    """
    Compute overall composite health score, grade, and category breakdown.

    If certain categories have no valid ratio inputs, their weight is
    redistributed proportionally to the categories that have valid inputs.
    """
    period_ratios = [r for r in ratios if r.reporting_period == period and r.is_meaningful]

    ratio_lookup: dict[str, Decimal] = {}
    for r in period_ratios:
        if r.value is not None:
            ratio_lookup[r.ratio_id] = r.value

    # Compute component scores for all known ratios
    score_inputs: dict[str, Decimal] = {}
    for ratio_id, (breakpoints, inverted) in SCORING_BENCHMARKS.items():
        if ratio_id in ratio_lookup:
            val = ratio_lookup[ratio_id]
            score_inputs[ratio_id] = _interpolate_score(val, breakpoints, inverted)

    # Calculate category scores (unweighted average of component scores in each category)
    category_to_ratios: dict[str, list[str]] = {
        "profitability": [
            "net_profit_margin",
            "return_on_equity",
            "operating_profit_margin",
            "ebitda_margin",
            "return_on_assets",
            "gross_profit_margin",
        ],
        "liquidity": ["current_ratio", "cash_ratio"],
        "leverage": ["debt_to_equity", "interest_coverage", "debt_to_assets"],
        "cash_flow_quality": ["ocf_to_net_income", "capex_intensity"],
        "growth": ["revenue_growth", "net_income_growth"],
    }

    category_scores: dict[str, Decimal | None] = {}
    for category, ratio_ids in category_to_ratios.items():
        comp_scores = [score_inputs[rid] for rid in ratio_ids if rid in score_inputs]
        if comp_scores:
            category_scores[category] = sum(comp_scores) / Decimal(str(len(comp_scores)))
        else:
            category_scores[category] = None

    # Available categories with valid scores
    available_cats = {
        cat: wt for cat, wt in weights.items() if category_scores.get(cat) is not None
    }

    if not available_cats:
        raise ScoringError(
            code="no_computable_categories",
            message="Cannot compute financial health score: no category has valid ratio inputs.",
        )

    # Proportional weight redistribution
    total_avail_weight = sum(available_cats.values())
    adjusted_weights: dict[str, Decimal] = {}
    for cat in weights:
        if cat in available_cats:
            adjusted_weights[cat] = available_cats[cat] / total_avail_weight
        else:
            adjusted_weights[cat] = Decimal("0")

    # Composite overall score
    overall = sum(
        category_scores[cat] * adjusted_weights[cat]  # type: ignore[operator]
        for cat in available_cats
    )
    overall_rounded = overall.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    # Clamp to [0, 100]
    overall_clamped = max(Decimal("0.00"), min(Decimal("100.00"), overall_rounded))

    grade = _grade(overall_clamped)

    # Round category scores for presentation
    rounded_category_scores: dict[str, Decimal | None] = {}
    for cat, score in category_scores.items():
        if score is not None:
            rounded_category_scores[cat] = score.quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        else:
            rounded_category_scores[cat] = None

    return HealthScoreResult(
        overall_score=overall_clamped,
        grade=grade,
        category_scores=rounded_category_scores,
        score_inputs=score_inputs,
        weights_used=adjusted_weights,
    )

