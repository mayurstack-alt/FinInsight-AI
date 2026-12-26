"""Composable PDF-processing orchestration for tests and future Celery tasks."""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.modules.pdf_processing.detection import analyze_pages
from app.modules.pdf_processing.disclosures import extract_disclosures
from app.modules.pdf_processing.loader import _read_source, load_pdf
from app.modules.pdf_processing.models import (
    FinancialTable,
    OCRPageResult,
    PageText,
    PDFProcessingError,
    PDFProcessingResult,
    ProcessingWarning,
)
from app.modules.pdf_processing.normalization import normalize_financial_tables
from app.modules.pdf_processing.ocr import run_ocr
from app.modules.pdf_processing.quality import classify_document, native_assessment
from app.modules.pdf_processing.tables import extract_financial_tables
from app.modules.pdf_processing.validation import validate_financial_values
from app.modules.reports.models import Report
from app.modules.storage.service import ReportStorage, StorageOperationError, storage

logger = logging.getLogger(__name__)
PDFInput = bytes | bytearray | memoryview | str | Path | BinaryIO
OCRRunner = Callable[[bytes, int], OCRPageResult]
_OCR_SAFE_MESSAGES = {
    "ocr_page_invalid": "OCR page selection was invalid.",
    "ocr_page_too_large": "The page is too large for safe OCR rendering.",
    "ocr_unavailable": "Tesseract OCR is not installed or not on PATH.",
    "ocr_failed": "OCR could not process this page.",
    "ocr_timeout": "OCR exceeded the per-page time limit.",
}
def _ocr_reason(page: PageText, financial_candidate: bool, native_tables: list[FinancialTable]) -> str | None:
    quality = page.native_quality
    settings = get_settings()
    if quality["reliable_table"]:
        return None
    substantial_image = quality["image_coverage"] >= settings.pdf_ocr_image_coverage
    if substantial_image and "unreliable_hidden_text" in quality["problems"]:
        return "unreliable_hidden_text"
    if page.insufficient_text:
        return "image_without_usable_text" if substantial_image else None
    if substantial_image and financial_candidate:
        return "scanned_financial_region"
    if substantial_image and page.blocks and all(
        block.bbox[3] <= (page.page_height or 0) * 0.2 or block.bbox[1] >= (page.page_height or 0) * 0.8
        for block in page.blocks if block.block_type == "text"
    ):
        return "native_text_limited_to_margins"
    if native_tables and financial_candidate and quality["text_damage_count"] and quality["invalid_numeric_tokens"]:
        return "native_financial_table_failed_quality"
    return None


