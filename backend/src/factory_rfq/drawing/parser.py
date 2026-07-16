"""Format routing for 2D drawing text and OCR; native CAD fails closed."""

from __future__ import annotations

from io import BytesIO
from pathlib import PurePath
from time import perf_counter
from typing import BinaryIO, Protocol

from .model import (
    DrawingEvidenceKind,
    ParsedDrawingDocument,
    ParsedDrawingPage,
    ParsedDrawingRegion,
)

_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"})
_NATIVE_CAD_EXTENSIONS = frozenset(
    {
        ".step",
        ".stp",
        ".iges",
        ".igs",
        ".dwg",
        ".dxf",
        ".stl",
        ".x_t",
        ".x_b",
        ".sldprt",
        ".sldasm",
        ".prt",
        ".asm",
    }
)


class DrawingOcrAdapter(Protocol):
    adapter_version: str

    def recognize(
        self,
        *,
        filename: str,
        media_type: str,
        data: bytes,
    ) -> tuple[ParsedDrawingPage, ...]: ...


class UniversalDrawingParser:
    """Small deterministic router; OCR/CAD engines remain replaceable adapters."""

    parser_version = "universal-drawing-v2"

    def __init__(
        self,
        *,
        ocr: DrawingOcrAdapter | None = None,
        max_bytes: int = 50 * 1024 * 1024,
        max_pages: int = 20,
        max_text_chars: int = 200_000,
        max_duration_ms: int = 30_000,
    ) -> None:
        if any(
            limit < 1
            for limit in (max_bytes, max_pages, max_text_chars, max_duration_ms)
        ):
            raise ValueError("Drawing parser limits must be positive.")
        self._ocr = ocr
        self._max_bytes = max_bytes
        self._max_pages = max_pages
        self._max_text_chars = max_text_chars
        self._max_duration_ms = max_duration_ms

    def parse(
        self,
        *,
        filename: str,
        media_type: str,
        stream: BinaryIO,
    ) -> ParsedDrawingDocument:
        extension = PurePath(filename).suffix.casefold()
        if extension in _NATIVE_CAD_EXTENSIONS:
            return ParsedDrawingDocument(
                disposition="unsupported",
                parser_version=self.parser_version,
                pages=(),
                blocker_codes=("unsupported_drawing_format",),
                warnings=("native_cad_adapter_unavailable",),
            )
        data = stream.read(self._max_bytes + 1)
        if len(data) > self._max_bytes:
            return ParsedDrawingDocument(
                disposition="review_required",
                parser_version=self.parser_version,
                pages=(),
                blocker_codes=("drawing_parse_size_limit_exceeded",),
            )
        if extension == ".pdf" or media_type.casefold() == "application/pdf":
            return self._parse_pdf(filename=filename, media_type=media_type, data=data)
        if extension in _IMAGE_EXTENSIONS or media_type.casefold().startswith("image/"):
            return self._parse_with_ocr(filename=filename, media_type=media_type, data=data)
        return ParsedDrawingDocument(
            disposition="unsupported",
            parser_version=self.parser_version,
            pages=(),
            blocker_codes=("unsupported_drawing_format",),
        )

    def _parse_pdf(
        self,
        *,
        filename: str,
        media_type: str,
        data: bytes,
    ) -> ParsedDrawingDocument:
        started_at = perf_counter()
        try:
            from pypdf import PdfReader
        except ImportError:
            return ParsedDrawingDocument(
                disposition="review_required",
                parser_version=self.parser_version,
                pages=(),
                blocker_codes=("pdf_parser_unavailable",),
            )
        reader = PdfReader(BytesIO(data))
        if self._duration_exceeded(started_at):
            return self._limit_result("drawing_processing_time_limit_exceeded")
        if len(reader.pages) > self._max_pages:
            return self._limit_result("drawing_page_limit_exceeded")
        pages: list[ParsedDrawingPage] = []
        missing_pages: set[int] = set()
        plain_text_fallback_used = False
        text_chars = 0
        for index, page in enumerate(reader.pages, start=1):
            layout_text = (page.extract_text(extraction_mode="layout") or "").strip()
            plain_text = (page.extract_text() or "").strip()
            if _content_length(plain_text) > _content_length(layout_text):
                text = plain_text
                plain_text_fallback_used = True
            else:
                text = layout_text
            if self._duration_exceeded(started_at):
                return self._limit_result("drawing_processing_time_limit_exceeded")
            text_chars += len(text)
            if text_chars > self._max_text_chars:
                return self._limit_result("drawing_text_limit_exceeded")
            if text:
                pages.append(ParsedDrawingPage(page=index, text=text))
            else:
                missing_pages.add(index)
        total_pages = len(reader.pages)
        base_warnings = _unique(
            (
                "graphical_geometry_not_interpreted",
                *(("pdf_plain_text_fallback",) if plain_text_fallback_used else ()),
            )
        )
        if self._ocr is None:
            if pages:
                return ParsedDrawingDocument(
                    disposition="parsed",
                    parser_version=f"{self.parser_version}+pypdf",
                    pages=tuple(pages),
                    blocker_codes=("pdf_pages_without_text",) if missing_pages else (),
                    warnings=base_warnings,
                    total_pages=total_pages,
                )
            parsed_ocr = self._parse_with_ocr(
                filename=filename,
                media_type=media_type,
                data=data,
            )
            return ParsedDrawingDocument(
                disposition=parsed_ocr.disposition,
                parser_version=parsed_ocr.parser_version,
                pages=parsed_ocr.pages,
                blocker_codes=parsed_ocr.blocker_codes,
                warnings=_unique(("pdf_has_no_text_layer", *parsed_ocr.warnings)),
                total_pages=total_pages,
            )
        try:
            parsed_ocr = self._parse_with_ocr(
                filename=filename,
                media_type=media_type,
                data=data,
                started_at=started_at,
            )
        except Exception:
            if self._duration_exceeded(started_at):
                return ParsedDrawingDocument(
                    disposition="review_required",
                    parser_version=self.parser_version,
                    pages=(),
                    blocker_codes=("drawing_processing_time_limit_exceeded",),
                    warnings=base_warnings,
                    total_pages=total_pages,
                )
            if not pages:
                raise
            return ParsedDrawingDocument(
                disposition="parsed",
                parser_version=f"{self.parser_version}+pypdf",
                pages=tuple(pages),
                blocker_codes=("pdf_pages_without_text",) if missing_pages else (),
                warnings=_unique((*base_warnings, "pdf_ocr_augmentation_failed")),
                total_pages=total_pages,
            )
        if "drawing_processing_time_limit_exceeded" in parsed_ocr.blocker_codes:
            return ParsedDrawingDocument(
                disposition="review_required",
                parser_version=parsed_ocr.parser_version,
                pages=(),
                blocker_codes=("drawing_processing_time_limit_exceeded",),
                warnings=base_warnings,
                total_pages=total_pages,
            )
        if parsed_ocr.disposition == "parsed":
            text_by_page = {page.page: page for page in pages}
            ocr_by_page = {page.page: page for page in parsed_ocr.pages}
            merged: list[ParsedDrawingPage] = []
            augmented = False
            fallback_used = False
            for page_number in range(1, total_pages + 1):
                text_page = text_by_page.get(page_number)
                ocr_page = ocr_by_page.get(page_number)
                if text_page is None and ocr_page is not None:
                    merged.append(ocr_page)
                    fallback_used = True
                elif text_page is not None and ocr_page is not None:
                    combined, page_augmented = _augment_pdf_page(text_page, ocr_page)
                    merged.append(combined)
                    augmented = augmented or page_augmented
                elif text_page is not None:
                    merged.append(text_page)
            unresolved = missing_pages - {page.page for page in merged}
            if sum(len(page.text) for page in merged) > self._max_text_chars:
                return self._limit_result("drawing_text_limit_exceeded")
            ocr_used = augmented or fallback_used
            return ParsedDrawingDocument(
                disposition="parsed",
                parser_version=f"{self.parser_version}+pypdf+{self._ocr.adapter_version}",
                pages=tuple(merged),
                blocker_codes=("pdf_pages_without_text",) if unresolved else (),
                warnings=_unique(
                    (
                        *base_warnings,
                        *(("pdf_pages_ocr_fallback",) if fallback_used else ()),
                        *(("pdf_ocr_augmentation",) if augmented else ()),
                        *(parsed_ocr.warnings if ocr_used else ()),
                    )
                ),
                total_pages=total_pages,
            )
        if pages:
            return ParsedDrawingDocument(
                disposition="parsed",
                parser_version=f"{self.parser_version}+pypdf",
                pages=tuple(pages),
                blocker_codes=("pdf_pages_without_text",) if missing_pages else (),
                warnings=_unique(
                    (
                        *base_warnings,
                        "pdf_ocr_augmentation_unavailable",
                    )
                ),
                total_pages=total_pages,
            )
        return ParsedDrawingDocument(
            disposition=parsed_ocr.disposition,
            parser_version=parsed_ocr.parser_version,
            pages=parsed_ocr.pages,
            blocker_codes=parsed_ocr.blocker_codes,
            warnings=_unique(("pdf_has_no_text_layer", *parsed_ocr.warnings)),
            total_pages=total_pages,
        )

    def _parse_with_ocr(
        self,
        *,
        filename: str,
        media_type: str,
        data: bytes,
        started_at: float | None = None,
    ) -> ParsedDrawingDocument:
        if self._ocr is None:
            return ParsedDrawingDocument(
                disposition="review_required",
                parser_version=self.parser_version,
                pages=(),
                blocker_codes=("ocr_adapter_unavailable",),
            )
        operation_started_at = started_at if started_at is not None else perf_counter()
        if self._duration_exceeded(operation_started_at):
            return self._limit_result("drawing_processing_time_limit_exceeded")
        pages = self._ocr.recognize(filename=filename, media_type=media_type, data=data)
        if self._duration_exceeded(operation_started_at):
            return self._limit_result("drawing_processing_time_limit_exceeded")
        if len(pages) > self._max_pages:
            return self._limit_result("drawing_page_limit_exceeded")
        if sum(len(page.text) for page in pages) > self._max_text_chars:
            return self._limit_result("drawing_text_limit_exceeded")
        if not pages:
            return ParsedDrawingDocument(
                disposition="review_required",
                parser_version=f"{self.parser_version}+{self._ocr.adapter_version}",
                pages=(),
                blocker_codes=("ocr_no_text_detected",),
            )
        return ParsedDrawingDocument(
            disposition="parsed",
            parser_version=f"{self.parser_version}+{self._ocr.adapter_version}",
            pages=pages,
            warnings=("ocr_text_requires_owner_confirmation",),
            total_pages=max((page.page for page in pages), default=0),
        )

    def _duration_exceeded(self, started_at: float) -> bool:
        return (perf_counter() - started_at) * 1_000 > self._max_duration_ms

    def _limit_result(self, blocker_code: str) -> ParsedDrawingDocument:
        return ParsedDrawingDocument(
            disposition="review_required",
            parser_version=self.parser_version,
            pages=(),
            blocker_codes=(blocker_code,),
        )


