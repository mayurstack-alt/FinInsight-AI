"""Unit and integration tests for Phase 7 financial analysis module.

Tests cover:
1. 17 financial ratios calculation across 6 categories
2. Missing and zero denominator handling
3. Sector-adjusted linear interpolation health scoring
4. Proportional weight redistribution for missing categories
5. 7 rule-based risk detectors (including trend and compound conditions)
6. Relational database persistence, quality-based conflict resolution, idempotency
"""

from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.modules.auth.models import Profile
from app.modules.financial_analysis.models import (
    ExtractedFinancial,
    FinancialHealthScore,
    FinancialRatio,
    RiskFlag,
)
from app.modules.financial_analysis.ratios import RatioResult, compute_all_ratios
from app.modules.financial_analysis.risk import RiskFlagResult, detect_risks
from app.modules.financial_analysis.scoring import (
    ScoringError,
    _interpolate_score,
    compute_health_score,
)
from app.modules.financial_analysis.service import (
    _build_financials_dict,
    run_financial_analysis,
)
from app.modules.pdf_processing.models import (
    ExtractionMethod,
    FinancialValue,
    PDFProcessingResult,
    StatementScope,
    StatementType,
    ValidationStatus,
)
from app.modules.reports.models import Report, ReportStatus


@pytest.fixture
def healthy_financials() -> dict[str, dict[str, Decimal | None]]:
    """Sample financials representing a healthy IT services firm (TCS/Infosys archetype)."""
    return {
        "revenue": {"FY2024": Decimal("240000"), "FY2023": Decimal("213000")},
        "gross_profit": {"FY2024": Decimal("85000"), "FY2023": Decimal("76000")},
        "operating_income": {"FY2024": Decimal("58000"), "FY2023": Decimal("52000")},
        "net_income": {"FY2024": Decimal("46483"), "FY2023": Decimal("42303")},
        "total_assets": {"FY2024": Decimal("210000"), "FY2023": Decimal("190000")},
        "total_equity": {"FY2024": Decimal("134000"), "FY2023": Decimal("123000")},
        "current_assets": {"FY2024": Decimal("95000"), "FY2023": Decimal("85000")},
        "current_liabilities": {"FY2024": Decimal("48000"), "FY2023": Decimal("43000")},
        "cash_and_cash_equivalents": {"FY2024": Decimal("15000"), "FY2023": Decimal("12000")},
        "trade_receivables": {"FY2024": Decimal("45000"), "FY2023": Decimal("41000")},
        "total_debt": {"FY2024": Decimal("1500"), "FY2023": Decimal("1800")},
        "finance_costs": {"FY2024": Decimal("200"), "FY2023": Decimal("220")},
        "net_cash_from_operations": {"FY2024": Decimal("52000"), "FY2023": Decimal("45000")},
        "capital_expenditure": {"FY2024": Decimal("4800"), "FY2023": Decimal("4500")},
        "depreciation_amortization": {"FY2024": Decimal("5000"), "FY2023": Decimal("4500")},
        "inventory": {"FY2024": Decimal("0"), "FY2023": Decimal("0")},
    }


# ===========================================================================
# 1. Ratio Engine Tests
# ===========================================================================


def test_gross_profit_margin_basic(healthy_financials: dict[str, dict[str, Decimal | None]]) -> None:
    ratios = compute_all_ratios(healthy_financials, "consolidated", ["FY2024", "FY2023"])
    gpm = next(r for r in ratios if r.ratio_id == "gross_profit_margin" and r.reporting_period == "FY2024")
    assert gpm.is_meaningful is True
    assert gpm.value is not None
    # 85000 / 240000 * 100 = 35.416667
    assert round(gpm.value, 2) == Decimal("35.42")
    assert gpm.unit == "percent"


