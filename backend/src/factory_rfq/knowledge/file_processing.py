from __future__ import annotations

import csv
import json
from collections.abc import Sequence
from dataclasses import dataclass
from io import BytesIO, StringIO
from pathlib import PurePath
from typing import BinaryIO, Protocol
from xml.etree import ElementTree

from .model import (
    ClaimedKnowledgeJob,
    KnowledgeCategory,
    KnowledgeChunkDraft,
    KnowledgeProcessingPlan,
    SourceLocator,
    StructuredFactDraft,
)

_ARCHIVE_ONLY_EXTENSIONS = frozenset(
    {
        ".step",
        ".stp",
        ".iges",
        ".igs",
        ".dwg",
        ".dxf",
        ".stl",
        ".nc",
        ".cnc",
        ".gcode",
        ".tap",
    }
)
_OCR_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"})
_TEXT_EXTENSIONS = frozenset({".txt", ".md", ".markdown"})


class KnowledgeFileSource(Protocol):
    def open_read(self, storage_key: str): ...  # type: ignore[no-untyped-def]


class TextEmbedder(Protocol):
    model_id: str
    dimensions: int

    def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]: ...


class KnowledgeAnalyzer(Protocol):
    model_id: str

    def analyze(
        self,
        *,
        category: KnowledgeCategory,
        sections: tuple[ParsedSection, ...],
    ) -> KnowledgeAnalysis: ...


@dataclass(frozen=True, slots=True)
class ParsedSection:
    content: str
    source: SourceLocator


@dataclass(frozen=True, slots=True)
class ParsedKnowledgeDocument:
    disposition: str
    parser_version: str
    sections: tuple[ParsedSection, ...]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class KnowledgeAnalysis:
    fine_categories: tuple[str, ...]
    rag_section_indexes: tuple[int, ...]
    structured_facts: tuple[StructuredFactDraft, ...]
    warnings: tuple[str, ...] = ()