def _unique(values: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(values))


def _content_length(value: str) -> int:
    return sum(not char.isspace() for char in value)


def _augment_pdf_page(
    text_page: ParsedDrawingPage,
    ocr_page: ParsedDrawingPage,
) -> tuple[ParsedDrawingPage, bool]:
    pdf_lines = text_page.text.splitlines()
    pdf_blob = "".join(_line_key(line) for line in pdf_lines)
    known = {_line_key(line) for line in pdf_lines if _line_key(line)}
    ocr_regions = {region.line: region for region in ocr_page.regions}
    novel_lines: list[str] = []
    novel_regions: list[ParsedDrawingRegion] = []
    for source_line, raw_line in enumerate(ocr_page.text.splitlines(), start=1):
        line = raw_line.strip()
        key = _line_key(line)
        if not key or key in known or (len(key) >= 4 and key in pdf_blob):
            continue
        known.add(key)
        target_line = len(pdf_lines) + len(novel_lines) + 1
        source_region = ocr_regions.get(source_line)
        novel_lines.append(line)
        novel_regions.append(
            ParsedDrawingRegion(
                line=target_line,
                text=line,
                normalized_bbox=(
                    source_region.normalized_bbox if source_region is not None else None
                ),
                confidence=(
                    source_region.confidence if source_region is not None else None
                ),
                kind=DrawingEvidenceKind.OCR_TEXT,
            )
        )
    if not novel_lines:
        return text_page, False
    return (
        ParsedDrawingPage(
            page=text_page.page,
            text="\n".join((*pdf_lines, *novel_lines)),
            kind=text_page.kind,
            regions=(*text_page.regions, *novel_regions),
        ),
        True,
    )


def _line_key(value: str) -> str:
    return "".join(char.casefold() for char in value if not char.isspace())
