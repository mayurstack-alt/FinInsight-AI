from datetime import date
from decimal import Decimal as D
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.database import supabase_auth_users
from app.modules.auth.models import Profile
from app.modules.financial_analysis.inputs import (
    Amount,
    FinancialInputs,
    normalized_amount,
)
from app.modules.financial_analysis.it_services import SCORING_BENCHMARKS
from app.modules.financial_analysis.models import FinancialRatio, RiskFlag
from app.modules.financial_analysis.periods import ordered_years
from app.modules.financial_analysis.ratios import RatioResult, compute_all_ratios
from app.modules.financial_analysis.risk import detect_risks
from app.modules.financial_analysis.scoring import (
    _grade,
    _interpolate_score,
    compute_health_score,
)
from app.modules.financial_analysis.service import run_financial_analysis
from app.modules.pdf_processing.models import (
    ExtractionMethod,
    FinancialValue,
    PDFProcessingResult,
    StatementScope,
    StatementType,
)
from app.modules.pdf_processing.normalization import normalize_metric_label
from app.modules.reports.models import Report


def test_all_twenty_with_independent_expected_values():
    values = {
        "revenue": (1000, 800),
        "gross_profit": (400, 320),
        "net_income": (150, 120),
        "operating_income": (200, 160),
        "ebit": (180, 160),
        "ebitda": (250, 210),
        "total_equity": (650, 550),
        "total_assets": (1200, 800),
        "current_assets": (500, 450),
        "current_liabilities": (250, 200),
        "inventory": (0, 0),
        "cash_and_cash_equivalents": (130, 100),
        "eligible_liquid_investments": (20, 10),
        "total_debt": (120, 100),
        "interest_expense": (30, 20),
        "trade_receivables": (120, 80),
        "net_cash_from_operations": (180, 120),
        "capital_expenditure": (-50, 40),
    }
    data = FinancialInputs(
        {
            (metric, year): Amount(D(value), "INR")
            for metric, pair in values.items()
            for year, value in zip(("2024", "2023"), pair, strict=True)
        },
        dated_periods={"2024": date(2024, 3, 31), "2023": date(2023, 3, 31)},
    )
    actual = {
        r.ratio_id: r
        for r in compute_all_ratios(data, "consolidated", ["2023", "FY2024"])
        if r.reporting_period == "FY2024"
    }
    expected = {
        "gross_profit_margin": "40",
        "net_profit_margin": "15",
        "operating_profit_margin": "20",
        "return_on_equity": "25",
        "return_on_assets": "15",
        "ebitda_margin": "25",
        "current_ratio": "2",
        "quick_ratio": "2",
        "cash_ratio": "0.6",
        "debt_to_equity": "0.184615",
        "interest_coverage": "6",
        "debt_to_assets": "0.1",
        "asset_turnover": "1",
        "receivable_days": "36.6",
        "ocf_to_net_income": "1.2",
        "free_cash_flow": "130",
        "capex_intensity": "5",
        "revenue_growth": "25",
        "net_income_growth": "25",
        "ocf_growth": "50",
    }
    assert {k: round(v.value, 6) for k, v in actual.items()} == {
        k: D(v) for k, v in expected.items()
    }
    assert actual["free_cash_flow"].currency == "INR"
    assert {
        actual[k].unit
        for k in (
            "free_cash_flow",
            "interest_coverage",
            "receivable_days",
            "quick_ratio",
            "revenue_growth",
        )
    } == {
        "currency",
        "times",
        "days",
        "ratio",
        "percent",
    }


@pytest.mark.parametrize(
    ("scale", "expected"),
    [
        ("rupees", 1),
        ("thousands", 1000),
        ("lakhs", 100000),
        ("lacs", 100000),
        ("crores", 10000000),
        ("millions", 1000000),
        ("billions", 1000000000),
        (None, None),
        ("unidentified", None),
    ],
)
def test_decimal_unit_conversion(scale, expected):
    assert normalized_amount(D(1), "INR", scale) == expected
    assert normalized_amount(D(1), None, scale) is None


