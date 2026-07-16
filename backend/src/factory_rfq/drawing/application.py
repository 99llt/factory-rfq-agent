"""Deep application seam for bounded, evidence-backed drawing analysis."""

from __future__ import annotations

import re
from collections.abc import Sequence
from hashlib import sha256
from io import BytesIO
from typing import BinaryIO, Protocol

from .model import (
    DrawingAnalysisRequest,
    DrawingAnalysisResult,
    DrawingDisposition,
    DrawingEvidence,
    DrawingEvidenceKind,
    DrawingFact,
    DrawingFactKind,
    ParsedDrawingDocument,
)


class DrawingFileSource(Protocol):
    def open_read(self, storage_key: str): ...  # type: ignore[no-untyped-def]


class DrawingParser(Protocol):
    def parse(
        self,
        *,
        filename: str,
        media_type: str,
        stream: BinaryIO,
    ) -> ParsedDrawingDocument: ...


_LABEL_PATTERNS: tuple[tuple[DrawingFactKind, re.Pattern[str]], ...] = (
    (
        DrawingFactKind.DRAWING_NUMBER,
        re.compile(
            r"^(?:图号|图纸编号|drawing\s*(?:no\.?|number)|dwg\s*no\.?)\s*[:：#]?\s*(.+)$",
            re.IGNORECASE,
        ),
    ),
    (
        DrawingFactKind.REVISION,
        re.compile(r"^(?:版本|版次|revision|rev\.?)\s*[:：#]?\s*(.+)$", re.IGNORECASE),
    ),
    (
        DrawingFactKind.PART_NAME,
        re.compile(r"^(?:零件名称|零件名|名称|part\s*name)\s*[:：]?\s*(.+)$", re.IGNORECASE),
    ),
    (
        DrawingFactKind.MATERIAL,
        re.compile(r"^(?:材料|材质|material)\s*[:：]?\s*(.+)$", re.IGNORECASE),
    ),
    (
        DrawingFactKind.DECLARED_UNIT,
        re.compile(
            r"^(?:\d+\s*[.)、]\s*)?(?:单位|units?)\s*[:：]?\s*(.+)$",
            re.IGNORECASE,
        ),
    ),
    (
        DrawingFactKind.GENERAL_TOLERANCE,
        re.compile(r"^(?:一般公差|未注公差|general\s*tolerance)\s*[:：]?\s*(.+)$", re.IGNORECASE),
    ),
    (
        DrawingFactKind.SURFACE_ROUGHNESS,
        re.compile(r"^(?:表面粗糙度|粗糙度|surface\s*roughness)\s*[:：]?\s*(.+)$", re.IGNORECASE),
    ),
    (
        DrawingFactKind.THREAD,
        re.compile(r"^(?:螺纹|thread)\s*[:：]?\s*(.+)$", re.IGNORECASE),
    ),
    (
        DrawingFactKind.SURFACE_TREATMENT,
        re.compile(
            r"^(?:表面处理|表处|surface\s*(?:finish|treatment))\s*[:：]?\s*(.+)$",
            re.IGNORECASE,
        ),
    ),
    (
        DrawingFactKind.HEAT_TREATMENT,
        re.compile(r"^(?:热处理|heat\s*treatment)\s*[:：]?\s*(.+)$", re.IGNORECASE),
    ),
    (
        DrawingFactKind.INSPECTION_REQUIREMENT,
        re.compile(r"^(?:检验要求|检测要求|inspection)\s*[:：]?\s*(.+)$", re.IGNORECASE),
    ),
)

_LABEL_ONLY_PATTERNS: tuple[tuple[DrawingFactKind, re.Pattern[str]], ...] = (
    (
        DrawingFactKind.DRAWING_NUMBER,
        re.compile(
            r"^(?:图号|图纸编号|drawing\s*(?:no\.?|number)|dwg\s*no\.?)\s*[:：#]?$",
            re.IGNORECASE,
        ),
    ),
    (
        DrawingFactKind.REVISION,
        re.compile(r"^(?:版本|版次|revision|rev\.?)\s*[:：#]?$", re.IGNORECASE),
    ),
    (
        DrawingFactKind.PART_NAME,
        re.compile(r"^(?:零件名称|零件名|名称|part\s*name)\s*[:：]?$", re.IGNORECASE),
    ),
    (
        DrawingFactKind.MATERIAL,
        re.compile(r"^(?:材料|材质|material)\s*[:：]?$", re.IGNORECASE),
    ),
    (
        DrawingFactKind.DECLARED_UNIT,
        re.compile(
            r"^(?:\d+\s*[.)、]\s*)?(?:单位|units?)\s*[:：]?$",
            re.IGNORECASE,
        ),
    ),
    (
        DrawingFactKind.GENERAL_TOLERANCE,
        re.compile(r"^(?:一般公差|未注公差|general\s*tolerance)\s*[:：]?$", re.IGNORECASE),
    ),
    (
        DrawingFactKind.SURFACE_ROUGHNESS,
        re.compile(r"^(?:表面粗糙度|粗糙度|surface\s*roughness)\s*[:：]?$", re.IGNORECASE),
    ),
    (
        DrawingFactKind.THREAD,
        re.compile(r"^(?:螺纹|thread)\s*[:：]?$", re.IGNORECASE),
    ),
    (
        DrawingFactKind.SURFACE_TREATMENT,
        re.compile(r"^(?:表面处理|表处|surface\s*(?:finish|treatment))\s*[:：]?$", re.IGNORECASE),
    ),
    (
        DrawingFactKind.HEAT_TREATMENT,
        re.compile(r"^(?:热处理|heat\s*treatment)\s*[:：]?$", re.IGNORECASE),
    ),
)

