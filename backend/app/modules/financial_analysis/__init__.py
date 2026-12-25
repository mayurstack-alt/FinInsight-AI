"""Financial analysis module for FinInsight-AI (Phase 7)."""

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
from app.modules.financial_analysis.service import (
    FinancialAnalysisError,
    run_financial_analysis,
)

__all__ = [
    "ExtractedFinancial",
    "FinancialHealthScore",
    "FinancialRatio",
    "RiskFlag",
    "RatioResult",
    "compute_all_ratios",
    "RiskFlagResult",
    "detect_risks",
    "HealthScoreResult",
    "ScoringError",
    "compute_health_score",
    "FinancialAnalysisError",
    "run_financial_analysis",
]