def test_mixed_scale_works_and_other_currency_is_isolated():
    data = FinancialInputs(
        {
            ("revenue", "2025"): Amount(normalized_amount(D(2), "INR", "crore"), "INR"),
            ("net_income", "2025"): Amount(
                normalized_amount(D(500), "INR", "thousand"), "INR"
            ),
            ("gross_profit", "2025"): Amount(D(100000), "USD"),
            ("revenue", "2024"): Amount(D(10000000), "USD"),
        }
    )
    calculated = {
        r.ratio_id: r
        for r in compute_all_ratios(data, "consolidated", ["2024", "2025"])
        if r.reporting_period == "2025"
    }
    assert calculated["net_profit_margin"].value == D("2.5")
    assert calculated["gross_profit_margin"].reason == "incompatible_currencies"
    assert calculated["revenue_growth"].reason == "incompatible_currencies"


@pytest.mark.parametrize(
    ("metric", "prior", "current", "ratio", "reason"),
    [
        ("net_income", "-10", "5", "net_income_growth", "loss_to_profit"),
        ("net_income", "10", "-5", "net_income_growth", "profit_to_loss"),
        (
            "net_cash_from_operations",
            "-10",
            "5",
            "ocf_growth",
            "negative_to_positive_cash_flow",
        ),
        (
            "net_cash_from_operations",
            "10",
            "-5",
            "ocf_growth",
            "positive_to_negative_cash_flow",
        ),
        ("net_income", "-10", "-5", "net_income_growth", "negative_baseline"),
        ("net_income", "0", "5", "net_income_growth", "zero_baseline"),
    ],
)
def test_growth_regimes(metric, prior, current, ratio, reason):
    values = {metric: {"2025": D(current), "2024": D(prior)}}
    result = next(
        r
        for r in compute_all_ratios(values, "standalone", ["2024", "2025"])
        if r.ratio_id == ratio
    )
    assert result.reason == reason and result.value is None


def test_missing_invalid_and_non_applicable_are_distinct():
    values = {
        metric: {"2025": D(x)}
        for metric, x in {
            "current_assets": "10",
            "current_liabilities": "4",
            "inventory": "-1",
            "total_equity": "-10",
            "total_debt": "0",
            "interest_expense": "0",
            "net_income": "-1",
            "net_cash_from_operations": "-2",
            "capital_expenditure": "-3",
        }.items()
    }
    ratios = {
        r.ratio_id: r for r in compute_all_ratios(values, "consolidated", ["2025"])
    }
    assert ratios["quick_ratio"].input_issues == {"inventory:2025": ["negative_input"]}
    assert ratios["debt_to_equity"].reason == "nonpositive_equity"
    assert ratios["interest_coverage"].reason == "not_applicable_no_debt_or_interest"
    assert ratios["ocf_to_net_income"].reason == "nonpositive_net_profit"
    assert ratios["free_cash_flow"].value == -5
    assert ratios["cash_ratio"].reason == "missing_input"
    values["total_debt"]["2025"] = D(2)
    values["ebit"] = {"2025": D(5)}
    interest = next(
        r
        for r in compute_all_ratios(values, "consolidated", ["2025"])
        if r.ratio_id == "interest_coverage"
    )
    assert interest.reason == "zero_interest_expense"


def test_capex_total_requires_both_components_when_issuer_splits_them():
    values = {
        metric: {"2026": D(amount)}
        for metric, amount in {
            "revenue": 267021,
            "net_cash_from_operations": 52094,
            "ppe_cash_expenditure": -3670,
            "intangible_cash_expenditure": -367,
        }.items()
    }
    ratios = {
        r.ratio_id: r for r in compute_all_ratios(values, "consolidated", ["2026"])
    }
    assert ratios["free_cash_flow"].value == 48057
    assert ratios["free_cash_flow"].numerator_ids == [
        "net_cash_from_operations",
        "ppe_cash_expenditure",
        "intangible_cash_expenditure",
    ]
    assert round(ratios["capex_intensity"].value, 6) == D("1.511866")
    del values["intangible_cash_expenditure"]
    ratios = {
        r.ratio_id: r for r in compute_all_ratios(values, "consolidated", ["2026"])
    }
    assert ratios["free_cash_flow"].value is None
    assert ratios["free_cash_flow"].missing_inputs == ["intangible_cash_expenditure"]


def test_period_order_aliases_and_incompatible_dates_are_checked():
    assert ordered_years(
        ["FY2022", "FY2024-25", "2024", "Q4-2026", "FY2025", "FY2021/25"]
    ) == [
        "FY2024-25",
        "2024",
        "FY2022",
    ]
    data = FinancialInputs(
        {
            ("revenue", "2025"): Amount(D(10), "INR"),
            ("revenue", "2024"): Amount(D(5), "INR"),
        },
        dated_periods={"2025": date(2025, 3, 31), "2024": date(2024, 12, 31)},
    )
    growth = next(
        r
        for r in compute_all_ratios(data, "consolidated", ["2025", "2024"])
        if r.ratio_id == "revenue_growth"
    )
    assert growth.reason == "non_comparable_period"