def test_net_profit_margin_basic(healthy_financials: dict[str, dict[str, Decimal | None]]) -> None:
    ratios = compute_all_ratios(healthy_financials, "consolidated", ["FY2024"])
    npm = next(r for r in ratios if r.ratio_id == "net_profit_margin")
    assert npm.value is not None
    # 46483 / 240000 * 100 = 19.3679
    assert round(npm.value, 2) == Decimal("19.37")


def test_roe_with_average_equity(healthy_financials: dict[str, dict[str, Decimal | None]]) -> None:
    ratios = compute_all_ratios(healthy_financials, "consolidated", ["FY2024", "FY2023"])
    roe = next(r for r in ratios if r.ratio_id == "return_on_equity" and r.reporting_period == "FY2024")
    assert roe.is_meaningful is True
    # Avg equity = (134000 + 123000) / 2 = 128500
    # ROE = 46483 / 128500 * 100 = 36.1735
    assert round(roe.value, 2) == Decimal("36.17")  # type: ignore[arg-type]


def test_roe_single_period_fallback(healthy_financials: dict[str, dict[str, Decimal | None]]) -> None:
    # Single period provided -> average falls back to current equity
    ratios = compute_all_ratios(healthy_financials, "consolidated", ["FY2024"])
    roe = next(r for r in ratios if r.ratio_id == "return_on_equity")
    assert roe.is_meaningful is True
    # 46483 / 134000 * 100 = 34.6888
    assert round(roe.value, 2) == Decimal("34.69")  # type: ignore[arg-type]


def test_quick_ratio_skipped_when_no_inventory(healthy_financials: dict[str, dict[str, Decimal | None]]) -> None:
    # IT services firm has 0 inventory
    ratios = compute_all_ratios(healthy_financials, "consolidated", ["FY2024"])
    qr = next(r for r in ratios if r.ratio_id == "quick_ratio")
    assert qr.value is None
    assert qr.is_meaningful is False


def test_quick_ratio_computed_when_positive_inventory(healthy_financials: dict[str, dict[str, Decimal | None]]) -> None:
    healthy_financials["inventory"] = {"FY2024": Decimal("5000")}
    ratios = compute_all_ratios(healthy_financials, "consolidated", ["FY2024"])
    qr = next(r for r in ratios if r.ratio_id == "quick_ratio")
    assert qr.is_meaningful is True
    # (95000 - 5000) / 48000 = 1.875
    assert round(qr.value, 2) == Decimal("1.88")  # type: ignore[arg-type]


def test_debt_to_equity_missing_total_debt() -> None:
    financials: dict[str, dict[str, Decimal | None]] = {
        "total_equity": {"FY2024": Decimal("100000")},
        "total_liabilities": {"FY2024": Decimal("50000")},  # Should NOT be substituted for total_debt
    }
    ratios = compute_all_ratios(financials, "consolidated", ["FY2024"])
    de = next(r for r in ratios if r.ratio_id == "debt_to_equity")
    assert de.value is None
    assert de.is_meaningful is False
    assert "total_debt" in de.missing_inputs


def test_growth_ratio_zero_prior_period() -> None:
    financials: dict[str, dict[str, Decimal | None]] = {
        "revenue": {"FY2024": Decimal("1000"), "FY2023": Decimal("0")},
    }
    ratios = compute_all_ratios(financials, "consolidated", ["FY2024", "FY2023"])
    rev_growth = next(r for r in ratios if r.ratio_id == "revenue_growth" and r.reporting_period == "FY2024")
    assert rev_growth.value is None
    assert rev_growth.is_meaningful is False


def test_growth_ratio_negative_prior_period() -> None:
    financials: dict[str, dict[str, Decimal | None]] = {
        "net_income": {"FY2024": Decimal("100"), "FY2023": Decimal("-200")},
    }
    ratios = compute_all_ratios(financials, "consolidated", ["FY2024", "FY2023"])
    growth = next(r for r in ratios if r.ratio_id == "net_income_growth" and r.reporting_period == "FY2024")
    assert growth.is_meaningful is True
    # (100 - (-200)) / abs(-200) * 100 = 300 / 200 * 100 = 150%
    assert growth.value == Decimal("150.0")


