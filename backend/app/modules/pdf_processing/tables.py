"""Financial-table extraction from detected pages using pdfplumber."""

from __future__ import annotations

import io
import logging
import re
from bisect import bisect_left
from itertools import groupby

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
from app.modules.pdf_processing.normalization import normalize_metric_label
from app.modules.pdf_processing.quality import (
    annual_header,
    comparative_qualifier,
    mapped_cells,
    unsafe_header,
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
_NOTE_HEADER = re.compile(r"n\s*otes?(?:\s*(?:no\.?|ref\.?))?", re.IGNORECASE)
_YEAR_WORD = re.compile(r"(?:FY)?20\d{2}", re.IGNORECASE)
_RUPEE_GLYPH = re.compile(r"\bindian rupees?\s*\(([A-Z])\)", re.IGNORECASE)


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


def _header_span(rows: list[list[str | None]]) -> tuple[int, list[str | None]] | None:
    """Find annual dates by column, joining at most two adjacent header fragments."""
    for index, row in enumerate(rows[:8]):
        if normalize_metric_label(row[0] or ""):
            break
        dates = [annual_header(cell) for cell in row[1:]]
        if any(dates) or any(unsafe_header(cell) for cell in row[1:]):
            return index, row
        if index + 1 < len(rows) and len(row) == len(rows[index + 1]):
            nxt = rows[index + 1]
            if nxt[0] and normalize_metric_label(nxt[0]):
                continue
            joined = [" ".join(part for part in pair if part) or None
                      for pair in zip(row, nxt, strict=True)]
            if any(annual_header(cell) for cell in joined[1:]):
                return index + 1, joined
    return None


def _join_wrapped_labels(rows: list[list[str | None]]) -> list[list[str | None]]:
    result = []
    for row in rows:
        if result and row[0] and result[-1][0] and any(row[1:]) and not any(result[-1][1:]):
            label = f"{result[-1][0]} {row[0]}"
            if normalize_metric_label(label):
                result[-1] = [label, *row[1:]]
                continue
        result.append(row)
    return result


def _quality(rows: list[list[str | None]]) -> bool:
    width = max((len(row) for row in rows), default=0)
    if len(rows) < 2 or width < 2:
        return False
    return any(
        _NUMBER_HINT.search(cell or "") or _PERIOD_HINT.search(cell or "")
        for row in rows
        for cell in row[1:]
    )


def _project_merged_cells(page, grid, rows: list[list[str | None]]) -> list[list[str | None]]:
    """Reconstruct rows from ruling lines when body cells share missing borders."""
    header = _header_span(rows)
    if header is None or not any(annual_header(cell) for cell in header[1][1:]):
        return rows
    index, headings = header
    column_boxes = grid.rows[index].cells
    if len(headings) != len(column_boxes) or any(box is None for box in column_boxes):
        return rows
    body = grid.rows[index + 1:]
    if not body:
        return rows
    bottoms = [row.bbox[3] for row in body]
    right_edges = [box[2] for box in column_boxes]
    cells = [[[] for _ in headings] for _ in body]
    for word in page.crop(grid.bbox).extract_words():
        y = (word["top"] + word["bottom"]) / 2
        if y < body[0].bbox[1]:
            continue
        row = bisect_left(bottoms, y)
        column = bisect_left(right_edges, (word["x0"] + word["x1"]) / 2)
        if row < len(body) and column < len(headings):
            cells[row][column].append(word["text"])
    return rows[:index + 1] + [[" ".join(cell) or None for cell in row] for row in cells]


def _extract_annual_word_rows(page) -> list[list[str | None]]:
    """Read borderless annual tables when two date columns have explicit anchors."""
    rows = [sorted(group, key=lambda word: word["x0"]) for _, group in groupby(
        sorted(page.extract_words(), key=lambda word: round(word["top"] / 2)),
        key=lambda word: round(word["top"] / 2),
    )]
    for index, row in enumerate(rows[:40]):
        years = [word for word in row if _YEAR_WORD.fullmatch(word["text"])]
        if len(years) != 2 or years[0]["text"] == years[1]["text"]:
            continue
        context = " ".join(word["text"] for row in rows[max(0, index - 3):index + 2] for word in row)
        if unsafe_header(context) or not re.search(r"\b(?:year ended|as at|as of|particulars)\b", context, re.IGNORECASE):
            continue
        first, second = (word["x1"] for word in years)
        gap = second - first
        if gap < 28:
            continue
        note = next((word for prior in rows[max(0, index - 3):index + 1] for word in prior
                     if _NOTE_HEADER.fullmatch(word["text"]) and word["x1"] < first), None)
        label_end = note["x0"] - 8 if note else first - gap * 0.55
        boundaries = [first - gap * 0.55, first + gap * 0.5, second + gap * 0.4]
        result: list[list[str | None]] = [["Particulars", *(word["text"] for word in years)]]
        for body in rows[index + 1:]:
            if any(_YEAR_WORD.fullmatch(word["text"]) for word in body) and any(
                _NOTE_HEADER.fullmatch(word["text"]) for word in body
            ):
                break
            labels = [word["text"] for word in body if word["x1"] < label_end]
            amounts: list[list[str]] = [[], []]
            for word in body:
                x = word["x1"]
                if boundaries[0] < x <= boundaries[2] and word["x0"] >= label_end:
                    amounts[int(x > boundaries[1])].append(word["text"])
            if labels:
                result.append([" ".join(labels), *(" ".join(cell) or None for cell in amounts)])
        if any(normalize_metric_label(row[0] or "") and any(row[1:]) for row in result[1:]):
            return result
    return []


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
    cell_confidences: list[list[float | None]] | None = None,
) -> FinancialTable | None:
    rows = raw_rows if cell_confidences else _clean_rows(raw_rows)
    if not _quality(rows):
        return None

    warnings: list[str] = []
    found = _header_span(rows)
    if found is None:
        index = next((i for i, row in enumerate(rows[:3]) if _looks_like_header(row)), None)
        found = (index, rows[index]) if index is not None else None
    header_index = found[0] if found is not None else None
    continued_from = None
    if header_index is not None:
        headers = found[1]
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
        if max(map(len, rows), default=0) == len(previous.headers) and not any(
            warning in previous.warnings for warning in
            ("ambiguous_reporting_headers", "continuation_header_mapping_uncertain")
        ):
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
    if header_index is not None:
        next_header = data_rows[0]
        if any(comparative_qualifier(cell) for cell in next_header):
            warnings.append("ambiguous_reporting_headers")
    if not cell_confidences:
        data_rows = _join_wrapped_labels(data_rows)
    original_row_widths = [len(row) for row in data_rows]
    inconsistent_width = any(
        row_width != len(headers) for row_width in original_row_widths
    )
    width = max(len(headers), max(original_row_widths, default=0))
    headers = headers + [f"column_{index}" for index in range(len(headers), width)]
    padded_rows = [row + [None] * (width - len(row)) for row in data_rows]
    if inconsistent_width or len(set(original_row_widths)) > 1:
        warnings.append("inconsistent_column_count")
    column_periods = [None, *(annual_header(header) for header in headers[1:])]
    known = [period for period in column_periods if period]
    header_context = [cell for row in rows[:header_index + 1] for cell in row] if header_index is not None else []
    if len(known) != len(set(known)) or len(known) > 2 or any(unsafe_header(cell) for cell in header_context):
        warnings.append("ambiguous_reporting_headers")
    if "ambiguous_reporting_headers" in warnings:
        column_periods = [None] * len(headers)
    if continued_from and previous is not None and column_periods == previous.column_periods and any(column_periods):
        # Inherit currency and scale only across an established statement boundary.
        context = f"{context[:1000]}\n{previous.context[:800]}"
    if any(value is None and not _NOTE_HEADER.fullmatch(header or "")
           for value, header in zip(column_periods[1:], headers[1:])):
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
        cell_confidences=(cell_confidences or [])[header_index + 1:] if header_index is not None else (cell_confidences or []),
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
    rupee_glyphs = {glyph for page in pages for glyph in _RUPEE_GLYPH.findall(page.text)
                   if page.hidden_text_fraction < 0.5 and glyph.isupper()}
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
                try:
                    page = pdf.pages[page_number - 1]
                    statement_type, scope, statement_id = page_types[page_number]
                    inspected_page = page_lookup[page_number]
                    context = inspected_page.analysis_text
                    if inspected_page.ocr_reason != "unreliable_hidden_text":
                        context = f"{context}\n{page.extract_text() or ''}"
                    if len(rupee_glyphs) == 1:
                        glyph, = rupee_glyphs
                        context = re.sub(
                            rf"\(\s*{re.escape(glyph)}\s+(crores?|lakhs?|lacs?|millions?|thousands?)\b",
                            r"(₹ \1", context,
                        )
                    candidates: list[list[list[str | None]]] = []
                    strategies = (
                        None,
                        {
                            "vertical_strategy": "text",
                            "horizontal_strategy": "text",
                            "text_x_tolerance": 3,
                            "text_y_tolerance": 3,
                        },
                    )
                    for strategy in strategies:
                        try:
                            grids = page.find_tables(table_settings=strategy)
                            extracted = []
                            for grid in grids:
                                rows = grid.extract()
                                joined = _header_span(rows)
                                if joined and any(
                                    sum(cell is None for cell in row[1:]) >= 2
                                    for row in rows[joined[0] + 1:]
                                ):
                                    rows = _project_merged_cells(page, grid, rows)
                                extracted.append(rows)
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
                        if any(_header_span(rows) for rows in candidates):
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
                        if candidate is not None and not any(
                            candidate.headers == existing.headers and candidate.rows == existing.rows
                            for existing in page_tables
                        ):
                            page_tables.append(candidate)

                    if len(page_tables) <= 1 and not any(
                        "ambiguous_reporting_headers" in table.warnings for table in page_tables
                    ):
                        words = _extract_annual_word_rows(page)
                        word_table = _make_table(
                            ref=f"p{page_number}-words-t1", page_number=page_number,
                            statement_type=statement_type, raw_rows=words, context=context,
                            method=ExtractionMethod.PDF_TEXT, confidence=None, previous=previous,
                            scope=scope, statement_id=statement_id,
                            printed_page_number=page_lookup[page_number].printed_page_number,
                        )
                        if word_table and mapped_cells(word_table) > max(map(mapped_cells, page_tables), default=0):
                            page_tables = [word_table]

                    if page_number in ocr_results:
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
                            cell_confidences=ocr.cell_confidences,
                        )
                        native_score = max((mapped_cells(table) for table in page_tables), default=0)
                        unreliable_layer = page_lookup[page_number].ocr_reason == "unreliable_hidden_text"
                        ocr_score = mapped_cells(candidate, require_ocr_confidence=True) if candidate else 0
                        if candidate is not None and (not page_tables or ocr_score > native_score or unreliable_layer):
                            page_tables = [candidate]
                        elif unreliable_layer:
                            for table in page_tables:
                                table.warnings.append("unreliable_hidden_text")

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
                except Exception as exc:  # noqa: BLE001 - isolate malformed page failures.
                    logger.warning(
                        "Financial table extraction failed on page",
                        extra={"page_number": page_number, "error_type": type(exc).__name__},
                    )
                    warnings.append(
                        ProcessingWarning(
                            code="table_extraction_failed",
                            message="Financial tables could not be extracted from this page.",
                            severity="error",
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
