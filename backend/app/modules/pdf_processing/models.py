"""Typed data structures shared across the PDF processing stages."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any


class StatementType(StrEnum):
    INCOME_STATEMENT = "income_statement"
    BALANCE_SHEET = "balance_sheet"
    CASH_FLOW_STATEMENT = "cash_flow_statement"
    CHANGES_IN_EQUITY = "changes_in_equity"


class StatementScope(StrEnum):
    STANDALONE = "standalone"
    CONSOLIDATED = "consolidated"
    UNKNOWN = "unknown"


class PageType(StrEnum):
    TABLE_OF_CONTENTS = "table_of_contents"
    AUDITOR_REPORT = "independent_auditor_report"
    CONSOLIDATED_FINANCIAL_STATEMENTS = "consolidated_financial_statements"
    STANDALONE_FINANCIAL_STATEMENTS = "standalone_financial_statements"
    NOTES = "notes_to_financial_statements"
    MANAGEMENT_DISCUSSION = "management_discussion_and_analysis"
    FINANCIAL_STATEMENT = "financial_statement"
    OTHER = "other"


class ExtractionMethod(StrEnum):
    PDF_TEXT = "pdf_text"
    OCR = "ocr"


class ValidationStatus(StrEnum):
    VALID = "valid"
    WARNING = "warning"
    INVALID = "invalid"
    MISSING = "missing"


@dataclass
class TextBlock:
    text: str
    bbox: tuple[float, float, float, float]
    block_type: str = "text"


@dataclass
class PageText:
    page_number: int
    text: str
    character_count: int
    has_images: bool
    insufficient_text: bool
    ocr_text: str | None = None
    ocr_confidence: float | None = None
    ocr_attempted: bool = False
    printed_page_number: str | None = None
    blocks: list[TextBlock] = field(default_factory=list)
    page_width: float | None = None
    page_height: float | None = None
    layout_signals: list[str] = field(default_factory=list)
    hidden_text_fraction: float = 0.0
    native_quality: dict[str, Any] = field(default_factory=dict)
    ocr_reason: str | None = None
    ocr_attempts: list[dict[str, Any]] = field(default_factory=list)
    selected_method: ExtractionMethod | None = None

    @property
    def analysis_text(self) -> str:
        if self.ocr_text and self.ocr_reason == "unreliable_hidden_text":
            return self.ocr_text
        return "\n".join(part for part in (self.text, self.ocr_text) if part).strip()

    @property
    def extraction_method(self) -> ExtractionMethod:
        if self.ocr_text and self.insufficient_text:
            return ExtractionMethod.OCR
        return ExtractionMethod.PDF_TEXT


@dataclass
class PDFDocument:
    pages: list[PageText]
    metadata: dict[str, str]
    page_count: int


@dataclass
class OCRPageResult:
    page_number: int
    text: str
    lines: list[str]
    rows: list[list[str | None]]
    confidence: float | None
    cell_confidences: list[list[float | None]] = field(default_factory=list)
    attempts: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class CandidatePage:
    page_number: int
    score: float
    possible_statement_types: list[StatementType] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)


@dataclass
class PageClassification:
    page_number: int
    page_type: PageType
    statement_type: StatementType | None = None
    scope: StatementScope = StatementScope.UNKNOWN
    confidence: float = 0.0
    evidence: list[str] = field(default_factory=list)
    is_candidate: bool = False


@dataclass
class StatementDetection:
    statement_type: StatementType
    page_numbers: list[int]
    start_page: int
    end_page: int
    confidence: float
    evidence: list[str] = field(default_factory=list)
    scope: StatementScope = StatementScope.UNKNOWN
    statement_id: str | None = None
    complete: bool = True


@dataclass
class FinancialTable:
    table_ref: str
    page_number: int
    statement_type: StatementType
    rows: list[list[str | None]]
    headers: list[str | None]
    context: str = ""
    extraction_method: ExtractionMethod = ExtractionMethod.PDF_TEXT
    confidence: float | None = None
    continued_from: str | None = None
    warnings: list[str] = field(default_factory=list)
    scope: StatementScope = StatementScope.UNKNOWN
    statement_id: str | None = None
    printed_page_number: str | None = None
    column_periods: list[str | None] = field(default_factory=list)
    cell_confidences: list[list[float | None]] = field(default_factory=list)


@dataclass
class FinancialValue:
    statement_type: StatementType
    metric_label: str
    normalized_metric_id: str | None
    value: Decimal | None
    reporting_period: str | None
    period_label: str | None
    currency: str | None
    currency_symbol: str | None
    unit_scale: str | None
    source_page: int
    source_table_ref: str
    extraction_method: ExtractionMethod
    validation_status: ValidationStatus = ValidationStatus.VALID
    confidence: float | None = None
    unit: str | None = None
    warnings: list[str] = field(default_factory=list)
    scope: StatementScope = StatementScope.UNKNOWN
    statement_id: str | None = None
    printed_page_number: str | None = None

    resolution: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "statement_type": self.statement_type.value,
            "scope": self.scope.value,
            "statement_id": self.statement_id,
            "metric_label": self.metric_label,
            "normalized_metric_id": self.normalized_metric_id,
            "value": format(self.value, "f") if self.value is not None else None,
            "reporting_period": self.reporting_period,
            "period_label": self.period_label,
            "currency": self.currency,
            "currency_symbol": self.currency_symbol,
            "unit_scale": self.unit_scale,
            "unit": self.unit,
            "source_page": self.source_page,
            "printed_page_number": self.printed_page_number,
            "source_table_ref": self.source_table_ref,
            "extraction_method": self.extraction_method.value,
            "validation_status": self.validation_status.value,
            "confidence": self.confidence,
            "warnings": list(self.warnings),
            "resolution": self.resolution,
        }


@dataclass
class ProcessingWarning:
    code: str
    message: str
    severity: str = "warning"
    page_number: int | None = None
    table_ref: str | None = None
    source_references: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "severity": self.severity,
            "page_number": self.page_number,
            "table_ref": self.table_ref,
            "source_references": list(self.source_references),
        }


@dataclass
class PDFProcessingResult:
    source_report_id: str | None
    document_metadata: dict[str, str]
    page_texts: list[PageText]
    statements: list[StatementDetection]
    tables: list[FinancialTable]
    values: list[FinancialValue]
    warnings: list[ProcessingWarning] = field(default_factory=list)
    candidates: list[CandidatePage] = field(default_factory=list)
    page_classifications: list[PageClassification] = field(default_factory=list)
    document_type: str = "unknown"
    document_format: str = "unknown"

    @property
    def status(self) -> str:
        if self.document_type in {"mixed_period_financial_results", "unsupported"}:
            return "unsupported"
        if any(warning.severity == "error" for warning in self.warnings):
            return "partial"
        if not any(v.normalized_metric_id and v.value is not None and v.reporting_period for v in self.values):
            return "no_financial_values"
        if any(
            value.validation_status
            in {ValidationStatus.WARNING, ValidationStatus.INVALID}
            for value in self.values
        ):
            return "partial"
        return "completed"

    def to_dict(self) -> dict[str, Any]:
        """Return structured output; raw page text remains in the in-memory object."""
        return {
            "source_report_id": self.source_report_id,
            "status": self.status,
            "document_type": self.document_type,
            "document_format": self.document_format,
            "document_metadata": dict(self.document_metadata),
            "pages": [
                {
                    "page_number": page.page_number,
                    "printed_page_number": page.printed_page_number,
                    "character_count": page.character_count,
                    "has_images": page.has_images,
                    "insufficient_text": page.insufficient_text,
                    "ocr_attempted": page.ocr_attempted,
                    "ocr_confidence": page.ocr_confidence,
                    "native_quality": page.native_quality,
                    "ocr_reason": page.ocr_reason,
                    "ocr_attempts": page.ocr_attempts,
                    "selected_method": page.selected_method.value
                    if page.selected_method
                    else None,
                    "layout_signals": list(page.layout_signals),
                }
                for page in self.page_texts
            ],
            "candidates": [
                {
                    "page_number": item.page_number,
                    "score": item.score,
                    "possible_statement_types": [
                        kind.value for kind in item.possible_statement_types
                    ],
                    "evidence": list(item.evidence),
                }
                for item in self.candidates
            ],
            "page_classifications": [
                {
                    "page_number": item.page_number,
                    "page_type": item.page_type.value,
                    "statement_type": item.statement_type.value
                    if item.statement_type
                    else None,
                    "scope": item.scope.value,
                    "confidence": item.confidence,
                    "evidence": list(item.evidence),
                }
                for item in self.page_classifications
            ],
            "statements": [
                {
                    "statement_id": item.statement_id,
                    "statement_type": item.statement_type.value,
                    "scope": item.scope.value,
                    "page_numbers": list(item.page_numbers),
                    "start_page": item.start_page,
                    "end_page": item.end_page,
                    "complete": item.complete,
                    "confidence": item.confidence,
                    "evidence": list(item.evidence),
                }
                for item in self.statements
            ],
            "values": [value.to_dict() for value in self.values],
            "warnings": [warning.to_dict() for warning in self.warnings],
        }


class PDFProcessingError(Exception):
    """Safe, classified error raised by PDF input or processing stages."""

    def __init__(self, code: str, public_message: str) -> None:
        super().__init__(code)
        self.code = code
        self.public_message = public_message
