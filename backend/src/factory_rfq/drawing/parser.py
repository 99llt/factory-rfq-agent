"""Format routing for 2D drawing text and OCR; native CAD fails closed."""

from __future__ import annotations

import re
from io import BytesIO
from math import hypot
from pathlib import PurePath
from time import perf_counter
from typing import Any, BinaryIO, Protocol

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

    parser_version = "universal-drawing-v4"

    def __init__(
        self,
        *,
        ocr: DrawingOcrAdapter | None = None,
        max_bytes: int = 50 * 1024 * 1024,
        max_pages: int = 20,
        max_text_chars: int = 200_000,
        max_duration_ms: int = 30_000,
        max_pdf_text_regions: int = 5_000,
    ) -> None:
        if any(
            limit < 1
            for limit in (
                max_bytes,
                max_pages,
                max_text_chars,
                max_duration_ms,
                max_pdf_text_regions,
            )
        ):
            raise ValueError("Drawing parser limits must be positive.")
        self._ocr = ocr
        self._max_bytes = max_bytes
        self._max_pages = max_pages
        self._max_text_chars = max_text_chars
        self._max_duration_ms = max_duration_ms
        self._max_pdf_text_regions = max_pdf_text_regions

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
        spatial_text_used = False
        spatial_region_limit_exceeded = False
        metadata_lines = _pdf_title_identity_lines(getattr(reader, "metadata", None))
        metadata_used = False
        text_chars = 0
        for index, page in enumerate(reader.pages, start=1):
            layout_text = (page.extract_text(extraction_mode="layout") or "").strip()
            plain_text, spatial_text, regions, region_limit_exceeded = (
                _extract_pdf_text_regions(
                    page,
                    max_fragments=self._max_pdf_text_regions,
                )
            )
            spatial_region_limit_exceeded = (
                spatial_region_limit_exceeded or region_limit_exceeded
            )
            plain_text = plain_text.strip()
            spatial_text = spatial_text.strip()
            if spatial_text:
                text = spatial_text
                spatial_text_used = True
                plain_text_fallback_used = True
            elif _content_length(plain_text) > _content_length(layout_text):
                text = plain_text
                plain_text_fallback_used = True
            else:
                text = layout_text
            if index == 1 and text and metadata_lines:
                first_metadata_line = len(text.splitlines()) + 1
                text = "\n".join((text, *metadata_lines))
                regions = (
                    *regions,
                    *(
                        ParsedDrawingRegion(
                            line=first_metadata_line + offset,
                            text=metadata_text,
                            kind=DrawingEvidenceKind.CAD_PROPERTY,
                        )
                        for offset, metadata_text in enumerate(metadata_lines)
                    ),
                )
                metadata_used = True
            if self._duration_exceeded(started_at):
                return self._limit_result("drawing_processing_time_limit_exceeded")
            text_chars += len(text)
            if text_chars > self._max_text_chars:
                return self._limit_result("drawing_text_limit_exceeded")
            if text:
                pages.append(
                    ParsedDrawingPage(
                        page=index,
                        text=text,
                        regions=regions,
                        spatial_analysis_discarded=region_limit_exceeded,
                    )
                )
            else:
                missing_pages.add(index)
        total_pages = len(reader.pages)
        base_warnings = _unique(
            (
                "graphical_geometry_not_interpreted",
                *(("pdf_plain_text_fallback",) if plain_text_fallback_used else ()),
                *(("pdf_spatial_text_augmentation",) if spatial_text_used else ()),
                *(("pdf_document_metadata_augmentation",) if metadata_used else ()),
            )
        )
        base_blockers = (
            ("pdf_spatial_text_region_limit_exceeded",)
            if spatial_region_limit_exceeded
            else ()
        )
        if self._ocr is None:
            if pages:
                return ParsedDrawingDocument(
                    disposition="parsed",
                    parser_version=f"{self.parser_version}+pypdf",
                    pages=tuple(pages),
                    blocker_codes=_unique(
                        (
                            *base_blockers,
                            *(("pdf_pages_without_text",) if missing_pages else ()),
                        )
                    ),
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
                blocker_codes=_unique(
                    (
                        *base_blockers,
                        *(("pdf_pages_without_text",) if missing_pages else ()),
                    )
                ),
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
                blocker_codes=_unique(
                    (
                        *base_blockers,
                        *(("pdf_pages_without_text",) if unresolved else ()),
                    )
                ),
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
                blocker_codes=_unique(
                    (
                        *base_blockers,
                        *(("pdf_pages_without_text",) if missing_pages else ()),
                    )
                ),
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


_PDF_TITLE_IDENTITY = re.compile(
    r"^\s*(?P<number>[A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+){2,})"
    r"\s+[-–—]\s+(?P<name>\S.*?)\s*$"
)
_STANDARD_CODE_PREFIXES = frozenset(
    {"ASME", "ASTM", "DIN", "EN", "GB", "ISO", "JIS"}
)


def _pdf_title_identity_lines(metadata: Any) -> tuple[str, ...]:
    if metadata is None:
        return ()
    sources = (
        _pdf_metadata_text(metadata, "creator", "/Creator"),
        _pdf_metadata_text(metadata, "producer", "/Producer"),
    )
    if not any(
        source is not None and re.search(r"\bSOLIDWORKS\b", source, re.IGNORECASE)
        for source in sources
    ):
        return ()
    title = _pdf_metadata_text(metadata, "title", "/Title")
    if title is None:
        return ()
    match = _PDF_TITLE_IDENTITY.fullmatch(title)
    if match is None:
        return ()
    drawing_number = match.group("number")
    prefix = re.split(r"[.-]", drawing_number, maxsplit=1)[0]
    if prefix in _STANDARD_CODE_PREFIXES:
        return ()
    return (
        f"Drawing number: {drawing_number}",
        f"Part name: {match.group('name')}",
    )


def _pdf_metadata_text(metadata: Any, attribute: str, key: str) -> str | None:
    value = getattr(metadata, attribute, None)
    if not isinstance(value, str):
        try:
            value = metadata.get(key)
        except (AttributeError, TypeError):
            return None
    return value if isinstance(value, str) and value.strip() else None


def _extract_pdf_text_regions(
    page: Any,
    *,
    max_fragments: int,
) -> tuple[str, str, tuple[ParsedDrawingRegion, ...], bool]:
    """Keep PDF text-object coordinates without coupling the parser to one CAD exporter."""

    fragments: list[tuple[str, tuple[float, float, float, float]]] = []
    fragment_limit_exceeded = False
    try:
        from pypdf import mult

        media_box = page.mediabox
        page_width = float(media_box.width)
        page_height = float(media_box.height)

        def visit_text(
            text: str,
            current_matrix: list[float],
            text_matrix: list[float],
            font_dictionary: dict[str, Any] | None,
            font_size: float,
        ) -> None:
            nonlocal fragment_limit_exceeded
            del font_dictionary
            normalized = "\n".join(
                " ".join(line.strip().split())
                for line in text.splitlines()
                if line.strip()
            )
            if not normalized:
                return
            if len(fragments) >= max_fragments:
                fragment_limit_exceeded = True
                return
            matrix = mult(text_matrix, current_matrix)
            fragments.append(
                (
                    normalized,
                    _normalized_pdf_text_bbox(
                        matrix=matrix,
                        font_size=font_size,
                        text=normalized,
                        page_width=page_width,
                        page_height=page_height,
                    ),
                )
            )

        plain_text = page.extract_text(visitor_text=visit_text) or ""
    except (AttributeError, TypeError, ValueError):
        return (page.extract_text() or "", "", (), False)

    if fragment_limit_exceeded or not fragments:
        return plain_text, "", (), fragment_limit_exceeded
    lines: list[str] = []
    regions: list[ParsedDrawingRegion] = []
    for text, bbox in fragments:
        for line in text.splitlines():
            lines.append(line)
            regions.append(
                ParsedDrawingRegion(
                    line=len(lines),
                    text=line,
                    normalized_bbox=bbox,
                )
            )
    return plain_text, "\n".join(lines), tuple(regions), False


def _normalized_pdf_text_bbox(
    *,
    matrix: list[float],
    font_size: float,
    text: str,
    page_width: float,
    page_height: float,
) -> tuple[float, float, float, float]:
    x_scale = max(1.0, hypot(matrix[0], matrix[1]) * max(abs(font_size), 1.0))
    y_scale = max(1.0, hypot(matrix[2], matrix[3]) * max(abs(font_size), 1.0))
    raw_x = matrix[4] / page_width
    raw_y = (page_height - matrix[5] - y_scale) / page_height
    x = min(max(raw_x, 0.0), 1.0 - (1.0 / page_width))
    y = min(max(raw_y, 0.0), 1.0 - (1.0 / page_height))
    estimated_width = x_scale * max(len(text), 1) * 0.55 / page_width
    estimated_height = y_scale / page_height
    width = min(max(estimated_width, 1.0 / page_width), 1.0 - x)
    height = min(max(estimated_height, 1.0 / page_height), 1.0 - y)
    return x, y, width, height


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
            spatial_analysis_discarded=text_page.spatial_analysis_discarded,
        ),
        True,
    )


def _line_key(value: str) -> str:
    return "".join(char.casefold() for char in value if not char.isspace())
