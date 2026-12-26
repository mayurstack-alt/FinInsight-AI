"""Versioned IT services policy for deterministic financial analysis."""

import re
from decimal import Decimal

PROFILE_ID = "it_services_v1"
INDUSTRY = "IT Services"

SUPPORTED_ISSUERS = frozenset(
    {
        "tcs",
        "tata consultancy services",
        "infosys",
        "infy",
        "wipro",
        "hcltech",
        "hcl technologies",
        "hcl tech",
        "tech mahindra",
        "techm",
    }
)
SUPPORTED_ISSUER_LABELS = (
    "TCS (Tata Consultancy Services)",
    "Infosys",
    "Wipro",
    "HCLTech (HCL Technologies)",
    "Tech Mahindra",
)


def supported_issuer(name: str) -> bool:
    if not name or not name.strip():
        return False
    canonical = re.sub(r"[^a-z0-9]+", " ", name.casefold()).strip()
    canonical = re.sub(
        r"\s+(?:private limited|pvt ltd|limited|ltd|incorporated|inc|plc|corp|corporation)$",
        "",
        canonical,
    )
    return canonical in SUPPORTED_ISSUERS


# Documented heuristic breakpoints from weak to strong, or strong to weak for
# capital intensity and debt. These are application settings, not market standards.
# Each entry uses the same five component scores.
CATEGORY_WEIGHTS = {
    "profitability": Decimal("0.30"),
    "liquidity": Decimal("0.20"),
    "leverage": Decimal("0.25"),
    "cash_flow_quality": Decimal("0.15"),
    "growth": Decimal("0.10"),
}
SCORING_METRICS = {
    "profitability": (
        "net_profit_margin",
        "return_on_equity",
        "operating_profit_margin",
        "ebitda_margin",
        "return_on_assets",
        "gross_profit_margin",
    ),
    "liquidity": ("current_ratio", "cash_ratio"),
    "leverage": ("debt_to_equity", "interest_coverage", "debt_to_assets"),
    "cash_flow_quality": ("ocf_to_net_income", "capex_intensity"),
    "growth": ("revenue_growth", "net_income_growth"),
}
# Metric-specific rationale is recorded in AGENT_CONTEXT.md.
_BREAKPOINTS = {
    "net_profit_margin": ("0", "5", "10", "15", "20"),
    "return_on_equity": ("0", "6", "12", "18", "25"),
    "operating_profit_margin": ("0", "6", "12", "18", "25"),
    "ebitda_margin": ("0", "8", "15", "22", "30"),
    "return_on_assets": ("0", "3", "6", "10", "15"),
    "gross_profit_margin": ("0", "10", "20", "28", "35"),
    "current_ratio": ("0.5", "1", "1.5", "2", "2.5"),
    "cash_ratio": ("0.1", "0.3", "0.5", "0.7", "1"),
    "debt_to_equity": ("0.1", "0.3", "0.6", "1.5", "3"),
    "interest_coverage": ("1", "3", "5", "7", "10"),
    "debt_to_assets": ("0.1", "0.2", "0.35", "0.5", "0.7"),
    "ocf_to_net_income": ("0", "0.5", "0.8", "1", "1.2"),
    "capex_intensity": ("2", "4", "6", "10", "15"),
    "revenue_growth": ("-5", "2", "7", "12", "20"),
    "net_income_growth": ("-10", "2", "8", "15", "25"),
}
_INVERTED = {"debt_to_equity", "debt_to_assets", "capex_intensity"}
SCORING_BENCHMARKS = {
    metric: (
        list(
            zip(
                map(Decimal, bounds),
                map(
                    Decimal,
                    (100, 80, 60, 40, 0)
                    if metric in _INVERTED
                    else (0, 40, 60, 80, 100),
                ),
                strict=True,
            )
        ),
        metric in _INVERTED,
    )
    for metric, bounds in _BREAKPOINTS.items()
}
ESSENTIAL_MINIMUM = {
    "profitability": 2,
    "liquidity": 1,
    "leverage": 2,
    "cash_flow_quality": 1,
}
MINIMUM_COVERAGE = Decimal(60)
FULL_COVERAGE = Decimal(80)

RISK_THRESHOLDS = {
    "negative_net_profit": {"net_income_below": Decimal(0)},
    "declining_operating_margin": {"decline_pp_above": Decimal(2)},
    "current_ratio_below_1": {"current_ratio_below": Decimal(1)},
    "debt_stress": {
        "debt_to_equity_above": Decimal(2),
        "interest_coverage_below": Decimal(2),
    },
    "earnings_quality_concern": {
        "net_income_above": Decimal(0),
        "operating_cash_flow_below": Decimal(0),
    },
    "collection_risk": {"minimum_consecutive_periods": 3},
    "revenue_decline": {"revenue_growth_below": Decimal(0)},
}
