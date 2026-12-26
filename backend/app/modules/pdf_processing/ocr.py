"""Targeted Tesseract OCR fallback for scanned or low-text PDF pages."""

from __future__ import annotations

import logging
import math
import re
import statistics
import threading
from time import monotonic

import pymupdf
import pytesseract
from PIL import Image, ImageOps
from pytesseract import Output

from app.config import get_settings
from app.modules.pdf_processing.models import OCRPageResult, PDFProcessingError
from app.modules.pdf_processing.normalization import (
    normalize_metric_label,
    parse_financial_number,
)
from app.modules.pdf_processing.quality import annual_header, unsafe_header

logger = logging.getLogger(__name__)
_TESSERACT_COMMAND_LOCK = threading.RLock()
_MAX_OCR_PIXELS = 20_000_000
_MAX_OCR_SIDE = 8000
_Word = tuple[int, int, int, int, str, float]
_OCRLayout = tuple[list[str], list[list[str | None]], list[float], list[list[float | None]]]


def _ocr_lines(data: dict[str, list[object]]) -> list[list[_Word]]:
    words: list[_Word] = []
    count = len(data.get("text", []))
    for index in range(count):
        word = str(data["text"][index]).strip()
        try:
            confidence = float(data["conf"][index])
            left = int(data["left"][index])
            top = int(data["top"][index])
            height = int(data["height"][index])
            width = int(data["width"][index]) if "width" in data else len(word) * 8
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if word and 0 <= confidence <= 100 and height > 0:
            words.append((left, top, height, width, word, confidence))

    # Tesseract can put cells of one physical row into different OCR blocks.
    if not words:
        return []
    tolerance = max(2, statistics.median(w[2] for w in words) * 0.47)
    line_words: list[list[_Word]] = []
    anchor = 0.0
    for word in sorted(words, key=lambda w: w[1] + w[2] / 2):
        center = word[1] + word[2] / 2
        if not line_words or center - anchor > tolerance:
            line_words.append([])
            anchor = center
        line_words[-1].append(word)
    return [sorted(line, key=lambda w: w[0]) for line in line_words]


