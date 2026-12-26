import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from shutil import which
from uuid import uuid4

import pymupdf
import pytest
from app.config import get_settings
from app.database import supabase_auth_users
from app.modules.auth.models import Profile
from app.modules.pdf_processing.cli import main as run_pdf_cli
from app.modules.pdf_processing.detection import (
    analyze_pages,
    detect_financial_statements,
)
from app.modules.pdf_processing.loader import load_pdf
from app.modules.pdf_processing.models import (
    ExtractionMethod,
    FinancialTable,
    FinancialValue,
    OCRPageResult,
    PageText,
    PageType,
    PDFProcessingError,
    StatementScope,
    StatementType,
    ValidationStatus,
)
from app.modules.pdf_processing.normalization import (
    normalize_financial_tables,
    parse_reporting_period,
)
from app.modules.pdf_processing.ocr import _group_ocr_data, _layout_ocr_data, run_ocr
from app.modules.pdf_processing.pipeline import process_pdf, process_report
from app.modules.pdf_processing.tables import extract_financial_tables
from app.modules.pdf_processing.validation import validate_financial_values
from app.modules.reports.models import Report, ReportStatus

from tests.pdf_samples import (
    financial_report_pdf,
    mixed_text_and_scan_pdf,
    scanned_balance_sheet_pdf,
    scanned_report_pdf,
)


def _tesseract_available() -> bool:
    configured = get_settings().tesseract_cmd
    return which("tesseract") is not None or bool(
        configured and Path(configured).is_file()
    )


class MemoryStorage:
    def __init__(self, pdf: bytes) -> None:
        self.pdf = pdf
        self.paths: list[str] = []

    def download(self, path: str) -> bytes:
        self.paths.append(path)
        return self.pdf


def test_loader_extracts_page_indexed_text_metadata_and_blank_pages() -> None:
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((40, 50), "Annual financial statements")
    document.new_page()
    page = document.new_page()
    page.insert_text((40, 50), "Cash flow statement")
    document.set_metadata(
        {"title": "Synthetic annual report", "author": "Test fixture"}
    )
    payload = document.tobytes()
    document.close()

    loaded = load_pdf(payload)
    assert loaded.page_count == 3
    assert loaded.pages[0].page_number == 1
    assert "Annual financial" in loaded.pages[0].text
    assert loaded.pages[1].text == ""
    assert loaded.pages[1].insufficient_text
    assert loaded.metadata["title"] == "Synthetic annual report"
    assert loaded.metadata["author"] == "Test fixture"
    assert loaded.pages[0].blocks
    assert loaded.pages[0].page_width and loaded.pages[0].page_height


def test_loader_preserves_pdf_and_printed_page_numbers_separately() -> None:
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((40, 50), "Annual report body text")
    page.insert_text((290, 760), "- 17 -")
    payload = document.tobytes()
    document.close()

    loaded = load_pdf(payload)
    assert loaded.pages[0].page_number == 1
    assert loaded.pages[0].printed_page_number == "17"


def test_loader_rejects_corrupt_encrypted_and_oversized_inputs() -> None:
    with pytest.raises(PDFProcessingError, match="pdf_corrupt"):
        load_pdf(b"%PDF-not-a-valid-file")

    encrypted = pymupdf.open()
    encrypted.new_page()
    encrypted_bytes = encrypted.tobytes(
        encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="user"
    )
    encrypted.close()
    with pytest.raises(PDFProcessingError, match="pdf_encrypted"):
        load_pdf(encrypted_bytes)

    with pytest.raises(PDFProcessingError, match="pdf_too_large"):
        load_pdf(b"x" * 32, max_bytes=16)


def test_page_limit_is_enforced() -> None:
    document = pymupdf.open()
    document.new_page()
    document.new_page()
    payload = document.tobytes()
    document.close()
    with pytest.raises(PDFProcessingError, match="pdf_page_limit"):
        load_pdf(payload, max_pages=1)