def test_free_cash_flow_negative() -> None:
    financials: dict[str, dict[str, Decimal | None]] = {
        "net_cash_from_operations": {"FY2024": Decimal("500")},
        "capital_expenditure": {"FY2024": Decimal("1200")},
    }
    ratios = compute_all_ratios(financials, "consolidated", ["FY2024"])
    fcf = next(r for r in ratios if r.ratio_id == "free_cash_flow")
    assert fcf.is_meaningful is True
    assert fcf.value == Decimal("-700")


def test_missing_numerator_returns_none() -> None:
    financials: dict[str, dict[str, Decimal | None]] = {
        "revenue": {"FY2024": Decimal("10000")},
    }
    ratios = compute_all_ratios(financials, "consolidated", ["FY2024"])
    npm = next(r for r in ratios if r.ratio_id == "net_profit_margin")
    assert npm.value is None
    assert npm.is_meaningful is False
    assert "net_income" in npm.missing_inputs


def test_zero_denominator_returns_none_not_error() -> None:
    financials: dict[str, dict[str, Decimal | None]] = {
        "net_income": {"FY2024": Decimal("1000")},
        "revenue": {"FY2024": Decimal("0")},
    }
    ratios = compute_all_ratios(financials, "consolidated", ["FY2024"])
    npm = next(r for r in ratios if r.ratio_id == "net_profit_margin")
    assert npm.value is None
    assert npm.is_meaningful is False


# ===========================================================================
# 2. Risk Detection Engine Tests
# ===========================================================================


def test_no_risks_for_healthy_company(healthy_financials: dict[str, dict[str, Decimal | None]]) -> None:
    ratios = compute_all_ratios(healthy_financials, "consolidated", ["FY2024", "FY2023"])
    flags = detect_risks(healthy_financials, ratios, "FY2024", "FY2023", ["FY2024", "FY2023"])
    assert len(flags) == 0


def test_negative_net_profit_fires_high() -> None:
    financials: dict[str, dict[str, Decimal | None]] = {
        "net_income": {"FY2024": Decimal("-5000")},
    }
    flags = detect_risks(financials, [], "FY2024", None, ["FY2024"])
    assert any(f.rule_id == "negative_net_profit" and f.severity == "High" for f in flags)


def test_negative_net_profit_skipped_when_missing() -> None:
    flags = detect_risks({}, [], "FY2024", None, ["FY2024"])
    assert not any(f.rule_id == "negative_net_profit" for f in flags)


def test_declining_margin_fires_above_2pp_threshold() -> None:
    ratios = [
        RatioResult(
            ratio_id="operating_profit_margin",
            category="profitability",
            display_name="Operating Margin",
            value=Decimal("20.0"),
            unit="percent",
            reporting_period="FY2024",
            scope="consolidated",
            is_meaningful=True,
        ),
        RatioResult(
            ratio_id="operating_profit_margin",
            category="profitability",
            display_name="Operating Margin",
            value=Decimal("23.0"),  # 3pp decline > 2pp threshold
            unit="percent",
            reporting_period="FY2023",
            scope="consolidated",
            is_meaningful=True,
        ),
    ]
    flags = detect_risks({}, ratios, "FY2024", "FY2023", ["FY2024", "FY2023"])
    assert any(f.rule_id == "declining_operating_margin" and f.severity == "Medium" for f in flags)


def test_declining_margin_does_not_fire_below_2pp_threshold() -> None:
    ratios = [
        RatioResult(
            ratio_id="operating_profit_margin",
            category="profitability",
            display_name="Operating Margin",
            value=Decimal("22.0"),
            unit="percent",
            reporting_period="FY2024",
            scope="consolidated",
            is_meaningful=True,
        ),
        RatioResult(
            ratio_id="operating_profit_margin",
            category="profitability",
            display_name="Operating Margin",
            value=Decimal("23.0"),  # 1pp decline <= 2pp threshold
            unit="percent",
            reporting_period="FY2023",
            scope="consolidated",
            is_meaningful=True,
        ),
    ]
    flags = detect_risks({}, ratios, "FY2024", "FY2023", ["FY2024", "FY2023"])
    assert not any(f.rule_id == "declining_operating_margin" for f in flags)


