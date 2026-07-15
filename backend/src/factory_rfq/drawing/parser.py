"""Format routing for 2D drawing text and OCR; native CAD fails closed."""

from __future__ import annotations

from io import BytesIO
from pathlib import PurePath
from time import perf_counter
from typing import BinaryIO, Protocol

from .model import ParsedDrawingDocument, ParsedDrawingPage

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

    parser_version = "universal-drawing-v1"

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
        text_chars = 0
        for index, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            if self._duration_exceeded(started_at):
                return self._limit_result("drawing_processing_time_limit_exceeded")
            text_chars += len(text)
            if text_chars > self._max_text_chars:
                return self._limit_result("drawing_text_limit_exceeded")
            if text:
                pages.append(ParsedDrawingPage(page=index, text=text))
        if pages:
            return ParsedDrawingDocument(
                disposition="parsed",
                parser_version=f"{self.parser_version}+pypdf",
                pages=tuple(pages),
                warnings=("graphical_geometry_not_interpreted",),
            )
        parsed = self._parse_with_ocr(filename=filename, media_type=media_type, data=data)
        if parsed.disposition == "review_required":
            return ParsedDrawingDocument(
                disposition=parsed.disposition,
                parser_version=parsed.parser_version,
                pages=parsed.pages,
                blocker_codes=parsed.blocker_codes,
                warnings=("pdf_has_no_text_layer", *parsed.warnings),
            )
        return parsed

    def _parse_with_ocr(
        self,
        *,
        filename: str,
        media_type: str,
        data: bytes,
    ) -> ParsedDrawingDocument:
        if self._ocr is None:
            return ParsedDrawingDocument(
                disposition="review_required",
                parser_version=self.parser_version,
                pages=(),
                blocker_codes=("ocr_adapter_unavailable",),
            )
        started_at = perf_counter()
        pages = self._ocr.recognize(filename=filename, media_type=media_type, data=data)
        if self._duration_exceeded(started_at):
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