def test_detection_uses_statement_headings_and_related_context() -> None:
    pages = [
        PageText(1, "Management discussion mentions revenue only.", 36, False, False),
        PageText(
            2, "Statement of Profit and Loss Revenue Expenses Profit", 43, False, False
        ),
        PageText(
            3,
            "Statement of Financial Position Assets Liabilities Equity",
            52,
            False,
            False,
        ),
        PageText(
            4,
            "Statement of Cash Flows Operating Activities Investing Activities Financing Activities",
            75,
            False,
            False,
        ),
    ]
    detections = detect_financial_statements(pages)
    assert {item.statement_type for item in detections} == {
        StatementType.INCOME_STATEMENT,
        StatementType.BALANCE_SHEET,
        StatementType.CASH_FLOW_STATEMENT,
    }
    assert all(item.confidence >= 0.8 for item in detections)


def test_candidate_classification_rejects_contents_and_auditor_references() -> None:
    from app.modules.pdf_processing.detection import (
        classify_candidate_pages,
        identify_candidate_pages,
    )

    pages = [
        PageText(
            1, "Table of Contents\nBalance Sheet ............ 152", 44, False, False
        ),
        PageText(
            2,
            "Independent Auditor's Report. We audited the Balance Sheet and financial statements; assets, liabilities, equity.",
            110,
            False,
            False,
        ),
        PageText(
            3,
            "Consolidated Balance Sheet\nAs at 31 March 2025\nTotal assets 100 90\nTotal liabilities 60 50\nTotal equity 40 40",
            120,
            False,
            False,
        ),
    ]
    candidates = identify_candidate_pages(pages)
    classifications = classify_candidate_pages(pages, candidates)
    assert classifications[0].page_type is PageType.TABLE_OF_CONTENTS
    assert classifications[1].page_type is PageType.AUDITOR_REPORT
    assert classifications[2].page_type is PageType.FINANCIAL_STATEMENT
    assert classifications[2].statement_type is StatementType.BALANCE_SHEET
    assert classifications[2].scope is StatementScope.CONSOLIDATED


def test_complete_statement_includes_continuation_without_heading_or_matching_width() -> (
    None
):
    pages = [
        PageText(
            1,
            "Standalone Statement of Financial Position\nAs at 31 March 2025\nTotal assets 100 90\nTotal liabilities 60 50\nTotal equity 40 40",
            120,
            False,
            False,
        ),
        PageText(
            2,
            "Property, plant and equipment 20 18\nCash and cash equivalents 80 72\nOther financial assets 30 28\nOther items 10 9",
            105,
            False,
            False,
        ),
        PageText(
            3,
            "Notes to the Financial Statements\nCash, receivables and other disclosures 50 40",
            80,
            False,
            False,
        ),
    ]
    _candidates, classifications, statements = analyze_pages(pages)
    assert len(statements) == 1
    assert statements[0].page_numbers == [1, 2]
    assert statements[0].start_page == 1 and statements[0].end_page == 2
    assert "inferred_continuation" in classifications[1].evidence
    assert classifications[2].page_type is PageType.NOTES


def test_standalone_and_consolidated_statements_remain_separate() -> None:
    pages = [
        PageText(
            1,
            "Standalone Balance Sheet\nAs at 31 March 2025\nAssets 100 90\nLiabilities 60 50\nEquity 40 40",
            100,
            False,
            False,
        ),
        PageText(2, "Management discussion and analysis", 36, False, False),
        PageText(
            3,
            "Consolidated Balance Sheet\nAs at 31 March 2025\nAssets 200 180\nLiabilities 120 100\nEquity 80 80",
            110,
            False,
            False,
        ),
    ]
    statements = detect_financial_statements(pages)
    assert len(statements) == 2
    assert {statement.scope for statement in statements} == {
        StatementScope.STANDALONE,
        StatementScope.CONSOLIDATED,
    }
    assert statements[0].statement_id != statements[1].statement_id