def test_current_ratio_below_1_fires() -> None:
    ratios = [
        RatioResult(
            ratio_id="current_ratio",
            category="liquidity",
            display_name="Current Ratio",
            value=Decimal("0.85"),
            unit="ratio",
            reporting_period="FY2024",
            scope="consolidated",
            is_meaningful=True,
        )
    ]
    flags = detect_risks({}, ratios, "FY2024", None, ["FY2024"])
    assert any(f.rule_id == "current_ratio_below_1" and f.severity == "High" for f in flags)


def test_debt_stress_fires_only_when_both_conditions_met() -> None:
    # Both: D/E > 2.0 AND IC < 2.0
    ratios = [
        RatioResult(
            ratio_id="debt_to_equity",
            category="leverage",
            display_name="Debt to Equity",
            value=Decimal("2.5"),
            unit="ratio",
            reporting_period="FY2024",
            scope="consolidated",
            is_meaningful=True,
        ),
        RatioResult(
            ratio_id="interest_coverage",
            category="leverage",
            display_name="Interest Coverage",
            value=Decimal("1.5"),
            unit="times",
            reporting_period="FY2024",
            scope="consolidated",
            is_meaningful=True,
        ),
    ]
    flags = detect_risks({}, ratios, "FY2024", None, ["FY2024"])
    assert any(f.rule_id == "debt_stress" and f.severity == "Medium" for f in flags)


def test_debt_stress_does_not_fire_high_de_good_coverage() -> None:
    # High D/E (3.0 > 2.0) but strong Interest Coverage (6.0 >= 2.0)
    ratios = [
        RatioResult(
            ratio_id="debt_to_equity",
            category="leverage",
            display_name="Debt to Equity",
            value=Decimal("3.0"),
            unit="ratio",
            reporting_period="FY2024",
            scope="consolidated",
            is_meaningful=True,
        ),
        RatioResult(
            ratio_id="interest_coverage",
            category="leverage",
            display_name="Interest Coverage",
            value=Decimal("6.0"),
            unit="times",
            reporting_period="FY2024",
            scope="consolidated",
            is_meaningful=True,
        ),
    ]
    flags = detect_risks({}, ratios, "FY2024", None, ["FY2024"])
    assert not any(f.rule_id == "debt_stress" for f in flags)


def test_earnings_quality_concern_fires_positive_profit_negative_ocf() -> None:
    financials: dict[str, dict[str, Decimal | None]] = {
        "net_income": {"FY2024": Decimal("5000")},  # Positive profit
        "net_cash_from_operations": {"FY2024": Decimal("-1200")},  # Negative OCF
    }
    flags = detect_risks(financials, [], "FY2024", None, ["FY2024"])
    assert any(f.rule_id == "earnings_quality_concern" and f.severity == "High" for f in flags)


def test_earnings_quality_concern_does_not_fire_when_ocf_positive() -> None:
    financials: dict[str, dict[str, Decimal | None]] = {
        "net_income": {"FY2024": Decimal("5000")},
        "net_cash_from_operations": {"FY2024": Decimal("1000")},  # Lower than NI but positive
    }
    flags = detect_risks(financials, [], "FY2024", None, ["FY2024"])
    assert not any(f.rule_id == "earnings_quality_concern" for f in flags)