class UniversalDocumentParser:
    """Converts supported office formats into bounded, source-addressable text."""

    def __init__(self, *, max_bytes: int = 25 * 1024 * 1024) -> None:
        self._max_bytes = max_bytes

    def parse(self, *, filename: str, stream: BinaryIO) -> ParsedKnowledgeDocument:
        extension = PurePath(filename).suffix.lower()
        if extension in _ARCHIVE_ONLY_EXTENSIONS:
            return ParsedKnowledgeDocument("archive_only", "archive-v1", ())
        if extension in _OCR_EXTENSIONS:
            return ParsedKnowledgeDocument("ocr_required", "image-v1", ())
        data = stream.read(self._max_bytes + 1)
        if len(data) > self._max_bytes:
            raise ValueError(f"Document exceeds the {self._max_bytes}-byte parsing limit.")
        if extension == ".pdf":
            return self._parse_pdf(data)
        if extension == ".docx":
            return self._parse_docx(data)
        if extension == ".xlsx":
            return self._parse_xlsx(data)
        if extension in {".csv", ".tsv"}:
            return self._parse_delimited(data, delimiter="\t" if extension == ".tsv" else None)
        if extension in _TEXT_EXTENSIONS:
            return self._parse_text(data, parser_version=f"{extension.lstrip('.')}-v1")
        if extension == ".json":
            return self._parse_json(data)
        if extension == ".xml":
            return self._parse_xml(data)
        return ParsedKnowledgeDocument(
            "archive_only",
            "unsupported-v1",
            (),
            ("unsupported_format",),
        )

    def _parse_text(self, data: bytes, *, parser_version: str) -> ParsedKnowledgeDocument:
        text = _decode_text(data)
        content = _clean_text(text)
        sections = (
            (
                ParsedSection(
                    content=content,
                    source=SourceLocator(
                        line_start=1,
                        line_end=max(1, len(text.splitlines())),
                    ),
                ),
            )
            if content
            else ()
        )
        return ParsedKnowledgeDocument("parsed", parser_version, sections)

    def _parse_delimited(
        self,
        data: bytes,
        *,
        delimiter: str | None,
    ) -> ParsedKnowledgeDocument:
        text = _decode_text(data)
        sample = text[:4096]
        resolved_delimiter = delimiter
        if resolved_delimiter is None:
            try:
                resolved_delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
            except csv.Error:
                resolved_delimiter = ","
        rows = tuple(csv.reader(StringIO(text), delimiter=resolved_delimiter))
        normalized = "\n".join("\t".join(cell.strip() for cell in row) for row in rows)
        sections = (
            (
                ParsedSection(
                    content=_clean_text(normalized),
                    source=SourceLocator(line_start=1, line_end=max(1, len(rows))),
                ),
            )
            if normalized.strip()
            else ()
        )
        return ParsedKnowledgeDocument("parsed", "delimited-v1", sections)

    def _parse_pdf(self, data: bytes) -> ParsedKnowledgeDocument:
        try:
            from pypdf import PdfReader
        except ImportError as error:  # pragma: no cover - deployment dependency
            raise RuntimeError("PDF parsing requires the knowledge dependency group.") from error
        sections = tuple(
            ParsedSection(_clean_text(text), SourceLocator(page=page_number))
            for page_number, page in enumerate(PdfReader(BytesIO(data)).pages, start=1)
            if (text := (page.extract_text() or "").strip())
        )
        if not sections:
            return ParsedKnowledgeDocument("ocr_required", "pdf-v1", (), ("no_pdf_text",))
        return ParsedKnowledgeDocument("parsed", "pdf-v1", sections)

    def _parse_docx(self, data: bytes) -> ParsedKnowledgeDocument:
        try:
            from docx import Document  # type: ignore[import-not-found]
        except ImportError as error:  # pragma: no cover - deployment dependency
            raise RuntimeError("DOCX parsing requires the knowledge dependency group.") from error
        document = Document(BytesIO(data))
        paragraphs = [paragraph.text.strip() for paragraph in document.paragraphs]
        for table in document.tables:
            paragraphs.extend(
                "\t".join(cell.text.strip() for cell in row.cells) for row in table.rows
            )
        text = _clean_text("\n".join(item for item in paragraphs if item))
        sections = (ParsedSection(text, SourceLocator(section="document")),) if text else ()
        return ParsedKnowledgeDocument("parsed", "docx-v1", sections)

    def _parse_xlsx(self, data: bytes) -> ParsedKnowledgeDocument:
        try:
            from openpyxl import load_workbook  # type: ignore[import-untyped]
            from openpyxl.utils import get_column_letter  # type: ignore[import-untyped]
        except ImportError as error:  # pragma: no cover - deployment dependency
            raise RuntimeError("XLSX parsing requires the knowledge dependency group.") from error
        workbook = load_workbook(BytesIO(data), read_only=True, data_only=True)
        sections: list[ParsedSection] = []
        try:
            for sheet in workbook.worksheets:
                rows = [
                    "\t".join("" if value is None else str(value).strip() for value in row)
                    for row in sheet.iter_rows(values_only=True)
                ]
                content = _clean_text("\n".join(row for row in rows if row.strip("\t ")))
                if content:
                    sections.append(
                        ParsedSection(
                            content,
                            SourceLocator(
                                sheet=sheet.title,
                                cell_range=f"A1:{get_column_letter(sheet.max_column)}{sheet.max_row}",
                            ),
                        )
                    )
        finally:
            workbook.close()
        return ParsedKnowledgeDocument("parsed", "xlsx-v1", tuple(sections))

    def _parse_json(self, data: bytes) -> ParsedKnowledgeDocument:
        value = json.loads(_decode_text(data))
        text = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)
        return ParsedKnowledgeDocument(
            "parsed",
            "json-v1",
            (ParsedSection(text, SourceLocator(section="json-root")),),
            ("restricted_structured_parse",),
        )

    def _parse_xml(self, data: bytes) -> ParsedKnowledgeDocument:
        if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
            raise ValueError("XML document type and entity declarations are not allowed.")
        root = ElementTree.fromstring(data)
        content = _clean_text("\n".join(text for text in root.itertext() if text.strip()))
        sections = (ParsedSection(content, SourceLocator(section=root.tag)),) if content else ()
        return ParsedKnowledgeDocument(
            "parsed",
            "xml-v1",
            sections,
            ("restricted_structured_parse",),
        )