def process_pdf(
    source: PDFInput,
    *,
    source_report_id: str | None = None,
    ocr_runner: OCRRunner = run_ocr,
) -> PDFProcessingResult:
    """Run the complete extraction pipeline without HTTP, Celery, or DB writes."""
    pdf_bytes = _read_source(source)
    document = load_pdf(pdf_bytes)
    warnings: list[ProcessingWarning] = []
    ocr_results: dict[int, OCRPageResult] = {}
    settings = get_settings()
    native_candidates, native_classes, native_statements = analyze_pages(document.pages)
    native_tables, native_warnings = extract_financial_tables(pdf_bytes, document.pages, native_statements)
    tables_by_page: dict[int, list[FinancialTable]] = defaultdict(list)
    for table in native_tables:
        tables_by_page[table.page_number].append(table)
    financial_pages = {number for s in native_statements for number in s.page_numbers}
    excluded = {c.page_number for c in native_classes if c.page_type.value in {
        "table_of_contents", "independent_auditor_report", "management_discussion_and_analysis", "notes_to_financial_statements",
    }}
    scheduled: list[PageText] = []

    for page in document.pages:
        page_tables = tables_by_page[page.page_number]
        page.native_quality = native_assessment(page, page_tables)
        reason = _ocr_reason(page, page.page_number in financial_pages, page_tables)
        if reason is None or page.page_number in excluded:
            if page.insufficient_text and not page.has_images:
                warnings.append(ProcessingWarning(
                    "insufficient_text_without_image",
                    "The page has too little selectable text and no embedded image for OCR.",
                    page_number=page.page_number,
                ))
            continue
        page.ocr_reason = reason
        scheduled.append(page)

    # Process known financial candidates first, then sample large scans across the
    # document so back-of-report statements remain discoverable within the budget.
    scheduled.sort(key=lambda page: (page.page_number not in financial_pages,
                                     page.ocr_reason == "image_without_usable_text",
                                     -page.page_number))
    if len(scheduled) > settings.pdf_ocr_max_pages:
        warnings.append(ProcessingWarning("ocr_page_budget_reached", "Some scanned pages were not processed within the OCR page budget."))
    retries_left = settings.pdf_ocr_max_retries
    for page in scheduled[:settings.pdf_ocr_max_pages]:
        page.ocr_attempted = True
        try:
            if ocr_runner is run_ocr:
                ocr_result = run_ocr(pdf_bytes, page.page_number, allow_retry=retries_left > 0)
                retries_left -= max(0, len(ocr_result.attempts) - 1)
            else:
                ocr_result = ocr_runner(pdf_bytes, page.page_number)
            ocr_results[page.page_number] = ocr_result
            page.ocr_text = ocr_result.text
            page.ocr_confidence = ocr_result.confidence
            page.ocr_attempts = ocr_result.attempts
            if not ocr_result.text:
                warnings.append(
                    ProcessingWarning(
                        code="ocr_no_text",
                        message="OCR did not find readable text on this scanned page.",
                        page_number=page.page_number,
                    )
                )
            if ocr_result.confidence is not None and ocr_result.confidence < 45:
                warnings.append(
                    ProcessingWarning(
                        code="low_ocr_confidence",
                        message="OCR confidence is low; extracted values require manual review.",
                        page_number=page.page_number,
                    )
                )
        except PDFProcessingError as exc:
            warnings.append(
                ProcessingWarning(
                    code=exc.code,
                    message=_OCR_SAFE_MESSAGES.get(
                        exc.code, "OCR could not process this page."
                    ),
                    severity="error",
                    page_number=page.page_number,
                )
            )
        except Exception:  # noqa: BLE001 - isolate per-page OCR failures from the whole document.
            # Avoid putting provider errors or PDF-derived text in logs/responses.
            logger.warning(
                "OCR fallback failed", extra={"page_number": page.page_number}
            )
            warnings.append(
                ProcessingWarning(
                    code="ocr_failed",
                    message="OCR could not process this page.",
                    severity="error",
                    page_number=page.page_number,
                )
            )

    if ocr_results:
        candidates, page_classifications, statements = analyze_pages(document.pages)
        tables, table_warnings = extract_financial_tables(
            pdf_bytes, document.pages, statements, ocr_results,
        )
    else:
        candidates, page_classifications, statements = native_candidates, native_classes, native_statements
        tables, table_warnings = native_tables, native_warnings
    document_type, document_format = classify_document(document.pages, statements, page_classifications)
    if not statements:
        warnings.append(
            ProcessingWarning(
                code="no_financial_statements_detected",
                message="No financial statement pages were identified with sufficient evidence.",
            )
        )

    if document_type in {"mixed_period_financial_results", "unsupported"}:
        warnings.append(ProcessingWarning(
            "unsupported_document_structure",
            "This document does not provide a supported annual-only statement structure for analysis.",
        ))
    for table in tables:
        page = document.pages[table.page_number - 1]
        page.selected_method = table.extraction_method
        if page.ocr_reason == "unreliable_hidden_text" and table.extraction_method.value == "pdf_text":
            table.warnings.append("unreliable_hidden_text")
    warnings.extend(table_warnings)
    if document_type == "mixed_period_financial_results":
        for table in tables:
            if "ambiguous_reporting_headers" not in table.warnings:
                table.warnings.append("ambiguous_reporting_headers")
        warnings.append(ProcessingWarning(
            "ambiguous_reporting_headers",
            "The grouped results do not establish unambiguous annual reporting columns.",
        ))
    values, normalization_warnings = normalize_financial_tables(tables)
    warnings.extend(normalization_warnings)
    warnings.extend(validate_financial_values(values, tables))
    if document_type in {"annual_report", "annual_financial_statements"}:
        try:
            values.extend(extract_disclosures(pdf_bytes, document.pages, values))
        except (ValueError, TypeError, IndexError) as exc:
            logger.warning("Targeted financial disclosure read failed", extra={"error_type": type(exc).__name__})
            warnings.append(ProcessingWarning("supporting_disclosures_unreadable", "Supporting financial disclosures could not be read reliably."))
    return PDFProcessingResult(
        source_report_id=source_report_id,
        document_metadata=document.metadata,
        page_texts=document.pages,
        statements=statements,
        tables=tables,
        values=values,
        warnings=warnings,
        candidates=candidates,
        page_classifications=page_classifications,
        document_type=document_type,
        document_format=document_format,
    )