def test_collection_risk_fires_on_3_period_rising_trend() -> None:
    # Periods latest -> oldest: FY2024 (80d) > FY2023 (65d) > FY2022 (50d)
    ratios = [
        RatioResult("receivable_days", "efficiency", "DSO", Decimal("80"), "days", "FY2024", "consolidated", is_meaningful=True),
        RatioResult("receivable_days", "efficiency", "DSO", Decimal("65"), "days", "FY2023", "consolidated", is_meaningful=True),
        RatioResult("receivable_days", "efficiency", "DSO", Decimal("50"), "days", "FY2022", "consolidated", is_meaningful=True),
    ]
    flags = detect_risks({}, ratios, "FY2024", "FY2023", ["FY2024", "FY2023", "FY2022"])
    assert any(f.rule_id == "collection_risk" and f.severity == "Medium" for f in flags)


def test_collection_risk_does_not_fire_with_only_2_periods() -> None:
    ratios = [
        RatioResult("receivable_days", "efficiency", "DSO", Decimal("80"), "days", "FY2024", "consolidated", is_meaningful=True),
        RatioResult("receivable_days", "efficiency", "DSO", Decimal("65"), "days", "FY2023", "consolidated", is_meaningful=True),
    ]
    flags = detect_risks({}, ratios, "FY2024", "FY2023", ["FY2024", "FY2023"])
    assert not any(f.rule_id == "collection_risk" for f in flags)


def test_collection_risk_does_not_fire_on_non_monotonic_trend() -> None:
    # 80d -> 60d -> 70d (not consecutive rise)
    ratios = [
        RatioResult("receivable_days", "efficiency", "DSO", Decimal("80"), "days", "FY2024", "consolidated", is_meaningful=True),
        RatioResult("receivable_days", "efficiency", "DSO", Decimal("60"), "days", "FY2023", "consolidated", is_meaningful=True),
        RatioResult("receivable_days", "efficiency", "DSO", Decimal("70"), "days", "FY2022", "consolidated", is_meaningful=True),
    ]
    flags = detect_risks({}, ratios, "FY2024", "FY2023", ["FY2024", "FY2023", "FY2022"])
    assert not any(f.rule_id == "collection_risk" for f in flags)


def test_revenue_decline_fires() -> None:
    ratios = [
        RatioResult(
            ratio_id="revenue_growth",
            category="growth",
            display_name="Revenue Growth",
            value=Decimal("-5.2"),
            unit="percent",
            reporting_period="FY2024",
            scope="consolidated",
            is_meaningful=True,
        )
    ]
    flags = detect_risks({}, ratios, "FY2024", None, ["FY2024"])
    assert any(f.rule_id == "revenue_decline" and f.severity == "High" for f in flags)


# ===========================================================================
# 3. Health Scoring Tests
# ===========================================================================


def test_interpolation_at_exact_breakpoint() -> None:
    # net_profit_margin: (10, 60), (15, 80)
    bps = [
        (Decimal("0"), Decimal("0")),
        (Decimal("5"), Decimal("40")),
        (Decimal("10"), Decimal("60")),
        (Decimal("15"), Decimal("80")),
        (Decimal("20"), Decimal("100")),
    ]
    score = _interpolate_score(Decimal("15"), bps, inverted=False)
    assert score == Decimal("80")


def test_interpolation_between_breakpoints() -> None:
    # Midpoint between 10 (score 60) and 15 (score 80) -> value 12.5 -> score 70
    bps = [
        (Decimal("10"), Decimal("60")),
        (Decimal("15"), Decimal("80")),
    ]
    score = _interpolate_score(Decimal("12.5"), bps, inverted=False)
    assert score == Decimal("70")


def test_grade_strong_above_80(healthy_financials: dict[str, dict[str, Decimal | None]]) -> None:
    ratios = compute_all_ratios(healthy_financials, "consolidated", ["FY2024", "FY2023"])
    result = compute_health_score(ratios, "FY2024")
    assert result.overall_score >= Decimal("80")
    assert result.grade == "Strong"


