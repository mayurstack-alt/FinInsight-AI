"""Financial-table extraction from detected pages using pdfplumber."""

from __future__ import annotations

import io
import logging
import re

import pdfplumber

from app.modules.pdf_processing.models import (
    ExtractionMethod,
    FinancialTable,
    OCRPageResult,
    PageText,
    ProcessingWarning,
    StatementDetection,
    StatementScope,
    StatementType,
)

logger = logging.getLogger(__name__)

_PERIOD_HINT = re.compile(
    r"\b(?:FY\s*)?20\d{2}\b|\b(?:year|period) ended\b|\b(?:as at|as of)\b",
    flags=re.IGNORECASE,
)
_HEADER_HINTS = {
    "particulars",
    "description",
    "account",
    "accounts",
    "line item",
    "financials",
}
_NUMBER_HINT = re.compile(
    r"(?:\(?\s*[-−]?\s*[$₹€£]?\s*\d[\d,]*(?:\.\d+)?\s*\)?%?|[—–-])"
)


def _clean_rows(raw_table: list[list[str | None]]) -> list[list[str | None]]:
    rows: list[list[str | None]] = []
    for raw_row in raw_table:
        row = [
            str(cell).replace("\n", " ").strip()
            if cell is not None and str(cell).strip()
            else None
            for cell in raw_row
        ]
        if not any(cell for cell in row):
            continue

        # Handle vertically wrapped table cells (e.g. value split onto next line with empty cell 0)
        if rows and row[0] is None:
            prev = rows[-1]
            can_fill = any(
                row[i] is not None and prev[i] is None
                for i in range(min(len(row), len(prev)))
            )
            only_in_blanks = all(
                prev[i] is None
                for i in range(min(len(row), len(prev)))
                if row[i] is not None
            )
            if can_fill and only_in_blanks:
                for i in range(min(len(row), len(prev))):
                    if row[i] is not None and prev[i] is None:
                        prev[i] = row[i]
                continue

        rows.append(row)
    return rows


def _looks_like_header(row: list[str | None]) -> bool:
    text = " ".join(cell or "" for cell in row)
    lower = text.casefold()
    return bool(_PERIOD_HINT.search(text)) or any(
        hint in lower for hint in _HEADER_HINTS
    )


def _quality(rows: list[list[str | None]]) -> bool:
    width = max((len(row) for row in rows), default=0)
    if len(rows) < 2 or width < 2:
        return False
    return any(
        _NUMBER_HINT.search(cell or "") or _PERIOD_HINT.search(cell or "")
        for row in rows
        for cell in row[1:]
    )


def _make_table(
    *,
    ref: str,
    page_number: int,
    statement_type: StatementType,
    raw_rows: list[list[str | None]],
    context: str,
    method: ExtractionMethod,
    confidence: float | None,
    previous: FinancialTable | None,
    scope: StatementScope,
    statement_id: str | None,
    printed_page_number: str | None,
) -> FinancialTable | None:
    rows = _clean_rows(raw_rows)
    if not _quality(rows):
        return None

    warnings: list[str] = []
    header_index = next(
        (i for i, row in enumerate(rows[:3]) if _looks_like_header(row)), None
    )
    continued_from = None
    if header_index is not None:
        headers = rows[header_index]
        data_rows = rows[header_index + 1 :]
        if (
            previous is not None
            and previous.page_number == page_number - 1
            and previous.statement_type is statement_type
            and previous.scope is scope
            and previous.statement_id == statement_id
            and any(_PERIOD_HINT.search(cell or "") for cell in headers)
            and any(_PERIOD_HINT.search(cell or "") for cell in previous.headers)
        ):
            continued_from = previous.table_ref
    elif (
        previous is not None
        and previous.page_number == page_number - 1
        and previous.statement_type is statement_type
        and previous.scope is scope
        and previous.statement_id == statement_id
        and any(_PERIOD_HINT.search(cell or "") for cell in previous.headers)
    ):
        continued_from = previous.table_ref
        if max(map(len, rows), default=0) == len(previous.headers):
            headers = previous.headers
        else:
            width = max(map(len, rows), default=0)
            headers = ["label"] + [f"column_{index}" for index in range(1, width)]
            warnings.append("continuation_header_mapping_uncertain")
        data_rows = rows
    else:
        width = max(map(len, rows), default=0)
        headers = ["label"] + [f"column_{index}" for index in range(1, width)]
        data_rows = rows

    if not data_rows:
        return None
    original_row_widths = [len(row) for row in data_rows]
    inconsistent_width = any(
        row_width != len(headers) for row_width in original_row_widths
    )
    width = max(len(headers), max(original_row_widths, default=0))
    headers = headers + [f"column_{index}" for index in range(len(headers), width)]
    padded_rows = [row + [None] * (width - len(row)) for row in data_rows]
    if inconsistent_width or len(set(original_row_widths)) > 1:
        warnings.append("inconsistent_column_count")
    column_periods: list[str | None] = []
    for header in headers:
        match = _PERIOD_HINT.search(header or "")
        column_periods.append(match.group(0) if match else None)
    if any(value is None for value in column_periods[1:]):
        warnings.append("period_columns_unmapped")
    return FinancialTable(
        table_ref=ref,
        page_number=page_number,
        statement_type=statement_type,
        rows=padded_rows,
        headers=headers,
        context=context[:3000],
        extraction_method=method,
        confidence=confidence,
        continued_from=continued_from,
        warnings=warnings,
        scope=scope,
        statement_id=statement_id,
        printed_page_number=printed_page_number,
        column_periods=column_periods,
    )