def test_native_table_extraction_preserves_pages_and_continuation() -> None:
    payload = financial_report_pdf()
    loaded = load_pdf(payload)
    from app.modules.pdf_processing.detection import detect_financial_statements

    detections = detect_financial_statements(loaded.pages)
    tables, warnings = extract_financial_tables(payload, loaded.pages, detections)
    assert {table.statement_type for table in tables} == {
        StatementType.INCOME_STATEMENT,
        StatementType.BALANCE_SHEET,
        StatementType.CASH_FLOW_STATEMENT,
    }
    income = [
        table
        for table in tables
        if table.statement_type is StatementType.INCOME_STATEMENT
    ]
    assert len(income) == 2
    assert income[0].table_ref == "p1-t1"
    assert income[1].continued_from == income[0].table_ref
    assert income[1].rows[0][0] == "Net income"
    assert not warnings


def test_table_continuation_with_changed_width_keeps_reference_but_not_guessed_headers() -> (
    None
):
    from app.modules.pdf_processing.tables import _make_table

    previous = FinancialTable(
        table_ref="p10-t1",
        page_number=10,
        statement_type=StatementType.BALANCE_SHEET,
        rows=[["Total assets", "100", "90"]],
        headers=["Particulars", "FY2025", "FY2024"],
        scope=StatementScope.STANDALONE,
        statement_id="balance_sheet:standalone:10",
    )
    continued = _make_table(
        ref="p11-t1",
        page_number=11,
        statement_type=StatementType.BALANCE_SHEET,
        raw_rows=[["Cash and equivalents", "20"], ["Receivables", "30"]],
        context="",
        method=ExtractionMethod.PDF_TEXT,
        confidence=None,
        previous=previous,
        scope=StatementScope.STANDALONE,
        statement_id="balance_sheet:standalone:10",
        printed_page_number="88",
    )
    assert continued is not None
    assert continued.continued_from == previous.table_ref
    assert continued.headers == ["label", "column_1"]
    assert "continuation_header_mapping_uncertain" in continued.warnings
    assert continued.printed_page_number == "88"


def test_table_continuation_with_repeated_period_headers_is_linked() -> None:
    from app.modules.pdf_processing.tables import _make_table

    previous = FinancialTable(
        table_ref="p10-t1",
        page_number=10,
        statement_type=StatementType.BALANCE_SHEET,
        rows=[["Total assets", "100", "90"]],
        headers=["Particulars", "FY2025", "FY2024"],
        scope=StatementScope.CONSOLIDATED,
        statement_id="balance_sheet:consolidated:10",
    )
    continued = _make_table(
        ref="p11-t1",
        page_number=11,
        statement_type=StatementType.BALANCE_SHEET,
        raw_rows=[
            ["Particulars", "FY2025", "FY2024"],
            ["Total liabilities", "60", "50"],
        ],
        context="",
        method=ExtractionMethod.PDF_TEXT,
        confidence=None,
        previous=previous,
        scope=StatementScope.CONSOLIDATED,
        statement_id="balance_sheet:consolidated:10",
        printed_page_number=None,
    )
    assert continued is not None
    assert continued.continued_from == previous.table_ref
    assert continued.rows == [["Total liabilities", "60", "50"]]