def test_grade_high_risk_below_40() -> None:
    # Distressed company: low margins, low liquidity, high debt
    ratios = [
        RatioResult("net_profit_margin", "profitability", "NPM", Decimal("1.0"), "percent", "FY2024", "consolidated", is_meaningful=True),
        RatioResult("current_ratio", "liquidity", "CR", Decimal("0.6"), "ratio", "FY2024", "consolidated", is_meaningful=True),
        RatioResult("debt_to_equity", "leverage", "D/E", Decimal("3.5"), "ratio", "FY2024", "consolidated", is_meaningful=True),
    ]
    result = compute_health_score(ratios, "FY2024")
    assert result.overall_score < Decimal("40")
    assert result.grade == "High Risk"


def test_missing_category_redistributes_weight() -> None:
    # Provide only profitability and liquidity ratios
    ratios = [
        RatioResult("net_profit_margin", "profitability", "NPM", Decimal("20.0"), "percent", "FY2024", "consolidated", is_meaningful=True),
        RatioResult("current_ratio", "liquidity", "CR", Decimal("2.5"), "ratio", "FY2024", "consolidated", is_meaningful=True),
    ]
    result = compute_health_score(ratios, "FY2024")
    # Weights for profitability (0.30) and liquidity (0.20) sum to 0.50
    # Rescaled: profitability = 0.30 / 0.50 = 0.60, liquidity = 0.20 / 0.50 = 0.40
    assert result.weights_used["profitability"] == Decimal("0.60")
    assert result.weights_used["liquidity"] == Decimal("0.40")
    assert result.overall_score == Decimal("100.00")


def test_all_categories_missing_raises_error() -> None:
    with pytest.raises(ScoringError):
        compute_health_score([], "FY2024")


# ===========================================================================
# 4. Persistence and Integration Tests (SQLite in-memory)
# ===========================================================================


def test_persist_extracted_financials_idempotent(db_session) -> None:
    user_id = uuid4()
    profile = Profile(id=user_id, full_name="Analyst")
    db_session.add(profile)
    report = Report(
        user_id=user_id,
        company_name="Test Tech",
        original_filename="report.pdf",
        reporting_period="FY2024",
        storage_path="user/report.pdf",
        file_size=1024,
        status=ReportStatus.UPLOADED,
    )
    db_session.add(report)
    db_session.commit()

    val = FinancialValue(
        statement_type=StatementType.INCOME_STATEMENT,
        metric_label="Revenue",
        normalized_metric_id="revenue",
        value=Decimal("50000"),
        reporting_period="FY2024",
        period_label="2024",
        currency="INR",
        currency_symbol="₹",
        unit_scale="crores",
        source_page=12,
        source_table_ref="p12_t1",
        extraction_method=ExtractionMethod.PDF_TEXT,
        validation_status=ValidationStatus.VALID,
        scope=StatementScope.CONSOLIDATED,
    )

    pdf_result = PDFProcessingResult(
        source_report_id=str(report.id),
        document_metadata={},
        page_texts=[],
        statements=[],
        tables=[],
        values=[val],
    )

    # First run
    run_financial_analysis(report.id, pdf_result, db_session)
    count_1 = db_session.scalar(select(ExtractedFinancial).where(ExtractedFinancial.report_id == report.id))
    assert count_1 is not None

    # Second run — must not duplicate rows
    run_financial_analysis(report.id, pdf_result, db_session)
    rows = db_session.scalars(select(ExtractedFinancial).where(ExtractedFinancial.report_id == report.id)).all()
    assert len(rows) == 1
    assert rows[0].metric_id == "revenue"
    assert rows[0].value == Decimal("50000")