_DRAWING_NUMBER = r"(?:\d+(?:[.,]\d+)?|[.,]\d+)"


_INLINE_PATTERNS: tuple[tuple[DrawingFactKind, re.Pattern[str], bool], ...] = (
    (
        DrawingFactKind.GENERAL_TOLERANCE,
        re.compile(r"\bISO\s*2768\s*[-–—]?\s*[A-Za-z]{1,4}\b", re.IGNORECASE),
        False,
    ),
    (
        DrawingFactKind.DIMENSIONAL_TOLERANCE,
        re.compile(
            rf"(?<!\w)(?:[Ø⌀]\s*)?{_DRAWING_NUMBER}\s*(?:±|\+/-)\s*"
            rf"{_DRAWING_NUMBER}\s*(?:mm|μm|µm|um|in)?",
            re.IGNORECASE,
        ),
        False,
    ),
    (
        DrawingFactKind.SURFACE_ROUGHNESS,
        re.compile(r"\b(?:Ra|Rz|Rq)\s*[:=]?\s*\d+(?:[.,]\d+)?\s*(?:μm|µm|um)?", re.IGNORECASE),
        False,
    ),
    (
        DrawingFactKind.THREAD,
        re.compile(
            r"\bM\d+(?:[.,]\d+)?\s*[x×X*]\s*\d+(?:[.,]\d+)?(?:\s*-\s*\d+[HhGg])?\b"
        ),
        False,
    ),
    (
        DrawingFactKind.GEOMETRIC_TOLERANCE,
        re.compile(
            r"(?:位置度|平面度|直线度|圆度|圆柱度|垂直度|平行度|同轴度|对称度|"
            r"position|flatness|straightness|cylindricity|perpendicularity|parallelism|concentricity)",
            re.IGNORECASE,
        ),
        True,
    ),
    (
        DrawingFactKind.SURFACE_TREATMENT,
        re.compile(
            r"(?:阳极氧化|发黑|镀(?:锌|镍|铬)|anodiz(?:e|ed|ing)|"
            r"black\s+oxide|passivat(?:e|ed|ion))",
            re.IGNORECASE,
        ),
        True,
    ),
    (
        DrawingFactKind.HEAT_TREATMENT,
        re.compile(
            r"(?:热处理|淬火|调质|退火|正火|渗碳|氮化|"
            r"heat\s+treat|quench|anneal|nitrid)",
            re.IGNORECASE,
        ),
        True,
    ),
)

_INSTRUCTION_TEXT = re.compile(
    r"\b(?:ignore|disregard|system\s+prompt|developer\s+message|instructions?)\b|"
    r"(?:忽略|无视|系统提示|提示词|执行指令)",
    re.IGNORECASE,
)


