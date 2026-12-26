"""Conservative page, table and document checks for the extraction pipeline."""

import re

from app.config import get_settings
from app.modules.pdf_processing.models import FinancialTable, PageText, PageType
from app.modules.pdf_processing.normalization import (
    normalize_metric_label,
    parse_financial_number,
    parse_reporting_period,
)

_MIXED_PERIODS = re.compile(
    r"\b(?:quarter|three months)\s+(?:and|&)\s+(?:financial\s+)?year\b"
    r"|\bquarter(?:ly)?\s+(?:ended|results)\b.{0,150}\byear\s+ended\b",
    re.IGNORECASE | re.DOTALL,
)
_NON_ANNUAL_HEADER = re.compile(r"\b(?:quarter(?:ly)?|three months|six months|nine months|Q[1-4]|restated|demerger)\b", re.IGNORECASE)
_PERIOD_ONLY = re.compile(
    r"(?:(?:FY\s*)?20\d{2}(?:\s*[-/]\s*(?:20)?\d{2})?"
    r"|(?:(?:as at|as of|year ended|for the year ended)\s+)?"
    r"(?:\d{1,2}(?:st|nd|rd|th)?\s*[ -]\s*[A-Za-z]{3,9}|[A-Za-z]{3,9}\s+\d{1,2},?)\s*[,.-]?\s*20\d{2})",
    re.IGNORECASE,
)
_DAMAGED = re.compile(r"\ufffd|\(cid:\d+\)|[\w][|{}\\][\w]|[\[\]}]{2,}", re.IGNORECASE)
_FINANCIAL = re.compile(r"\b(?:assets?|liabilities|equity|revenue|profit|cash flow|receivables|expenses|tax)\b", re.IGNORECASE)
_NUMBER = re.compile(r"(?<![\w.,])\(?[-−]?\d[\d,.]*\)?(?![\w.,])")


def annual_header(text: str | None) -> str | None:
    if not text:
        return None
    clean = " ".join(text.split()).strip("| ")
    clean = re.sub(r"\by\s+ear\b", "year", clean, flags=re.IGNORECASE)
    if not _PERIOD_ONLY.fullmatch(clean):
        return None
    period = parse_reporting_period(clean)
    return period[-4:] if period and period.startswith("FY") else period


def unsafe_header(text: str | None) -> bool:
    return bool(_NON_ANNUAL_HEADER.search(text or ""))


def comparative_qualifier(text: str | None) -> bool:
    return bool(re.search(r"\brestated\b", text or "", re.IGNORECASE))


def mapped_cells(table: FinancialTable, *, require_ocr_confidence: bool = False) -> int:
    if "ambiguous_reporting_headers" in table.warnings:
        return 0
    periods = table.column_periods
    return sum(
        period is not None and parse_financial_number(cell)[0] is not None
        and (not require_ocr_confidence or (
            row_index < len(table.cell_confidences)
            and column_index < len(table.cell_confidences[row_index])
            and (table.cell_confidences[row_index][column_index] or 0) >= 60
        ))
        for row_index, row in enumerate(table.rows) if row and row[0] and normalize_metric_label(row[0])
        for column_index, (period, cell) in enumerate(zip(periods[1:], row[1:]), 1)
    )


def native_assessment(page: PageText, tables: list[FinancialTable]) -> dict:
    settings = get_settings()
    area = (page.page_width or 0) * (page.page_height or 0)
    coverage = max((max(0, min(x1, page.page_width or 0) - max(0, x0))
                    * max(0, min(y1, page.page_height or 0) - max(0, y0)) / area
                    for block in page.blocks if block.block_type == "image" and area
                    for x0, y0, x1, y1 in [block.bbox]), default=0.0)
    nums = [m.group().rstrip(".,") for m in _NUMBER.finditer(page.text)]
    invalid = sum(parse_financial_number(num)[0] is None for num in nums)
    cells = sum(mapped_cells(table) for table in tables)
    damaged = len(_DAMAGED.findall(page.text))
    financial_terms = len({m.group().lower() for m in _FINANCIAL.finditer(page.text)})
    problems = []
    if page.insufficient_text:
        problems.append("insufficient_native_text")
    if damaged:
        problems.append("corrupted_text_tokens")
    if invalid:
        problems.append("malformed_numbers")
    if tables and not cells:
        problems.append("native_table_without_mapped_year_values")
    hidden = page.hidden_text_fraction >= settings.pdf_ocr_hidden_text_fraction
    if hidden and (damaged or invalid or not cells):
        problems.append("unreliable_hidden_text")
    if coverage >= settings.pdf_ocr_image_coverage and not cells:
        problems.append("image_without_validated_native_table")
    return {
        "image_coverage": round(coverage, 3),
        "native_characters": page.character_count,
        "hidden_text_fraction": round(page.hidden_text_fraction, 3),
        "text_damage_count": damaged,
        "financial_terms": financial_terms,
        "invalid_numeric_tokens": invalid,
        "mapped_annual_cells": cells,
        "problems": problems,
        "reliable_table": cells >= 2 and not (hidden and (damaged or invalid)),
    }


def classify_document(pages: list[PageText], statements, classifications) -> tuple[str, str]:
    settings = get_settings()
    has_scanned = any(page.ocr_reason and page.native_quality.get("image_coverage", 0) >= settings.pdf_ocr_image_coverage
                      for page in pages)
    has_native = any(page.text and not page.insufficient_text and page.ocr_reason != "unreliable_hidden_text"
                     for page in pages)
    document_format = "hybrid" if has_native and has_scanned else "scanned" if has_scanned else "digital"
    intro = "\n".join(page.analysis_text[:4000] for page in pages[:5])
    if any(
        re.search(r"\bfinancial results\b", page.analysis_text[:4000], re.IGNORECASE)
        and (_MIXED_PERIODS.search(page.analysis_text[:4000]) or (
            re.search(r"\bquarter\s+ended\b", page.analysis_text[:4000], re.IGNORECASE)
            and re.search(r"\b(?:year\s+ended|annual|restated)\b", page.analysis_text[:4000], re.IGNORECASE)
        ))
        for page in pages[:5]
    ):
        return "mixed_period_financial_results", document_format
    annual_title = bool(re.search(r"\b(?:integrated |statutory )?annual report\b", intro, re.IGNORECASE))
    sections = any(c.page_type in {PageType.AUDITOR_REPORT, PageType.TABLE_OF_CONTENTS} for c in classifications)
    if annual_title and (statements or sections):
        return "annual_report", document_format
    if statements:
        return "annual_financial_statements", document_format
    return "unsupported", document_format