def test_unknown_metric_id_stored_as_dunder_unknown(db_session) -> None:
    user_id = uuid4()
    db_session.add(Profile(id=user_id, full_name="Analyst"))
    report = Report(
        user_id=user_id,
        company_name="Tech Corp",
        original_filename="corp.pdf",
        reporting_period="FY2024",
        storage_path="user/corp.pdf",
        file_size=1024,
    )
    db_session.add(report)
    db_session.commit()

    val = FinancialValue(
        statement_type=StatementType.BALANCE_SHEET,
        metric_label="Unrecognized Custom Line Item",
        normalized_metric_id=None,  # Not matching any alias
        value=Decimal("1234"),
        reporting_period="FY2024",
        period_label="2024",
        currency="INR",
        currency_symbol=None,
        unit_scale=None,
        source_page=5,
        source_table_ref="p5_t1",
        extraction_method=ExtractionMethod.PDF_TEXT,
        scope=StatementScope.CONSOLIDATED,
    )

    pdf_result = PDFProcessingResult(
        source_report_id=str(report.id),
        document_metadata={},
        page_texts=[],
        statements=[],
        tables=[],
        values=[val],
    )

    run_financial_analysis(report.id, pdf_result, db_session)
    row = db_session.scalar(select(ExtractedFinancial).where(ExtractedFinancial.report_id == report.id))
    assert row is not None
    assert row.metric_id == "__unknown__"
    assert row.value == Decimal("1234")


def test_none_value_stored_with_value_unavailable_true(db_session) -> None:
    user_id = uuid4()
    db_session.add(Profile(id=user_id, full_name="Analyst"))
    report = Report(
        user_id=user_id,
        company_name="Tech Corp",
        original_filename="corp.pdf",
        reporting_period="FY2024",
        storage_path="user/corp2.pdf",
        file_size=1024,
    )
    db_session.add(report)
    db_session.commit()

    val = FinancialValue(
        statement_type=StatementType.INCOME_STATEMENT,
        metric_label="Tax Expense",
        normalized_metric_id="tax_expense",
        value=None,  # Extraction failure or unparsable text
        reporting_period="FY2024",
        period_label="2024",
        currency="INR",
        currency_symbol=None,
        unit_scale=None,
        source_page=6,
        source_table_ref="p6_t1",
        extraction_method=ExtractionMethod.PDF_TEXT,
        validation_status=ValidationStatus.MISSING,
        scope=StatementScope.CONSOLIDATED,
    )

    pdf_result = PDFProcessingResult(
        source_report_id=str(report.id),
        document_metadata={},
        page_texts=[],
        statements=[],
        tables=[],
        values=[val],
    )

    run_financial_analysis(report.id, pdf_result, db_session)
    row = db_session.scalar(select(ExtractedFinancial).where(ExtractedFinancial.report_id == report.id))
    assert row is not None
    assert row.value is None
    assert row.value_unavailable is True


def test_build_financials_dict_prefers_valid_over_warning(db_session) -> None:
    user_id = uuid4()
    db_session.add(Profile(id=user_id, full_name="Analyst"))
    report = Report(
        user_id=user_id,
        company_name="Tech Corp",
        original_filename="corp.pdf",
        reporting_period="FY2024",
        storage_path="user/corp3.pdf",
        file_size=1024,
    )
    db_session.add(report)
    db_session.commit()

    # Insert two values for same metric & period: one WARNING (value 100), one VALID (value 200)
    v1 = ExtractedFinancial(
        report_id=report.id,
        statement_type="income_statement",
        scope="consolidated",
        metric_id="revenue",
        metric_label="Revenue A",
        value=Decimal("100"),
        reporting_period="FY2024",
        source_page=1,
        source_table_ref="t1",
        extraction_method="pdf_text",
        validation_status="warning",
        confidence=Decimal("0.90"),
    )
    v2 = ExtractedFinancial(
        report_id=report.id,
        statement_type="income_statement",
        scope="consolidated",
        metric_id="revenue",
        metric_label="Revenue B",
        value=Decimal("200"),
        reporting_period="FY2024",
        source_page=2,
        source_table_ref="t2",
        extraction_method="pdf_text",
        validation_status="valid",
        confidence=Decimal("0.85"),
    )
    db_session.add_all([v1, v2])
    db_session.commit()

    f_dict = _build_financials_dict(report.id, "consolidated", db_session)
    # Must prefer VALID over WARNING even though WARNING had higher confidence
    assert f_dict["revenue"]["FY2024"] == Decimal("200")