def test_partial_history_does_not_create_false_risk():
    ratios = [
        RatioResult(
            "receivable_days", "efficiency", "DSO", D(value), "days", year, "standalone"
        )
        for year, value in (("2026", 80), ("2024", 70), ("2023", 60))
    ]
    assert detect_risks({}, ratios, "2026", "2024", ["2023", "2026", "2024"]) == []


def score_rows(metrics):
    return [
        RatioResult(
            key,
            "",
            "",
            SCORING_BENCHMARKS[key][0][2][0],
            "ratio",
            "2025",
            "consolidated",
        )
        for key in metrics
    ]


def test_coverage_thresholds_and_redistribution():
    metrics = set(SCORING_BENCHMARKS)
    # 20 points from profitability, 10 from liquidity, 25 leverage, 15 cash, 10 growth.
    at_80 = metrics - {"gross_profit_margin", "ebitda_margin", "cash_ratio"}
    available = compute_health_score(score_rows(at_80), "2025")
    assert (available.coverage, available.status, available.grade) == (
        80,
        "available",
        "Stable",
    )
    # 15 profitability + 10 liquidity + 20? Leverage contributes 25, cash quality 15.
    at_65 = at_80 - {"revenue_growth", "net_income_growth", "operating_profit_margin"}
    provisional = compute_health_score(score_rows(at_65), "2025")
    assert provisional.coverage == 65 and provisional.status == "provisional"
    assert provisional.weights_used["growth"] == 0
    assert provisional.weights_used["profitability"] == D("0.30") / D("0.90")
    at_60 = at_65 - {"return_on_assets"}
    assert compute_health_score(score_rows(at_60), "2025").status == "provisional"
    failed = compute_health_score(score_rows(at_60 - {"return_on_equity"}), "2025")
    assert (
        failed.coverage == 55 and failed.overall_score is None and failed.grade is None
    )
    category_failed = compute_health_score(
        score_rows(metrics - {"ocf_to_net_income"}), "2025"
    )
    assert category_failed.coverage > 80 and category_failed.status == "unavailable"


@pytest.mark.parametrize(
    ("score", "expected"),
    [(39.99, "High Risk"), (40, "Watch"), (60, "Stable"), (80, "Strong")],
)
def test_grade_thresholds(score, expected):
    assert _grade(D(str(score))) == expected


def test_inverted_interpolation_and_alias_safety():
    assert _interpolate_score(D(".45"), *SCORING_BENCHMARKS["debt_to_equity"]) == 70
    assert normalize_metric_label("Total liabilities") == "total_liabilities"
    assert (
        normalize_metric_label(
            "Expenditure on property, plant and equipment and intangibles"
        )
        == "capital_expenditure"
    )
    for label in [
        "Total financial liabilities",
        "Short term borrowings",
        "Gross margin",
        "Interest paid",
    ]:
        assert normalize_metric_label(label) is None