def extract_financial_tables(
    pdf_bytes: bytes,
    pages: list[PageText],
    statements: list[StatementDetection],
    ocr_results: dict[int, OCRPageResult] | None = None,
) -> tuple[list[FinancialTable], list[ProcessingWarning]]:
    """Extract statement tables, retrying with text-based table settings when needed."""
    page_types: dict[int, tuple[StatementType, StatementScope, str | None]] = {}
    for detection in statements:
        for page_number in detection.page_numbers:
            page_types.setdefault(
                page_number,
                (detection.statement_type, detection.scope, detection.statement_id),
            )
    page_lookup = {page.page_number: page for page in pages}
    ocr_results = ocr_results or {}
    tables: list[FinancialTable] = []
    warnings: list[ProcessingWarning] = []
    latest_by_statement: dict[
        tuple[StatementType, StatementScope, str | None], FinancialTable
    ] = {}

    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            for page_number in sorted(page_types):
                if page_number < 1 or page_number > len(pdf.pages):
                    continue
                page = pdf.pages[page_number - 1]
                statement_type, scope, statement_id = page_types[page_number]
                context = "\n".join(
                    part
                    for part in (
                        page_lookup[page_number].analysis_text
                        if page_number in page_lookup
                        else "",
                        page.extract_text() or "",
                    )
                    if part
                )
                candidates: list[list[list[str | None]]] = []
                strategies = (
                    None,
                    {"vertical_strategy": "lines", "horizontal_strategy": "lines"},
                    {
                        "vertical_strategy": "text",
                        "horizontal_strategy": "text",
                        "text_x_tolerance": 3,
                        "text_y_tolerance": 3,
                    },
                )
                for strategy in strategies:
                    try:
                        extracted = (
                            page.extract_tables(table_settings=strategy)
                            if strategy
                            else page.extract_tables()
                        )
                    except Exception as exc:  # noqa: BLE001 - parser errors vary across PDF layouts.
                        logger.debug(
                            "PDF table strategy failed",
                            extra={"error_type": type(exc).__name__},
                        )
                        continue
                    for raw_rows in extracted or []:
                        cleaned = _clean_rows(raw_rows)
                        if _quality(cleaned):
                            candidates.append(raw_rows)
                    if candidates:
                        break

                statement_key = (statement_type, scope, statement_id)
                previous = latest_by_statement.get(statement_key)
                page_tables: list[FinancialTable] = []
                for index, raw_rows in enumerate(candidates, start=1):
                    candidate = _make_table(
                        ref=f"p{page_number}-t{index}",
                        page_number=page_number,
                        statement_type=statement_type,
                        raw_rows=raw_rows,
                        context=context,
                        method=ExtractionMethod.PDF_TEXT,
                        confidence=None,
                        previous=previous if not page_tables else page_tables[-1],
                        scope=scope,
                        statement_id=statement_id,
                        printed_page_number=page_lookup.get(
                            page_number
                        ).printed_page_number
                        if page_number in page_lookup
                        else None,
                    )
                    if candidate is not None:
                        page_tables.append(candidate)

                if not page_tables and page_number in ocr_results:
                    ocr = ocr_results[page_number]
                    candidate = _make_table(
                        ref=f"p{page_number}-ocr-t1",
                        page_number=page_number,
                        statement_type=statement_type,
                        raw_rows=ocr.rows,
                        context=context,
                        method=ExtractionMethod.OCR,
                        confidence=ocr.confidence,
                        previous=previous,
                        scope=scope,
                        statement_id=statement_id,
                        printed_page_number=page_lookup.get(
                            page_number
                        ).printed_page_number
                        if page_number in page_lookup
                        else None,
                    )
                    if candidate is not None:
                        page_tables.append(candidate)

                for table in page_tables:
                    tables.append(table)
                    latest_by_statement[statement_key] = table
                    if table.warnings:
                        has_alignment_issue = (
                            "inconsistent_column_count" in table.warnings
                        )
                        warnings.append(
                            ProcessingWarning(
                                code="inconsistent_table_columns"
                                if has_alignment_issue
                                else "table_extraction_uncertain",
                                message=(
                                    "Table rows have inconsistent column counts."
                                    if has_alignment_issue
                                    else "Table continuation or reporting-period column mapping is uncertain."
                                ),
                                page_number=page_number,
                                table_ref=table.table_ref,
                                source_references=[
                                    {
                                        "page_number": page_number,
                                        "table_ref": table.table_ref,
                                    }
                                ],
                            )
                        )
                if not page_tables:
                    warnings.append(
                        ProcessingWarning(
                            code="no_financial_table_found",
                            message="No tabular data could be reliably extracted from this statement page.",
                            page_number=page_number,
                        )
                    )
    except Exception as exc:  # noqa: BLE001 - return a safe stage warning for malformed PDFs.
        logger.error(
            "Financial table extraction failed",
            extra={"error_type": type(exc).__name__},
        )
        warnings.append(
            ProcessingWarning(
                code="table_extraction_failed",
                message="Financial tables could not be extracted from the PDF.",
                severity="error",
            )
        )
    return tables, warnings