def test_cleaning_handles_negative_formats_periods_currency_and_missing_values() -> (
    None
):
    table = FinancialTable(
        table_ref="p2-t1",
        page_number=2,
        statement_type=StatementType.INCOME_STATEMENT,
        headers=["Particulars", "FY2025", "FY2024"],
        rows=[
            ["Revenue", "1,200", "1,100"],
            ["Operating expenses", "(600)", "—"],
            ["Net profit", "$500", "broken"],
        ],
        context="USD in thousands",
    )
    values, _warnings = normalize_financial_tables([table])
    revenue = next(
        value
        for value in values
        if value.metric_label == "Revenue" and value.reporting_period == "2025"
    )
    expense = next(
        value
        for value in values
        if value.metric_label == "Operating expenses"
        and value.reporting_period == "2025"
    )
    missing = next(
        value
        for value in values
        if value.metric_label == "Operating expenses"
        and value.reporting_period == "2024"
    )
    invalid = next(
        value
        for value in values
        if value.metric_label == "Net profit" and value.reporting_period == "2024"
    )
    assert revenue.value == Decimal(1200)
    assert (revenue.currency, revenue.unit_scale) == ("USD", "thousand")
    assert expense.value == Decimal(-600)
    assert expense.validation_status is ValidationStatus.WARNING
    assert (
        missing.value is None and missing.validation_status is ValidationStatus.MISSING
    )
    assert (
        invalid.value is None and invalid.validation_status is ValidationStatus.INVALID
    )
    assert parse_reporting_period("Year ended 31 March 2025") == "2025"
    assert parse_reporting_period("Q1 2025") == "Q1-2025"


def test_currency_symbols_are_not_guessed_when_ambiguous() -> None:
    table = FinancialTable(
        table_ref="p1-t1",
        page_number=1,
        statement_type=StatementType.INCOME_STATEMENT,
        headers=["Particulars", "FY2025"],
        rows=[["Revenue", "$1,000"]],
        context="Amounts shown in $ millions",
    )
    values, _ = normalize_financial_tables([table])
    assert values[0].currency is None
    assert values[0].currency_symbol == "$"
    assert "ambiguous_currency_symbol" in values[0].warnings


def test_mixed_currencies_and_scales_are_left_unassigned() -> None:
    table = FinancialTable(
        table_ref="p1-t1",
        page_number=1,
        statement_type=StatementType.INCOME_STATEMENT,
        headers=["Particulars", "FY2025"],
        rows=[["Revenue", "1,000"]],
        context="USD and INR in millions and crores",
    )
    values, _warnings = normalize_financial_tables([table])
    assert values[0].currency is None
    assert values[0].unit_scale is None
    assert "multiple_currencies_detected" in values[0].warnings
    assert "unit_scale_not_identified" in values[0].warnings
    assert values[0].validation_status is ValidationStatus.WARNING


def test_normalizes_european_decimal_comma_without_losing_currency_or_scale() -> None:
    table = FinancialTable(
        table_ref="p1-t1",
        page_number=1,
        statement_type=StatementType.INCOME_STATEMENT,
        headers=["Particulars", "FY2025"],
        rows=[["Revenue", "€ 1.234,56"]],
        context="EUR in millions",
    )
    values, _warnings = normalize_financial_tables([table])
    assert values[0].value == Decimal("1234.56")
    assert values[0].currency == "EUR"
    assert values[0].unit_scale == "million"


def test_numeric_units_keep_percent_and_decimal_comma_semantics() -> None:
    table = FinancialTable(
        table_ref="p1-t1",
        page_number=1,
        statement_type=StatementType.INCOME_STATEMENT,
        headers=["Particulars", "FY2025"],
        rows=[["Margin", "12,5%"], ["Ratio", "0,125"]],
        context="EUR",
    )
    values, _warnings = normalize_financial_tables([table])
    assert values[0].value == Decimal("12.5") and values[0].unit == "percent"
    assert values[1].value == Decimal("0.125")
    assert "decimal_comma_format" in values[1].warnings