class KnowledgeFileProcessor:
    def __init__(
        self,
        *,
        files: KnowledgeFileSource,
        parser: UniversalDocumentParser,
        analyzer: KnowledgeAnalyzer | None,
        embedder: TextEmbedder,
        chunk_chars: int = 1200,
        chunk_overlap: int = 120,
    ) -> None:
        self._files = files
        self._parser = parser
        self._analyzer = analyzer
        self._embedder = embedder
        self._chunk_chars = chunk_chars
        self._chunk_overlap = chunk_overlap

    def process(self, document: ClaimedKnowledgeJob) -> KnowledgeProcessingPlan:
        with self._files.open_read(document.file.storage_key) as stream:
            parsed = self._parser.parse(filename=document.file.filename, stream=stream)
        if parsed.disposition != "parsed":
            return KnowledgeProcessingPlan(
                disposition=parsed.disposition,
                fine_categories=(),
                parser_version=parsed.parser_version,
                analyzer_model="none",
                prompt_version="none",
                chunks=(),
                structured_facts=(),
                warnings=parsed.warnings,
                embedding_model=None,
                embedding_dimensions=None,
            )

        if document.cloud_ai_allowed and self._analyzer is not None:
            analysis = self._analyzer.analyze(
                category=document.category,
                sections=parsed.sections,
            )
            analyzer_model = getattr(self._analyzer, "model_id", "deepseek-v4-flash")
            prompt_version = "knowledge-extraction-v1"
        else:
            reason = (
                "cloud_ai_disabled" if not document.cloud_ai_allowed else "cloud_ai_unconfigured"
            )
            analysis = KnowledgeAnalysis(
                fine_categories=(document.category.value,),
                rag_section_indexes=tuple(range(len(parsed.sections))),
                structured_facts=(),
                warnings=(reason,),
            )
            analyzer_model = "none"
            prompt_version = "none"

        selected = tuple(
            parsed.sections[index]
            for index in analysis.rag_section_indexes
            if 0 <= index < len(parsed.sections)
        )
        chunk_sections = tuple(
            chunk
            for section in selected
            for chunk in _chunks(
                section,
                chunk_chars=self._chunk_chars,
                overlap=self._chunk_overlap,
            )
        )
        embeddings = self._embedder.embed(tuple(section.content for section in chunk_sections))
        if len(embeddings) != len(chunk_sections):
            raise ValueError("Embedding result count does not match knowledge chunks.")
        chunks = tuple(
            KnowledgeChunkDraft(section.content, section.source, tuple(embedding))
            for section, embedding in zip(chunk_sections, embeddings, strict=True)
        )
        return KnowledgeProcessingPlan(
            disposition="parsed",
            fine_categories=analysis.fine_categories,
            parser_version=parsed.parser_version,
            analyzer_model=analyzer_model,
            prompt_version=prompt_version,
            chunks=chunks,
            structured_facts=analysis.structured_facts,
            warnings=parsed.warnings + analysis.warnings,
            embedding_model=self._embedder.model_id,
            embedding_dimensions=self._embedder.dimensions,
        )


def _chunks(
    section: ParsedSection,
    *,
    chunk_chars: int,
    overlap: int,
) -> Sequence[ParsedSection]:
    content = section.content.strip()
    if not content:
        return ()
    if chunk_chars <= overlap or overlap < 0:
        raise ValueError("Chunk size must be larger than a non-negative overlap.")
    chunks: list[ParsedSection] = []
    start = 0
    while start < len(content):
        end = min(start + chunk_chars, len(content))
        if end < len(content):
            newline = content.rfind("\n", start, end)
            if newline > start + chunk_chars // 2:
                end = newline
        chunks.append(ParsedSection(content[start:end].strip(), section.source))
        if end == len(content):
            break
        start = end - overlap
    return chunks


def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("Text document is neither UTF-8 nor GB18030 encoded.")


def _clean_text(value: str) -> str:
    return "\n".join(line.rstrip() for line in value.replace("\x00", "").splitlines()).strip()