def _layout_ocr_data(data: dict[str, list[object]]) -> _OCRLayout:
    line_words = _ocr_lines(data)
    lines = [" ".join(word[4] for word in words) for words in line_words]
    heights = [word[2] for words in line_words for word in words]
    column_gap = max(20, int(statistics.median(heights) * 1.8)) if heights else 20
    layout: list[list[list[_Word]]] = []
    for words in line_words:
        cells: list[list[_Word]] = []
        previous_right: int | None = None
        for word in words:
            left, _, _, width, _, _ = word
            if not cells or (previous_right is not None and left - previous_right > column_gap):
                cells.append([])
            cells[-1].append(word)
            previous_right = left + width
        layout.append(cells)

    def cell_text(cell: list[_Word]) -> str:
        return " ".join(w[4] for w in cell)

    # Use the actual date boxes as column boundaries, even when the row-label
    # header is empty and note references occupy a separate column.
    for index, cells in enumerate(layout[:20]):
        header = [
            [word for word in cell if word[4] != "|"]
            for cell in cells
        ]
        header = [cell for cell in header if annual_header(cell_text(cell))]
        if not header and index + 1 < len(layout):
            # Pair nearby header fragments by their right edge. Values stay in
            # their own columns even when the underlying dates wrap.
            joined = []
            for first in cells:
                if normalize_metric_label(cell_text(first)):
                    break
                edge = first[-1][0] + first[-1][3]
                for second in layout[index + 1]:
                    second_edge = second[-1][0] + second[-1][3]
                    if abs(edge - second_edge) < column_gap and annual_header(cell_text(first + second)):
                        joined.append(first + second)
                        break
            if len(joined) == 2:
                header = joined
                index += 1
        if not header or any(min(w[5] for w in cell) < 60 for cell in header):
            continue
        lead = cells[0]
        if len(header) == 1 and (lead == header[0] or len(cells) != 2):
            continue  # A lone date in prose does not establish a table.
        label_header = cell_text(lead) if lead[-1][0] < header[0][0][0] else "Particulars"
        edges = [cell[0][0] - max(w[2] for w in cell) * 1.5 for cell in header]
        rows: list[list[str | None]] = [[label_header, *(cell_text(cell) for cell in header)]]
        conf: list[list[float | None]] = [[None] * len(rows[0])]
        if any(unsafe_header(line) for line in lines[max(0, index - 2):index + 2]):
            return lines, [[cell_text(c) for c in line] for line in layout], [w[5] for line in line_words for w in line], []
        pending_label: list[_Word] = []
        for words in line_words[index + 1:]:
            slots: list[list[_Word]] = [[] for _ in range(len(edges) + 1)]
            for word in words:
                right = word[0] + word[3]
                slots[sum(right >= edge for edge in edges)].append(word)
            if not slots[0]:
                continue
            # Keep all words of the first label cell. Exclude any separated note reference.
            label_words = [slots[0][0]]
            for word in slots[0][1:]:
                prev = label_words[-1]
                if word[0] - (prev[0] + prev[3]) > column_gap:
                    break
                label_words.append(word)
            label = cell_text(label_words)
            has_numeric_evidence = any(re.search(r"\d|[-–—]", cell_text(slot)) for slot in slots[1:])
            if pending_label and has_numeric_evidence and normalize_metric_label(cell_text(pending_label + label_words)):
                label_words = pending_label + label_words
                label = cell_text(label_words)
            pending_label = label_words if label and not has_numeric_evidence and not normalize_metric_label(label) else []
            if not label or not (has_numeric_evidence or normalize_metric_label(label)):
                continue
            label_confidence = min(w[5] for w in label_words)
            rows.append([label, *(cell_text(slot) or None for slot in slots[1:])])
            conf.append([
                label_confidence,
                *(min(label_confidence, min(w[5] for w in slot)) if slot else None for slot in slots[1:]),
            ])
        return lines, rows, [w[5] for line in line_words for w in line], conf
    return lines, [[cell_text(c) for c in line] for line in layout], [w[5] for line in line_words for w in line], []


def _group_ocr_data(data: dict[str, list[object]]) -> tuple[list[str], list[list[str | None]], list[float]]:
    lines, rows, confidences, _ = _layout_ocr_data(data)
    return lines, rows, confidences