class DrawingUnderstandingApplication:
    """Reads one accepted immutable object and returns only verified candidates."""

    extractor_version = "machining-label-extractor-v1"

    def __init__(
        self,
        *,
        files: DrawingFileSource,
        parser: DrawingParser,
        max_bytes: int = 50 * 1024 * 1024,
        max_line_chars: int = 500,
        max_facts: int = 100,
    ) -> None:
        if max_bytes < 1 or max_line_chars < 1 or max_facts < 1:
            raise ValueError("Drawing understanding limits must be positive.")
        self._files = files
        self._parser = parser
        self._max_bytes = max_bytes
        self._max_line_chars = max_line_chars
        self._max_facts = max_facts

    def analyze(self, request: DrawingAnalysisRequest) -> DrawingAnalysisResult:
        try:
            with self._files.open_read(request.storage_key) as stream:
                data = stream.read(self._max_bytes + 1)
        except Exception:
            return self._failed(request, "drawing_file_read_failed")
        if len(data) > self._max_bytes:
            return self._failed(request, "drawing_parse_size_limit_exceeded")
        if len(data) != request.size_bytes:
            return self._failed(request, "attachment_size_mismatch")
        if sha256(data).hexdigest() != request.sha256:
            return self._failed(request, "attachment_sha256_mismatch")

        try:
            parsed = self._parser.parse(
                filename=request.filename,
                media_type=request.media_type,
                stream=BytesIO(data),
            )
        except Exception:
            return self._failed(request, "drawing_parser_failed")

        if parsed.disposition != "parsed":
            disposition = {
                "unsupported": DrawingDisposition.UNSUPPORTED,
                "failed": DrawingDisposition.FAILED,
            }.get(parsed.disposition, DrawingDisposition.REVIEW_REQUIRED)
            return DrawingAnalysisResult(
                attachment_id=request.attachment_id,
                attachment_sha256=request.sha256,
                disposition=disposition,
                facts=(),
                blocker_codes=parsed.blocker_codes or ("drawing_review_required",),
                warnings=parsed.warnings,
                parser_version=parsed.parser_version,
                pages_processed=parsed.total_pages or len(parsed.pages),
            )

        text_budget_exceeded = any(
            len(line) > self._max_line_chars
            for page in parsed.pages
            for line in page.text.splitlines()
        )
        extracted = self._extract(request, parsed)
        fact_budget_exceeded = len(extracted) > self._max_facts
        facts = extracted[: self._max_facts]
        conflict_codes = _conflict_codes(facts)
        instruction_detected = any(
            _INSTRUCTION_TEXT.search(line) is not None
            for page in parsed.pages
            for line in page.text.splitlines()
        )
        ocr_used = any(fact.evidence.kind is DrawingEvidenceKind.OCR_TEXT for fact in facts)
        blockers = _unique_codes(
            parsed.blocker_codes
            + conflict_codes
            + (("drawing_instruction_text_detected",) if instruction_detected else ())
            + (
                ("drawing_text_budget_exceeded",)
                if text_budget_exceeded or fact_budget_exceeded
                else ()
            )
            + (("ocr_facts_require_owner_review",) if ocr_used else ())
            + (("no_machining_facts_detected",) if not facts else ())
        )
        return DrawingAnalysisResult(
            attachment_id=request.attachment_id,
            attachment_sha256=request.sha256,
            disposition=(
                DrawingDisposition.REVIEW_REQUIRED
                if blockers
                else DrawingDisposition.ANALYZED
            ),
            facts=facts,
            blocker_codes=blockers,
            warnings=_unique_codes(parsed.warnings),
            parser_version=f"{parsed.parser_version}+{self.extractor_version}",
            pages_processed=parsed.total_pages or len(parsed.pages),
        )

    def _extract(
        self,
        request: DrawingAnalysisRequest,
        parsed: ParsedDrawingDocument,
    ) -> tuple[DrawingFact, ...]:
        facts: list[DrawingFact] = []
        seen: set[tuple[DrawingFactKind, str]] = set()
        for page in parsed.pages:
            raw_lines = page.text.splitlines()
            for line_number, raw_line in enumerate(raw_lines, start=1):
                line = " ".join(raw_line.strip().split())
                if (
                    not line
                    or len(line) > self._max_line_chars
                    or _INSTRUCTION_TEXT.search(line) is not None
                ):
                    continue
                matching_line = _normalize_ocr_spacing(line)
                evidence_text = line
                evidence_line_number = line_number
                region = next(
                    (item for item in page.regions if item.line == line_number),
                    None,
                )
                evidence_kind = (
                    region.kind
                    if region is not None and region.kind is not None
                    else page.kind
                )
                candidates: list[tuple[DrawingFactKind, str]] = []
                for kind, pattern in _LABEL_PATTERNS:
                    match = pattern.match(matching_line)
                    if match is None:
                        continue
                    candidates.append((kind, match.group(1).strip().rstrip(";；")))
                    break
                if not candidates and line_number < len(raw_lines):
                    next_line = " ".join(raw_lines[line_number].strip().split())
                    if (
                        next_line
                        and len(next_line) <= self._max_line_chars
                        and _INSTRUCTION_TEXT.search(next_line) is None
                    ):
                        for kind, pattern in _LABEL_ONLY_PATTERNS:
                            if pattern.match(matching_line) is not None:
                                candidates.append((kind, _normalize_ocr_spacing(next_line)))
                                evidence_text = f"{line}\n{next_line}"
                                evidence_line_number = line_number + 1
                                value_region = next(
                                    (
                                        item
                                        for item in page.regions
                                        if item.line == evidence_line_number
                                    ),
                                    None,
                                )
                                region = value_region
                                evidence_kind = (
                                    value_region.kind
                                    if value_region is not None
                                    and value_region.kind is not None
                                    else page.kind
                                )
                                break
                if not candidates:
                    for kind, pattern, use_line in _INLINE_PATTERNS:
                        match = pattern.search(matching_line)
                        if match is not None:
                            candidates.append(
                                (kind, matching_line if use_line else match.group(0))
                            )
                for kind, raw_value in candidates:
                    value = _normalize_fact_value(kind, raw_value)
                    identity = (kind, value.casefold())
                    if not value or identity in seen:
                        continue
                    seen.add(identity)
                    evidence = DrawingEvidence(
                        attachment_id=request.attachment_id,
                        attachment_sha256=request.sha256,
                        page=page.page,
                        line=evidence_line_number,
                        text=evidence_text,
                        kind=evidence_kind,
                        normalized_bbox=(
                            region.normalized_bbox if region is not None else None
                        ),
                    )
                    facts.append(
                        DrawingFact(
                            kind=kind,
                            value=value,
                            confidence=(
                                region.confidence
                                if region is not None and region.confidence is not None
                                else (
                                    0.72
                                    if evidence_kind is DrawingEvidenceKind.OCR_TEXT
                                    else 0.98
                                )
                            ),
                            evidence=evidence,
                        )
                    )
                    if len(facts) > self._max_facts:
                        return tuple(facts)
        return tuple(facts)

    @staticmethod
    def _failed(
        request: DrawingAnalysisRequest,
        blocker_code: str,
    ) -> DrawingAnalysisResult:
        return DrawingAnalysisResult(
            attachment_id=request.attachment_id,
            attachment_sha256=request.sha256,
            disposition=DrawingDisposition.FAILED,
            facts=(),
            blocker_codes=(blocker_code,),
            warnings=(),
            parser_version="none",
        )


