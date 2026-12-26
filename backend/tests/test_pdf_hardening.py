from decimal import Decimal

import pymupdf

from app.modules.pdf_processing import ocr
from app.modules.pdf_processing.models import OCRPageResult
from app.modules.pdf_processing.normalization import (
    normalize_metric_label,
    parse_financial_number,
)
from app.modules.pdf_processing.pipeline import process_pdf
from tests.pdf_samples import (
    draw_table,
    financial_report_pdf,
    scanned_balance_sheet_pdf,
)


def _result(rows, confidence=90):
    text = "\n".join(" ".join(cell for cell in row if cell) for row in rows)
    return OCRPageResult(1, text, text.splitlines(), rows, confidence,
                         [[confidence if cell else None for cell in row] for row in rows])


def test_hidden_text_cannot_prevent_ocr_of_financial_page():
    scan = scanned_balance_sheet_pdf()
    with pymupdf.open(stream=scan, filetype="pdf") as doc:
        doc[0].insert_text((22, 50), "AZ|eq  99,,76 ; ZA}XY WY{AZ " * 8,
                           fontsize=8, render_mode=3)
        data = doc.tobytes(deflate=True)
    extracted = _result([
        ["Standalone Balance Sheet", None, None],
        ["USD in thousands", None, None],
        ["Particulars", "FY2025", "FY2024"],
        ["Total assets", "1,200.50", "1,000.25"],
        ["Total liabilities", "1,300.75", "600.25"],
        ["Total equity", "(100.25)", "400.00"],
        ["Inventory", None, "0"],
    ])
    result = process_pdf(data, ocr_runner=lambda *_: extracted)
    page, = result.page_texts
    assert page.native_quality["hidden_text_fraction"] == 1
    assert page.ocr_reason == "unreliable_hidden_text" and page.selected_method == "ocr"
    inventory = {v.reporting_period: v.value for v in result.values
                 if v.normalized_metric_id == "inventory"}
    assert inventory == {"2025": None, "2024": Decimal(0)}
    assert {v.source_page for v in result.values} == {1}


def test_annual_qualifiers_and_mixed_period_results_are_blocked():
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((45, 42), "Financial results for the quarter and year ended March 31, 2025")
        page.insert_text((45, 68), "Consolidated Statement of Profit and Loss")
        page.insert_text((45, 85), "INR in crores")
        draw_table(page, [
            ["Particulars", "March 31, 2025", "March 31, 2024"],
            ["Basis", "Reported", "Restated"],
            ["Revenue", "1200", "1000"],
            ["Total expenses", "500", "450"],
            ["Net income", "250", "150"],
        ])
        result = process_pdf(doc.tobytes())
    assert result.document_type == "mixed_period_financial_results"
    assert result.status == "unsupported"
    assert result.tables and all("ambiguous_reporting_headers" in t.warnings for t in result.tables)
    assert all(v.reporting_period is None for v in result.values)


def test_reliable_native_financial_pages_do_not_run_ocr():
    def unexpected_ocr(*args):
        raise AssertionError("OCR was invoked on a native statement")

    result = process_pdf(financial_report_pdf(), ocr_runner=unexpected_ocr)
    assert all(not p.ocr_attempted for p in result.page_texts)
    assert {p.selected_method for p in result.page_texts} == {"pdf_text"}


def test_adaptive_ocr_uses_a_shared_timeout_and_selects_better_alignment(monkeypatch):
    weak = _result([["Revenue", "2025"]])
    strong = _result([
        ["Particulars", "FY2025", "FY2024"],
        ["Revenue", "1,200.25", "1,001.03"],
        ["Net income", "(15.25)", "0"],
    ])
    calls = []

    def attempt(*args, **options):
        calls.append(options)
        return strong if options["enhance"] else weak

    monkeypatch.setattr(ocr, "_run_attempt", attempt)
    assert ocr.run_ocr(b"", 1) is strong
    assert [item["dpi"] for item in calls] == [200, 300]
    assert 0 < calls[1]["timeout"] <= calls[0]["timeout"]
    assert [item["selected"] for item in strong.attempts] == [False, True]
    calls.clear()
    assert ocr.run_ocr(b"", 1, allow_retry=False) is weak
    assert len(calls) == 1


def test_financial_amounts_and_distinct_cash_flow_subtotals():
    assert parse_financial_number("(1,20,000.25)")[0] == Decimal("-120000.25")
    assert parse_financial_number("-1,200.25")[0] == Decimal("-1200.25")
    assert parse_financial_number("1.200,25")[0] == Decimal("1200.25")
    assert parse_financial_number("1,,200.25")[0] is None
    assert normalize_metric_label("Net cash flows generated from operating activities - [A]") == "net_cash_from_operations"
    assert normalize_metric_label("Cash generated from operations") is None
    assert normalize_metric_label("Total assets (A+B)") == "total_assets"