def test_run_financial_analysis_end_to_end(db_session) -> None:
    user_id = uuid4()
    db_session.add(Profile(id=user_id, full_name="Analyst"))
    report = Report(
        user_id=user_id,
        company_name="Infosys",
        original_filename="infy_fy24.pdf",
        reporting_period="FY2024",
        storage_path="user/infy_fy24.pdf",
        file_size=2048,
        status=ReportStatus.PROCESSING,
    )
    db_session.add(report)
    db_session.commit()

    raw_items = [
        ("revenue", Decimal("153670"), StatementType.INCOME_STATEMENT),
        ("operating_income", Decimal("31747"), StatementType.INCOME_STATEMENT),
        ("net_income", Decimal("26233"), StatementType.INCOME_STATEMENT),
        ("gross_profit", Decimal("51000"), StatementType.INCOME_STATEMENT),
        ("current_assets", Decimal("72000"), StatementType.BALANCE_SHEET),
        ("current_liabilities", Decimal("33000"), StatementType.BALANCE_SHEET),
        ("cash_and_cash_equivalents", Decimal("14000"), StatementType.BALANCE_SHEET),
        ("trade_receivables", Decimal("31000"), StatementType.BALANCE_SHEET),
        ("total_assets", Decimal("128000"), StatementType.BALANCE_SHEET),
        ("total_equity", Decimal("86000"), StatementType.BALANCE_SHEET),
        ("total_debt", Decimal("800"), StatementType.BALANCE_SHEET),
        ("finance_costs", Decimal("150"), StatementType.INCOME_STATEMENT),
        ("net_cash_from_operations", Decimal("28000"), StatementType.CASH_FLOW_STATEMENT),
        ("capital_expenditure", Decimal("3000"), StatementType.CASH_FLOW_STATEMENT),
    ]

    values: list[FinancialValue] = []
    for metric, val, stmt_type in raw_items:
        values.append(
            FinancialValue(
                statement_type=stmt_type,
                metric_label=metric.replace("_", " ").title(),
                normalized_metric_id=metric,
                value=val,
                reporting_period="FY2024",
                period_label="Year ended Mar 31, 2024",
                currency="INR",
                currency_symbol="₹",
                unit_scale="crores",
                source_page=10,
                source_table_ref="p10_t1",
                extraction_method=ExtractionMethod.PDF_TEXT,
                validation_status=ValidationStatus.VALID,
                scope=StatementScope.CONSOLIDATED,
            )
        )

    pdf_result = PDFProcessingResult(
        source_report_id=str(report.id),
        document_metadata={"company": "Infosys"},
        page_texts=[],
        statements=[],
        tables=[],
        values=values,
    )

    run_financial_analysis(report.id, pdf_result, db_session)

    # 1. Report updated to completed
    db_session.refresh(report)
    assert report.status == ReportStatus.COMPLETED

    # 2. Extracted financials stored
    stored_financials = db_session.scalars(
        select(ExtractedFinancial).where(ExtractedFinancial.report_id == report.id)
    ).all()
    assert len(stored_financials) == len(raw_items)

    # 3. Ratios calculated and stored
    stored_ratios = db_session.scalars(
        select(FinancialRatio).where(FinancialRatio.report_id == report.id)
    ).all()
    assert len(stored_ratios) > 0
    npm = next(r for r in stored_ratios if r.ratio_id == "net_profit_margin")
    assert npm.value is not None
    assert round(npm.value, 1) == Decimal("17.1")

    # 4. Health score computed and stored
    score = db_session.scalar(
        select(FinancialHealthScore).where(FinancialHealthScore.report_id == report.id)
    )
    assert score is not None
    assert score.overall_score >= Decimal("80")
    assert score.grade == "Strong"
    assert score.profitability_score is not None

    # 5. Risk flags evaluated (healthy firm -> 0 flags)
    flags = db_session.scalars(
        select(RiskFlag).where(RiskFlag.report_id == report.id)
    ).all()
    assert len(flags) == 0