def test_validation_flags_duplicates_and_balance_sheet_mismatch() -> None:
    def value(metric: str, amount: str, ref: str = "p3-t1") -> FinancialValue:
        return FinancialValue(
            statement_type=StatementType.BALANCE_SHEET,
            metric_label=metric.replace("_", " "),
            normalized_metric_id=metric,
            value=Decimal(amount),
            reporting_period="2025",
            period_label="FY2025",
            currency="USD",
            currency_symbol="$",
            unit_scale="thousand",
            source_page=3,
            source_table_ref=ref,
            extraction_method=ExtractionMethod.PDF_TEXT,
        )

    values = [
        value("total_assets", "1000"),
        value("total_liabilities", "600"),
        value("total_equity", "300"),
        FinancialValue(
            statement_type=StatementType.INCOME_STATEMENT,
            metric_label="Revenue",
            normalized_metric_id="revenue",
            value=Decimal(100),
            reporting_period="2025",
            period_label="FY2025",
            currency="USD",
            currency_symbol="$",
            unit_scale="thousand",
            source_page=1,
            source_table_ref="p1-t1",
            extraction_method=ExtractionMethod.PDF_TEXT,
        ),
        FinancialValue(
            statement_type=StatementType.INCOME_STATEMENT,
            metric_label="Revenue",
            normalized_metric_id="revenue",
            value=Decimal(100),
            reporting_period="2025",
            period_label="FY2025",
            currency="USD",
            currency_symbol="$",
            unit_scale="thousand",
            source_page=2,
            source_table_ref="p2-t1",
            extraction_method=ExtractionMethod.PDF_TEXT,
        ),
    ]
    warnings = validate_financial_values(values, [])
    assert any(item.code == "balance_sheet_equation_mismatch" for item in warnings)
    assert any(item.code == "duplicate_metric_period" for item in warnings)
    assert any("duplicate_metric_period" in item.warnings for item in values)


def test_validation_reconciles_values_across_tables_and_includes_sources() -> None:
    values = []
    for metric, amount, page, table_ref in (
        ("total_assets", "1000", 10, "p10-t1"),
        ("total_liabilities", "600", 11, "p11-t1"),
        ("total_equity", "350", 12, "p12-t1"),
    ):
        values.append(
            FinancialValue(
                statement_type=StatementType.BALANCE_SHEET,
                metric_label=metric.replace("_", " "),
                normalized_metric_id=metric,
                value=Decimal(amount),
                reporting_period="2025",
                period_label="FY2025",
                currency="INR",
                currency_symbol="₹",
                unit_scale="crore",
                source_page=page,
                source_table_ref=table_ref,
                extraction_method=ExtractionMethod.PDF_TEXT,
                statement_id="balance_sheet:standalone:10",
                scope=StatementScope.STANDALONE,
            )
        )
    warnings = validate_financial_values(values, [])
    mismatch = next(
        item for item in warnings if item.code == "balance_sheet_equation_mismatch"
    )
    assert len(mismatch.source_references) == 3
    assert {item["table_ref"] for item in mismatch.source_references} == {
        "p10-t1",
        "p11-t1",
        "p12-t1",
    }


def test_ocr_fallback_only_runs_for_low_text_image_pages_and_keeps_provenance() -> None:
    payload = mixed_text_and_scan_pdf()
    calls: list[int] = []

    def fake_ocr(_pdf: bytes, page_number: int) -> OCRPageResult:
        calls.append(page_number)
        return OCRPageResult(
            page_number=page_number,
            text="Statement of Profit and Loss Revenue 1,200 Net income 150",
            lines=["Statement of Profit and Loss", "Revenue 1,200", "Net income 150"],
            rows=[
                ["Particulars", "FY2025", "FY2024"],
                ["Revenue", "1,200", "1,100"],
                ["Net income", "150", "125"],
            ],
            confidence=87.0,
        )

    result = process_pdf(payload, ocr_runner=fake_ocr)
    assert calls == [2]
    assert result.page_texts[1].ocr_text.startswith("Statement of Profit")
    assert any(
        table.extraction_method is ExtractionMethod.OCR for table in result.tables
    )
    ocr_values = [
        value
        for value in result.values
        if value.extraction_method is ExtractionMethod.OCR
    ]
    assert ocr_values and all(value.confidence == 87.0 for value in ocr_values)
    assert "Annual report narrative" not in str(result.to_dict())