def process_report(
    report_id: UUID | str,
    db: Session,
    *,
    authorized_user_id: UUID | str,
    report_storage: ReportStorage = storage,
    ocr_runner: OCRRunner = run_ocr,
) -> PDFProcessingResult:
    """Load a live report's stored PDF and process it for a trusted internal caller.

    The worker receives the report ID from an authorized API request.
    Storage paths are read only from the active database row, never from caller input.
    ``authorized_user_id`` comes from the verified API identity at enqueue time.
    Pass a dedicated read session. It is released before accessing Storage.
    """
    try:
        canonical_id = UUID(str(report_id))
        canonical_user_id = UUID(str(authorized_user_id))
    except (ValueError, TypeError) as exc:
        raise PDFProcessingError("report_not_found", "Report not found") from exc
    try:
        report = db.execute(
            select(Report.file_type, Report.file_size, Report.storage_path).where(
                Report.id == canonical_id,
                Report.user_id == canonical_user_id,
                Report.deleted_at.is_(None),
            )
        ).one_or_none()
    except SQLAlchemyError as exc:
        raise PDFProcessingError(
            "report_lookup_failed", "Report metadata could not be loaded"
        ) from exc
    if report is None:
        raise PDFProcessingError("report_not_found", "Report not found")
    if report.file_type != "application/pdf":
        raise PDFProcessingError(
            "report_not_pdf", "Stored report is not a supported PDF"
        )
    if report.file_size > get_settings().max_pdf_size_bytes:
        raise PDFProcessingError(
            "pdf_too_large", "PDF exceeds the configured size limit"
        )
    # Release the read transaction before Storage/network calls or CPU-heavy PDF work.
    # Callers supply a dedicated lookup session. The worker rechecks the active
    # attempt under a fresh transaction before persisting financial results.
    db.close()
    try:
        pdf_bytes = report_storage.download(
            report.storage_path,
            max_bytes=get_settings().max_pdf_size_bytes,
        )
    except TypeError:
        # Backward compatibility for test doubles implementing download(path) only.
        pdf_bytes = report_storage.download(report.storage_path)
    except StorageOperationError as exc:
        logger.error(
            "Stored report could not be retrieved for processing",
            extra={"report_id": str(canonical_id), "operation": exc.operation},
        )
        raise PDFProcessingError(
            "report_pdf_unavailable", "The stored report file could not be retrieved"
        ) from exc
    result = process_pdf(
        pdf_bytes, source_report_id=str(canonical_id), ocr_runner=ocr_runner
    )
    if any(warning.code in _OCR_SAFE_MESSAGES for warning in result.warnings) and not any(
        value.normalized_metric_id and value.value is not None and value.reporting_period
        for value in result.values
    ):
        raise PDFProcessingError("report_ocr_failed", "No usable financial values could be extracted from the scan")
    return result