def _run_attempt(
    pdf_bytes: bytes, page_number: int, *, dpi: int, timeout: float, enhance: bool,
) -> OCRPageResult:
    settings = get_settings()
    try:
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as document:
            if page_number < 1 or page_number > document.page_count:
                raise PDFProcessingError("ocr_page_invalid", "OCR page number is outside the document")
            page = document.load_page(page_number - 1)
            width = math.ceil(page.rect.width * dpi / 72)
            height = math.ceil(page.rect.height * dpi / 72)
            if max(width, height) > _MAX_OCR_SIDE or width * height > _MAX_OCR_PIXELS:
                raise PDFProcessingError("ocr_page_too_large", "The page is too large to render safely for OCR")
            pixmap = page.get_pixmap(
                dpi=dpi,
                colorspace=pymupdf.csGRAY,
                alpha=False,
            )
        image = Image.frombytes("L", (pixmap.width, pixmap.height), pixmap.samples)
        del pixmap
        if enhance:
            with image:
                adjusted = ImageOps.autocontrast(image, cutoff=1)
            image = adjusted
        with image, _TESSERACT_COMMAND_LOCK:
            old_command = pytesseract.pytesseract.tesseract_cmd
            if settings.tesseract_cmd:
                pytesseract.pytesseract.tesseract_cmd = settings.tesseract_cmd
            try:
                data = pytesseract.image_to_data(
                    image,
                    lang="eng",
                    output_type=Output.DICT,
                    config="--psm 6",
                    timeout=timeout,
                )
            finally:
                pytesseract.pytesseract.tesseract_cmd = old_command
    except PDFProcessingError:
        raise
    except pytesseract.TesseractNotFoundError as exc:
        raise PDFProcessingError("ocr_unavailable", "Tesseract OCR is not installed or not on PATH") from exc
    except pytesseract.TesseractError as exc:
        logger.warning("Tesseract OCR failed", extra={"page_number": page_number})
        raise PDFProcessingError("ocr_failed", "Tesseract could not process this page") from exc
    except RuntimeError as exc:
        if str(exc) == "Tesseract process timeout":
            raise PDFProcessingError("ocr_timeout", "Tesseract exceeded the page timeout") from exc
        raise PDFProcessingError("ocr_failed", "OCR could not process this page") from exc
    except Exception as exc:
        logger.warning("PDF page rendering for OCR failed", extra={"page_number": page_number})
        raise PDFProcessingError("ocr_failed", "The page could not be prepared for OCR") from exc

    lines, rows, confidences, cell_confidences = _layout_ocr_data(data)
    confidence = round(sum(confidences) / len(confidences), 2) if confidences else None
    return OCRPageResult(
        page_number=page_number,
        text="\n".join(lines).strip(),
        lines=lines,
        rows=rows,
        confidence=confidence,
        cell_confidences=cell_confidences,
    )


def _ocr_quality(result: OCRPageResult) -> tuple[int, int, float]:
    if not result.cell_confidences or not result.rows:
        return 0, 0, result.confidence or 0.0
    years = [annual_header(h) for h in result.rows[0][1:]]
    if not all(years) or len(years) != len(set(years)) or len(years) > 2:
        return 0, 0, result.confidence or 0.0
    reliable = 0
    invalid = 0
    for row, confidence in zip(result.rows[1:], result.cell_confidences[1:]):
        if not row[0] or not normalize_metric_label(row[0]):
            continue
        for cell, score in zip(row[1:], confidence[1:]):
            value, status, _ = parse_financial_number(cell)
            reliable += value is not None and score is not None and score >= 60
            invalid += status.value == "invalid"
    return reliable, -invalid, result.confidence or 0.0


def run_ocr(pdf_bytes: bytes, page_number: int, *, allow_retry: bool = True) -> OCRPageResult:
    """Use two bounded attempts at most, sharing the configured page timeout."""
    settings = get_settings()
    dpi = settings.pdf_ocr_dpi
    timeout = settings.pdf_ocr_timeout_seconds
    started = monotonic()
    result = _run_attempt(pdf_bytes, page_number, dpi=dpi, timeout=timeout, enhance=False)
    initial_quality = _ocr_quality(result)
    attempts = [{"dpi": dpi, "preprocessing": "grayscale", "psm": 6, "quality": initial_quality, "selected": True}]
    normalized = result.text.casefold()
    plausible_table = bool(re.search(r"\b(?:revenue|assets|liabilities|equity|cash flow|profit|expenses|20\d{2})\b", normalized))
    remaining = timeout - (monotonic() - started)
    if allow_retry and dpi < 300 and remaining >= 1 and plausible_table and (
        initial_quality[0] < 4 or initial_quality[1] < 0
    ):
        record = {"dpi": 300, "preprocessing": "grayscale_autocontrast", "psm": 6, "selected": False}
        attempts.append(record)
        try:
            candidate = _run_attempt(pdf_bytes, page_number, dpi=300, timeout=remaining, enhance=True)
        except PDFProcessingError as exc:
            record["error"] = exc.code
        else:
            record["quality"] = quality = _ocr_quality(candidate)
            if quality[:2] > initial_quality[:2]:
                attempts[0]["selected"] = False
                record["selected"] = True
                result = candidate
    result.attempts = attempts
    return result