def test_ocr_word_grouping_preserves_columns_and_confidence() -> None:
    data = {
        "text": ["Revenue", "1,200", "1,100"],
        "conf": ["90", "88", "85"],
        "left": [20, 300, 450],
        "top": [10, 10, 10],
        "height": [18, 18, 18],
        "block_num": [1, 1, 1],
        "par_num": [1, 1, 1],
        "line_num": [1, 1, 1],
    }
    lines, rows, confidences = _group_ocr_data(data)
    assert lines == ["Revenue 1,200 1,100"]
    assert rows == [["Revenue", "1,200", "1,100"]]
    assert sum(confidences) / len(confidences) == pytest.approx(87.67, abs=0.01)


def test_ocr_failure_becomes_a_safe_warning_without_leaking_error_text() -> None:
    def fail_ocr(_pdf: bytes, page_number: int) -> OCRPageResult:
        raise PDFProcessingError("ocr_unavailable", "sensitive low-level failure")

    result = process_pdf(mixed_text_and_scan_pdf(), ocr_runner=fail_ocr)
    warning = next(item for item in result.warnings if item.code == "ocr_unavailable")
    assert warning.severity == "error"
    assert warning.message == "Tesseract OCR is not installed or not on PATH."
    assert "sensitive low-level failure" not in str(result.to_dict())


@pytest.mark.skipif(
    not _tesseract_available(),
    reason="Tesseract executable is not installed or configured",
)
def test_real_tesseract_ocr_reads_a_scanned_page() -> None:
    result = process_pdf(scanned_report_pdf())
    assert result.page_texts[0].ocr_attempted
    expected = {
        ("revenue", "2025"): Decimal(1200), ("revenue", "2024"): Decimal(1100),
        ("net_income", "2025"): Decimal(150), ("net_income", "2024"): Decimal(125),
    }
    assert {(v.normalized_metric_id, v.reporting_period): v.value for v in result.values} == expected
    assert all(v.currency == "INR" and v.unit_scale == "crore" for v in result.values)


@pytest.mark.skipif(not _tesseract_available(), reason="Tesseract executable is unavailable")
def test_real_hybrid_uses_native_and_ocr_financial_tables() -> None:
    with (
        pymupdf.open(stream=financial_report_pdf(), filetype="pdf") as native,
        pymupdf.open(stream=scanned_balance_sheet_pdf(), filetype="pdf") as scan,
    ):
        native.insert_pdf(scan)
        result = process_pdf(native.tobytes())
    assert [page.page_number for page in result.page_texts if page.ocr_attempted] == [5]
    assert any(value.extraction_method is ExtractionMethod.PDF_TEXT and value.value is not None
               for value in result.values if value.source_page == 1)
    assert any(value.extraction_method is ExtractionMethod.OCR and value.value == Decimal("1200.50")
               for value in result.values if value.source_page == 5)


@pytest.mark.skipif(not _tesseract_available(), reason="Tesseract executable is unavailable")
@pytest.mark.parametrize("native_heading", [False, True])
def test_real_ocr_balance_sheet_with_blanks_zero_and_decimals(native_heading) -> None:
    result = process_pdf(scanned_balance_sheet_pdf(native_heading=native_heading))
    assert result.page_texts[0].ocr_attempted
    if native_heading:
        assert not result.page_texts[0].insufficient_text
    expected = {
        "total_assets": ("1200.50", "1000.25"),
        "total_liabilities": ("1300.75", "600.25"),
        "total_equity": ("-100.25", "400.00"),
        "current_assets": ("320.50", "300.25"),
        "current_liabilities": ("400.00", "375.00"),
        "inventory": (None, "0"),
        "cash_and_cash_equivalents": ("50.00", "48.00"),
    }
    actual = {(v.normalized_metric_id, v.reporting_period): v for v in result.values}
    assert len(actual) == 14
    for metric, values in expected.items():
        for period, amount in zip(("2025", "2024"), values, strict=True):
            item = actual[metric, period]
            assert item.value == (None if amount is None else Decimal(amount))
            assert (item.currency, item.unit_scale) == ("USD", "thousand")
            assert item.scope is StatementScope.STANDALONE
            assert item.extraction_method is ExtractionMethod.OCR
            assert item.source_page == 1 and item.source_table_ref == "p1-ocr-t1"
            if amount is not None:
                assert item.confidence is not None and 0 <= item.confidence <= 100
            else:
                assert item.validation_status is ValidationStatus.MISSING
    assert not any(w.code == "balance_sheet_equation_mismatch" for w in result.warnings)