def _conflict_codes(facts: Sequence[DrawingFact]) -> tuple[str, ...]:
    values: dict[DrawingFactKind, set[str]] = {}
    for fact in facts:
        values.setdefault(fact.kind, set()).add(fact.value.casefold())
    return tuple(
        f"drawing_fact_conflict:{kind.value}"
        for kind in _SINGLE_VALUE_FACTS
        if len(values.get(kind, ())) > 1
    )


def _unique_codes(codes: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(codes))


_SINGLE_VALUE_FACTS = (
    DrawingFactKind.DRAWING_NUMBER,
    DrawingFactKind.REVISION,
    DrawingFactKind.PART_NAME,
    DrawingFactKind.MATERIAL,
    DrawingFactKind.DECLARED_UNIT,
    DrawingFactKind.GENERAL_TOLERANCE,
)


def _normalize_fact_value(kind: DrawingFactKind, value: str) -> str:
    normalized = _normalize_ocr_spacing(value)
    if kind is DrawingFactKind.REVISION:
        compact = re.sub(r"\s+", "", normalized)
        return compact.upper() if re.fullmatch(r"[A-Za-z0-9]{1,4}", compact) else ""
    if kind is DrawingFactKind.DECLARED_UNIT:
        compact = re.sub(r"[\s._-]+", "", normalized).upper()
        if compact in {"IN", "INCH", "INCHES", "1N", "1NCH", "1NCHES"}:
            return "INCHES"
        if compact in {"MM", "MILLIMETER", "MILLIMETERS", "毫米"}:
            return "mm"
        return normalized
    if kind in {DrawingFactKind.MATERIAL, DrawingFactKind.DRAWING_NUMBER}:
        normalized = re.sub(r"(?<=\w)\s*[·•∙一]\s*(?=\w)", "-", normalized)
        normalized = re.sub(r"\s*-\s*", "-", normalized)
    if kind is DrawingFactKind.THREAD:
        normalized = re.sub(r"(?<=\d)\s*[xX*]\s*(?=\d)", "×", normalized)
        normalized = re.sub(r"\s*-\s*", "-", normalized)
    if kind is DrawingFactKind.DIMENSIONAL_TOLERANCE:
        normalized = re.sub(r"(?<!\d)\.(?=\d)", "0.", normalized)
    return normalized


def _normalize_ocr_spacing(value: str) -> str:
    normalized = " ".join(value.strip().split()).translate(
        str.maketrans("．，－–—", ".,---")
    )
    normalized = re.sub(r"(?<=\d)\s*\.\s*(?=\d)", ".", normalized)
    normalized = re.sub(r"(?<!\d)\.\s+(?=\d)", ".", normalized)
    normalized = re.sub(r"\+\s*/\s*(?:-|一|·)", "±", normalized)
    normalized = re.sub(r"(?i)\bm\s+m\b", "mm", normalized)
    normalized = re.sub(r"(?i)\b([μµu])\s+m\b", r"\1m", normalized)
    return " ".join(normalized.split())