def test_persisted_evidence_basis_scope_risk_and_reanalysis(db_session):
    user_id = uuid4()
    db_session.execute(supabase_auth_users.insert().values(id=user_id))
    report = Report(
        owner=Profile(id=user_id),
        company_name="Wipro Limited",
        original_filename="sample.pdf",
        reporting_period="FY2025",
        storage_path="sample.pdf",
        file_size=1024,
    )
    db_session.add(report)
    db_session.flush()

    def fact(
        metric,
        value,
        page,
        *,
        scale="crore",
        basis="31 March 2025",
        scope=StatementScope.CONSOLIDATED,
    ):
        return FinancialValue(
            StatementType.INCOME_STATEMENT,
            metric,
            metric,
            D(value),
            "2025",
            basis,
            "INR",
            None,
            scale,
            page,
            f"p{page}-t1",
            ExtractionMethod.PDF_TEXT,
            scope=scope,
        )

    values = [
        fact("revenue", 2, 10),
        fact("revenue", 20, 11, scale="million"),
        fact("net_income", -500, 10, scale="thousand"),
        fact("net_income", 99, 12, basis="31 March 2025 restated"),
        fact("net_income", 12, 13, scope=StatementScope.STANDALONE),
    ]
    result = PDFProcessingResult(
        None, {}, [], [], [], values, document_type="annual_report"
    )
    first = run_financial_analysis(report.id, result, db_session)
    second = run_financial_analysis(report.id, result, db_session)
    rows = db_session.scalars(
        select(FinancialRatio).where(FinancialRatio.report_id == report.id)
    ).all()
    assert len(rows) == 20
    margin = next(r for r in rows if r.ratio_id == "net_profit_margin")
    assert margin.value == D("-2.5")
    assert [a["source_page"] for a in margin.calculation["inputs"]] == [10, 10]
    risk = db_session.scalars(
        select(RiskFlag).where(RiskFlag.report_id == report.id)
    ).one()
    assert risk.rule_id == "negative_net_profit" and risk.reporting_period == "2025"
    assert risk.evidence["thresholds"] == {"net_income_below": "0"}
    assert risk.evidence["implications"]
    assert risk.evidence["inputs"][0]["original_unit"] == "thousand"
    assert first["outcome"] == second["outcome"] == "partial"
    assert second["snapshot"]["health"]["grade"] is None
    for outcome in (first, second):
        assessments = {risk["rule_id"]: risk for risk in outcome["snapshot"]["risk_assessments"]}
        assert assessments["negative_net_profit"]["state"] == "detected"
        assert assessments["negative_net_profit"]["inputs"][0]["source_page"] == 10
        assert assessments["debt_stress"]["state"] == "not_assessed"
    report.company_name = "Example Bank"
    unsupported = run_financial_analysis(report.id, result, db_session)
    assert unsupported["outcome"] == "unsupported"
    assert not db_session.scalars(
        select(FinancialRatio).where(FinancialRatio.report_id == report.id)
    ).all()


@pytest.mark.parametrize(
    ("include_optional", "expected_status"),
    [(True, "available"), (False, "provisional")],
)
def test_persisted_eligible_scores_and_stale_score_removal(
    db_session, include_optional, expected_status
):
    from app.modules.financial_analysis.inputs import _PRIMARY_STATEMENTS
    from app.modules.financial_analysis.models import FinancialHealthScore

    uid = uuid4()
    db_session.execute(supabase_auth_users.insert().values(id=uid))
    report = Report(
        owner=Profile(id=uid),
        company_name="HCLTech",
        original_filename="sample.pdf",
        reporting_period="FY2025",
        storage_path="health.pdf",
        file_size=1024,
    )
    db_session.add(report)
    db_session.flush()
    items = {
        "revenue": 1000,
        "net_income": 150,
        "operating_income": 200,
        "ebit": 180,
        "total_equity": 650,
        "total_assets": 1200,
        "current_assets": 500,
        "current_liabilities": 250,
        "total_debt": 120,
        "interest_expense": 30,
        "net_cash_from_operations": 180,
        "capital_expenditure": -50,
    }
    if include_optional:
        items.update(
            {
                "gross_profit": 400,
                "ebitda": 250,
                "cash_and_cash_equivalents": 130,
                "eligible_liquid_investments": 20,
            }
        )
    else:
        del items["operating_income"]
    records = [
        FinancialValue(
            StatementType(_PRIMARY_STATEMENTS[metric]),
            metric,
            metric,
            D(value),
            year,
            f"31 March {year}",
            "INR",
            None,
            "crore",
            1,
            "p1-t1",
            ExtractionMethod.PDF_TEXT,
            scope=StatementScope.CONSOLIDATED,
        )
        for year in ("2025", "2024")
        for metric, value in items.items()
    ]
    payload = PDFProcessingResult(
        None, {}, [], [], [], records, document_type="annual_report"
    )
    result = run_financial_analysis(report.id, payload, db_session, profile="it_services_v1")
    assert result["score_available"]
    health = result["snapshot"]["health"]
    assert health["status"] == expected_status
    score = db_session.scalar(
        select(FinancialHealthScore).where(FinancialHealthScore.report_id == report.id)
    )
    assert score.grade == health["grade"]
    payload.values = records[:1]
    result = run_financial_analysis(report.id, payload, db_session, profile="it_services_v1")
    assert not result["score_available"]
    assert (
        db_session.scalar(
            select(FinancialHealthScore).where(
                FinancialHealthScore.report_id == report.id
            )
        )
        is None
    )