@pytest.mark.skipif(not _tesseract_available(), reason="Tesseract executable is unavailable")
def test_real_ocr_poor_scan_does_not_invent_values() -> None:
    result = process_pdf(scanned_balance_sheet_pdf(poor_quality=True))
    assert result.page_texts[0].ocr_attempted
    assert not any(v.normalized_metric_id and v.value is not None for v in result.values)


@pytest.mark.skipif(not _tesseract_available(), reason="Tesseract executable is unavailable")
def test_real_ocr_balance_sheet_mismatch_retains_and_flags_source_values() -> None:
    result = process_pdf(scanned_balance_sheet_pdf(unreconciled=True))
    affected = [
        value for value in result.values
        if "balance_sheet_equation_mismatch" in value.warnings
    ]
    assert {v.normalized_metric_id for v in affected} == {"total_assets", "total_equity", "total_liabilities"}
    assert all(v.reporting_period == "2025" and v.source_page == 1 for v in affected)
    assert next(v.value for v in affected if v.normalized_metric_id == "total_assets") == Decimal("1500.50")


def test_ocr_geometry_keeps_blank_column_and_ignores_note_reference() -> None:
    data = {
        "text": ["FY2025", "FY2024", "Revenue", "2", "1,100"],
        "conf": [95, 96, 93, 90, 52],
        "left": [300, 450, 20, 250, 450],
        "top": [10, 10, 65, 64, 65],
        "height": [18] * 5,
        "width": [48, 48, 68, 10, 55],
    }
    _, rows, _, confidences = _layout_ocr_data(data)
    assert rows == [["Particulars", "FY2025", "FY2024"], ["Revenue", None, "1,100"]]
    assert confidences[1] == [93, None, 52]


@pytest.mark.parametrize("failure, code", [
    (RuntimeError("Tesseract process timeout"), "ocr_timeout"),
    (RuntimeError("private executable path"), "ocr_failed"),
])
def test_ocr_runtime_errors_are_classified(monkeypatch, failure, code) -> None:
    import pytesseract

    def fail(*args, **kwargs):
        assert kwargs["lang"] == "eng"
        assert kwargs["timeout"] == get_settings().pdf_ocr_timeout_seconds
        raise failure

    monkeypatch.setattr(pytesseract, "image_to_data", fail)
    with pytest.raises(PDFProcessingError, match=code):
        run_ocr(scanned_report_pdf(), 1)


def test_ocr_rejects_excessive_page_dimensions() -> None:
    with pymupdf.open() as pdf:
        pdf.new_page(width=4000, height=200)
        payload = pdf.tobytes()
    with pytest.raises(PDFProcessingError, match="ocr_page_too_large"):
        run_ocr(payload, 1)


def test_stored_scan_with_missing_executable_fails_safely(db_session, monkeypatch) -> None:
    import pytesseract

    owner = uuid4()
    db_session.execute(supabase_auth_users.insert().values(id=owner))
    report = Report(
        owner=Profile(id=owner), company_name="Scan", original_filename="scan.pdf",
        reporting_period="2025", storage_path="owner/scan.pdf", file_size=1000,
    )
    db_session.add(report)
    db_session.commit()

    def unavailable(*args, **kwargs):
        raise pytesseract.TesseractNotFoundError()

    monkeypatch.setattr(pytesseract, "image_to_data", unavailable)
    with pytest.raises(PDFProcessingError, match="report_ocr_failed"):
        process_report(report.id, db_session, authorized_user_id=owner,
                       report_storage=MemoryStorage(scanned_report_pdf()))


