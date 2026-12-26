"""Bounded, page-by-page PDF inspection using PyMuPDF."""

from __future__ import annotations

import re
from pathlib import Path
from typing import BinaryIO

import pymupdf

from app.config import get_settings
from app.modules.pdf_processing.models import (
    PageText,
    PDFDocument,
    PDFProcessingError,
    TextBlock,
)

_ALPHANUMERIC = re.compile(r"[\w]", flags=re.UNICODE)
_PRINTED_PAGE_PATTERNS = (
    re.compile(
        r"\bpage\s+([ivxlcdm]+|\d+)\s*(?:of\s+[ivxlcdm]+|\d+)?\b", re.IGNORECASE
    ),
    re.compile(r"^\s*[-–—|]?\s*([ivxlcdm]+|\d{1,4})\s*[-–—|]?\s*$", re.IGNORECASE),
)


def _printed_page_number(blocks: list[TextBlock], page_height: float) -> str | None:
    """Infer a printed page number only from isolated text in the page footer."""
    footer = [block for block in blocks if block.bbox[1] >= page_height * 0.84]
    matches: list[str] = []
    for block in footer:
        for pattern in _PRINTED_PAGE_PATTERNS:
            match = pattern.search(block.text.strip())
            if match:
                matches.append(match.group(1))
                break
    unique = list(dict.fromkeys(matches))
    return unique[0] if len(unique) == 1 else None


def _read_source(
    source: bytes | bytearray | memoryview | str | Path | BinaryIO,
    *,
    max_bytes: int | None = None,
) -> bytes:
    max_bytes = get_settings().max_pdf_size_bytes if max_bytes is None else max_bytes
    if max_bytes < 1:
        raise PDFProcessingError(
            "pdf_size_limit_invalid", "PDF size limit must be positive"
        )
    if isinstance(source, (bytes, bytearray, memoryview)):
        data = bytes(source)
    elif isinstance(source, (str, Path)):
        path = Path(source)
        try:
            if path.stat().st_size > max_bytes:
                raise PDFProcessingError(
                    "pdf_too_large", "PDF exceeds the configured size limit"
                )
            data = path.read_bytes()
        except PDFProcessingError:
            raise
        except OSError as exc:
            raise PDFProcessingError(
                "pdf_unreadable", "PDF input could not be read"
            ) from exc
    else:
        try:
            previous_position = source.tell()
            source.seek(0)
            data = source.read(max_bytes + 1)
            source.seek(previous_position)
        except (OSError, ValueError, AttributeError) as exc:
            raise PDFProcessingError(
                "pdf_unreadable", "PDF input could not be read"
            ) from exc

    if not data:
        raise PDFProcessingError("pdf_empty", "PDF input is empty")
    if len(data) > max_bytes:
        raise PDFProcessingError(
            "pdf_too_large", "PDF exceeds the configured size limit"
        )
    if not data.startswith(b"%PDF-"):
        raise PDFProcessingError(
            "pdf_invalid", "Input does not have a valid PDF signature"
        )
    return data


def load_pdf(
    source: bytes | bytearray | memoryview | str | Path | BinaryIO,
    *,
    max_pages: int | None = None,
    min_text_characters: int | None = None,
    max_bytes: int | None = None,
) -> PDFDocument:
    """Inspect the document and preserve page-indexed selectable text."""
    data = _read_source(source, max_bytes=max_bytes)
    settings = get_settings()
    page_limit = settings.pdf_processing_max_pages if max_pages is None else max_pages
    text_limit = (
        settings.pdf_text_min_characters
        if min_text_characters is None
        else min_text_characters
    )

    try:
        with pymupdf.open(stream=data, filetype="pdf") as document:
            if document.needs_pass:
                raise PDFProcessingError(
                    "pdf_encrypted", "Password-protected PDFs are not supported"
                )
            page_count = document.page_count
            if page_count < 1:
                raise PDFProcessingError("pdf_empty", "PDF contains no pages")
            if page_count > page_limit:
                raise PDFProcessingError(
                    "pdf_page_limit", "PDF exceeds the configured page limit"
                )

            metadata = {
                str(key): str(value).strip()[:500]
                for key, value in (document.metadata or {}).items()
                if value is not None and str(value).strip()
            }
            pages: list[PageText] = []
            for page_index in range(page_count):
                page = document.load_page(page_index)
                try:
                    text = page.get_text("text", sort=True) or ""
                    # Read image geometry without extracting copies of embedded image bytes.
                    page_dict = page.get_text("dict", sort=True, flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
                    images = page.get_image_info()
                    has_images = bool(images)
                    spans = page.get_texttrace() if has_images and text.strip() else []
                    char_total = sum(len(span["chars"]) for span in spans)
                    hidden_chars = sum(
                        len(span["chars"]) for span in spans
                        if span["type"] == 3 or span.get("opacity") == 0
                    )
                except Exception as exc:
                    raise PDFProcessingError(
                        "pdf_page_unreadable", "A PDF page could not be read"
                    ) from exc
                character_count = len(_ALPHANUMERIC.findall(text))
                blocks: list[TextBlock] = []
                for raw_block in page_dict.get("blocks", []):
                    bbox = raw_block.get("bbox")
                    if not bbox or len(bbox) != 4:
                        continue
                    if raw_block.get("type") == 0:
                        block_text = "\n".join(
                            "".join(
                                span.get("text", "") for span in line.get("spans", [])
                            )
                            for line in raw_block.get("lines", [])
                        ).strip()
                        if block_text:
                            blocks.append(
                                TextBlock(text=block_text, bbox=tuple(map(float, bbox)))
                            )
                for image in images:
                    blocks.append(TextBlock("", tuple(map(float, image["bbox"])), "image"))
                page_width = float(page.rect.width)
                page_height = float(page.rect.height)
                layout_signals = []
                if len(blocks) > 1:
                    layout_signals.append("multiple_text_blocks")
                if any(block.bbox[0] > page_width * 0.55 for block in blocks):
                    layout_signals.append("right_column_text")
                if has_images:
                    layout_signals.append("contains_image")
                pages.append(
                    PageText(
                        page_number=page_index + 1,
                        text=text.strip(),
                        character_count=character_count,
                        has_images=has_images,
                        insufficient_text=character_count < text_limit,
                        printed_page_number=_printed_page_number(blocks, page_height),
                        blocks=blocks,
                        page_width=page_width,
                        page_height=page_height,
                        layout_signals=layout_signals,
                        hidden_text_fraction=hidden_chars / char_total if char_total else 0.0,
                    )
                )
            return PDFDocument(pages=pages, metadata=metadata, page_count=page_count)
    except PDFProcessingError:
        raise
    except (pymupdf.FileDataError, ValueError, RuntimeError) as exc:
        raise PDFProcessingError(
            "pdf_corrupt", "PDF is corrupted or unreadable"
        ) from exc