def test_process_report_downloads_only_path_from_active_report_row(db_session) -> None:
    user_id = uuid4()
    db_session.execute(supabase_auth_users.insert().values(id=user_id))
    db_session.add(Profile(id=user_id))
    report = Report(
        user_id=user_id,
        company_name="Synthetic Company",
        original_filename="annual-report.pdf",
        reporting_period="FY2025",
        storage_path=f"{user_id}/server-generated/report.pdf",
        file_size=len(financial_report_pdf()),
        file_type="application/pdf",
        status=ReportStatus.UPLOADED,
    )
    db_session.add(report)
    db_session.commit()
    report_id, storage_path = report.id, report.storage_path

    class TransactionCheckingStorage(MemoryStorage):
        def download(self, path):
            assert not db_session.in_transaction()
            return super().download(path)

    storage_client = TransactionCheckingStorage(financial_report_pdf())

    result = process_report(
        report_id,
        db_session,
        authorized_user_id=user_id,
        report_storage=storage_client,
        ocr_runner=lambda _p, n: OCRPageResult(n, "", [], [], None),
    )
    assert result.source_report_id == str(report_id)
    assert storage_client.paths == [storage_path]
    assert any(value.normalized_metric_id == "total_assets" for value in result.values)
    assert db_session.get(Report, report_id).status is ReportStatus.UPLOADED


def test_process_report_rejects_missing_or_soft_deleted_report(db_session) -> None:
    user_id = uuid4()
    with pytest.raises(PDFProcessingError, match="report_not_found"):
        process_report(
            uuid4(),
            db_session,
            authorized_user_id=user_id,
            report_storage=MemoryStorage(b""),
        )

    user_id = uuid4()
    db_session.execute(supabase_auth_users.insert().values(id=user_id))
    db_session.add(Profile(id=user_id))
    deleted_report = Report(
        user_id=user_id,
        company_name="Deleted Company",
        original_filename="annual-report.pdf",
        reporting_period="FY2025",
        storage_path=f"{user_id}/deleted/file.pdf",
        file_size=100,
        file_type="application/pdf",
        status=ReportStatus.UPLOADED,
        deleted_at=datetime.now(UTC),
    )
    db_session.add(deleted_report)
    db_session.commit()
    storage_client = MemoryStorage(b"")
    with pytest.raises(PDFProcessingError, match="report_not_found"):
        process_report(
            deleted_report.id,
            db_session,
            authorized_user_id=user_id,
            report_storage=storage_client,
        )
    assert storage_client.paths == []


def test_process_report_requires_owner_identity(db_session) -> None:
    owner_id = uuid4()
    db_session.execute(supabase_auth_users.insert().values(id=owner_id))
    db_session.add(Profile(id=owner_id))
    report = Report(
        user_id=owner_id,
        company_name="Synthetic Company",
        original_filename="annual-report.pdf",
        reporting_period="FY2025",
        storage_path=f"{owner_id}/report/file.pdf",
        file_size=100,
        file_type="application/pdf",
        status=ReportStatus.UPLOADED,
    )
    db_session.add(report)
    db_session.commit()
    storage_client = MemoryStorage(b"must not be retrieved")

    with pytest.raises(PDFProcessingError, match="report_not_found"):
        process_report(
            report.id,
            db_session,
            authorized_user_id=uuid4(),
            report_storage=storage_client,
        )
    assert storage_client.paths == []


def test_local_cli_prints_structured_json_without_raw_page_text(
    tmp_path, monkeypatch, capsys
) -> None:
    pdf_path = tmp_path / "synthetic-annual-report.pdf"
    pdf_path.write_bytes(financial_report_pdf())
    monkeypatch.setattr(sys, "argv", ["pdf-processing", str(pdf_path)])

    assert run_pdf_cli() == 0
    output = capsys.readouterr().out
    assert '"statement_type": "income_statement"' in output
    assert '"normalized_metric_id": "revenue"' in output
    assert "Statement of Profit and Loss" not in output
