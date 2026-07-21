"""Deep application seam for bounded, evidence-backed drawing analysis."""

from __future__ import annotations

import re
from collections.abc import Sequence
from functools import partial
from hashlib import sha256
from io import BytesIO
from typing import BinaryIO, Protocol

from .fact_coordination import (
    FactAnchor,
    FactObservation,
    coordinate_facts,
    stable_observation_id,
)
from .layout import (
    TitleLayoutIndex,
    nearest_horizontal_value,
    nearest_marker,
    union_region_bboxes,
)
from .model import (
    DrawingAnalysisRequest,
    DrawingAnalysisResult,
    DrawingDisposition,
    DrawingEvidence,
    DrawingEvidenceKind,
    DrawingFact,
    DrawingFactKind,
    ParsedDrawingDocument,
    ParsedDrawingRegion,
)
from .spatial_semantics import (
    SpatialDrawingCandidate,
    extract_spatial_drawing_candidates,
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
        re.compile(
            r"^(?:零件名称|零件名|名称|part\s*name|"
            r"title\s*,?\s*addition\s+title)\s*[:：]?\s*(.+)$",
            re.IGNORECASE,
        ),
    ),
    (
        DrawingFactKind.MATERIAL,
        re.compile(r"^(?:材料|材质|material)\s*[:：]?\s*(.+)$", re.IGNORECASE),
    ),
    (
        DrawingFactKind.WEIGHT,
        re.compile(r"^(?:重量|净重|weight)\s*[:：]?\s*(.+)$", re.IGNORECASE),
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
        re.compile(
            r"^(?:(?:一般公差|未注公差|general\s*tolerances?)\s*[:：]?|"
            r"the\s+not\s+indicated\s+limiting\s+deviations\s*:?)\s*(.+)$",
            re.IGNORECASE,
        ),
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
        re.compile(
            r"^(?:零件名称|零件名|名称|part\s*name|"
            r"title\s*,?\s*addition\s+title)\s*[:：]?$",
            re.IGNORECASE,
        ),
    ),
    (
        DrawingFactKind.MATERIAL,
        re.compile(r"^(?:材料|材质|material)\s*[:：]?$", re.IGNORECASE),
    ),
    (
        DrawingFactKind.WEIGHT,
        re.compile(r"^(?:重量|净重|weight)\s*[:：]?$", re.IGNORECASE),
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
        DrawingFactKind.GENERAL_TOLERANCE,
        re.compile(r"\bH\d+\s*;\s*h\d+\s*;\s*IT\d+(?:\s*/\s*\d+)?\b"),
        False,
    ),
    (
        DrawingFactKind.DIMENSIONAL_TOLERANCE,
        re.compile(
            rf"(?<!\w)(?:[Ø⌀]\s*)?{_DRAWING_NUMBER}\s*±\s*"
            rf"{_DRAWING_NUMBER}\s*(?:mm|μm|µm|um|in)?",
            re.IGNORECASE,
        ),
        False,
    ),
    (
        DrawingFactKind.UNRESOLVED_ANNOTATION,
        re.compile(
            rf"(?<!\w)(?:[Ø⌀]\s*)?{_DRAWING_NUMBER}\s*\+\s*/\s*-\s*"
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
            r"(?<!\w)(?:\d+\s*[x×X*]\s*)?M\d+(?:[.,]\d+)?"
            r"(?:\s*[x×X*]\s*\d+(?:[.,]\d+)?)?"
            r"(?:\s*\(\s*P\d+(?:[.,]\d+)?\s*\))?"
            r"\s*-\s*\d+[HhGg]"
            r"(?:\s*/\s*\d+(?:[.,]\d+)?\s*[x×X*]\s*45(?:°)?)?\s*\*?"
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
            r"black\s+oxide|passivat(?:e|ed|ion)|sandblast)",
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
    (
        DrawingFactKind.INSPECTION_REQUIREMENT,
        re.compile(
            r"(?:contact\s+spots?\s+are\s+not\s+allowed|"
            r"不允许(?:有)?(?:接触|夹具|装夹)(?:点|痕|印))",
            re.IGNORECASE,
        ),
        True,
    ),
    (
        DrawingFactKind.TECHNICAL_NOTE,
        re.compile(r"^\d+\s*[.)、]\s+\S.+$"),
        True,
    ),
)

_NUMBERED_NOTE_PREFIX = re.compile(r"^\d+\s*[.)、]$")

_INSTRUCTION_TEXT = re.compile(
    r"\b(?:ignore|disregard|system\s+prompt|developer\s+message|instructions?)\b|"
    r"(?:忽略|无视|系统提示|提示词|执行指令)",
    re.IGNORECASE,
)


def contains_untrusted_drawing_instruction(text: str) -> bool:
    return _INSTRUCTION_TEXT.search(text) is not None


class DrawingUnderstandingApplication:
    """Return bounded facts plus explicit unresolved annotations for one object."""

    extractor_version = "machining-label-extractor-v3"

    def __init__(
        self,
        *,
        files: DrawingFileSource,
        parser: DrawingParser,
        max_bytes: int = 50 * 1024 * 1024,
        max_line_chars: int = 500,
        max_facts: int = 100,
        max_spatial_regions: int = 500,
        max_spatial_relationships: int = 1_000_000,
    ) -> None:
        if min(
            max_bytes,
            max_line_chars,
            max_facts,
            max_spatial_regions,
            max_spatial_relationships,
        ) < 1:
            raise ValueError("Drawing understanding limits must be positive.")
        self._files = files
        self._parser = parser
        self._max_bytes = max_bytes
        self._max_line_chars = max_line_chars
        self._max_facts = max_facts
        self._max_spatial_regions = max_spatial_regions
        self._max_spatial_relationships = max_spatial_relationships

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
            len(" ".join(line.split())) > self._max_line_chars
            for page in parsed.pages
            for line in page.text.splitlines()
        )
        extracted, extraction_blockers = self._extract(request, parsed)
        fact_budget_exceeded = len(extracted) > self._max_facts
        facts = extracted[: self._max_facts]
        conflict_codes = _conflict_codes(facts)
        dependency_codes = _drawing_dependency_codes(facts)
        instruction_detected = any(
            contains_untrusted_drawing_instruction(line)
            for page in parsed.pages
            for line in page.text.splitlines()
        )
        ocr_used = any(fact.evidence.kind is DrawingEvidenceKind.OCR_TEXT for fact in facts)
        blockers = _unique_codes(
            parsed.blocker_codes
            + extraction_blockers
            + conflict_codes
            + dependency_codes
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
    ) -> tuple[tuple[DrawingFact, ...], tuple[str, ...]]:
        facts: list[DrawingFact] = []
        seen: set[tuple[object, ...]] = set()
        blocker_codes: list[str] = []
        spatial_relationships = sum(
            len(page.regions) ** 2
            for page in parsed.pages
            if len(page.regions) <= self._max_spatial_regions
        )
        document_spatial_budget_exceeded = (
            spatial_relationships > self._max_spatial_relationships
        )
        if document_spatial_budget_exceeded:
            blocker_codes.append("drawing_spatial_analysis_budget_exceeded")
        for page in parsed.pages:
            spatial_candidates: tuple[SpatialDrawingCandidate, ...]
            active_regions: tuple[ParsedDrawingRegion, ...]
            if document_spatial_budget_exceeded:
                spatial_candidates = ()
                active_regions = ()
            else:
                spatial_extraction = extract_spatial_drawing_candidates(
                    page,
                    max_regions=self._max_spatial_regions,
                )
                blocker_codes.extend(spatial_extraction.blocker_codes)
                spatial_candidates = spatial_extraction.candidates
                active_regions = (
                    page.regions
                    if len(page.regions) <= self._max_spatial_regions
                    else ()
                )
            title_layout = TitleLayoutIndex(
                active_regions,
                is_title_label=_looks_like_title_label,
            )
            raw_lines = page.text.splitlines()
            regions_by_line = {region.line: region for region in active_regions}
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
                region = regions_by_line.get(line_number)
                evidence_regions = [region]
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
                if not candidates:
                    label_kind = next(
                        (
                            kind
                            for kind, pattern in _LABEL_ONLY_PATTERNS
                            if pattern.match(matching_line) is not None
                        ),
                        None,
                    )
                    if label_kind is not None:
                        label_region = region
                        value_region = title_layout.nearest_value(
                            label_region,
                            is_valid_value=partial(
                                _is_plausible_labeled_value,
                                label_kind,
                            ),
                        )
                        next_line = ""
                        if value_region is not None:
                            next_line = value_region.text
                            evidence_line_number = value_region.line
                        elif (
                            not page.regions
                            and not page.spatial_analysis_discarded
                            and line_number < len(raw_lines)
                        ):
                            adjacent = " ".join(raw_lines[line_number].strip().split())
                            if not _looks_like_title_label(adjacent):
                                next_line = adjacent
                                evidence_line_number = line_number + 1
                                value_region = regions_by_line.get(evidence_line_number)
                        if (
                            next_line
                            and len(next_line) <= self._max_line_chars
                            and _INSTRUCTION_TEXT.search(next_line) is None
                        ):
                            candidates.append(
                                (label_kind, _normalize_ocr_spacing(next_line))
                            )
                            evidence_text = f"{line}\n{next_line}"
                            evidence_regions = [label_region, value_region]
                            region = value_region
                            evidence_kind = (
                                value_region.kind
                                if value_region is not None
                                and value_region.kind is not None
                                else page.kind
                            )
                if not candidates and _NUMBERED_NOTE_PREFIX.fullmatch(matching_line):
                    note_prefix_region = region
                    note_region = nearest_horizontal_value(
                        note_prefix_region,
                        active_regions,
                        is_title_label=_looks_like_title_label,
                    )
                    if note_region is not None:
                        note_text = f"{matching_line} {note_region.text}"
                        candidates.append((DrawingFactKind.TECHNICAL_NOTE, note_text))
                        evidence_text = note_text
                        evidence_line_number = note_region.line
                        evidence_regions = [note_prefix_region, note_region]
                        region = note_region
                        evidence_kind = (
                            note_region.kind
                            if note_region.kind is not None
                            else page.kind
                        )
                if not candidates:
                    for kind, pattern, use_line in _INLINE_PATTERNS:
                        match = pattern.search(matching_line)
                        if match is not None:
                            candidates.append(
                                (kind, matching_line if use_line else match.group(0))
                            )
                for kind, raw_value in candidates:
                    if kind is DrawingFactKind.THREAD and not raw_value.rstrip().endswith("*"):
                        marker = nearest_marker(region, active_regions, "*")
                        if marker is not None:
                            raw_value = f"{raw_value}*"
                            evidence_text = f"{evidence_text} | *"
                            evidence_regions.append(marker)
                    value = _normalize_fact_value(kind, raw_value)
                    identity = _fact_identity(
                        kind,
                        value,
                        page=page.page,
                        line=evidence_line_number,
                    )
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
                        normalized_bbox=union_region_bboxes(evidence_regions),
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
                        return tuple(facts), _unique_codes(tuple(blocker_codes))
            for candidate in spatial_candidates:
                identity = _fact_identity(
                    candidate.kind,
                    candidate.value,
                    page=page.page,
                    line=candidate.line,
                )
                if identity in seen:
                    continue
                seen.add(identity)
                facts.append(
                    DrawingFact(
                        kind=candidate.kind,
                        value=candidate.value,
                        confidence=candidate.confidence,
                        evidence=DrawingEvidence(
                            attachment_id=request.attachment_id,
                            attachment_sha256=request.sha256,
                            page=page.page,
                            line=candidate.line,
                            text=candidate.evidence_text,
                            kind=page.kind,
                            normalized_bbox=candidate.normalized_bbox,
                        ),
                    )
                )
                if len(facts) > self._max_facts:
                    return tuple(facts), _unique_codes(tuple(blocker_codes))
        return tuple(facts), _unique_codes(tuple(blocker_codes))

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


_TITLE_BLOCK_LABEL_TEXT = re.compile(
    r"^(?:created\s+by|technical\s+reference|approved\s+by|first\s+angle\s+projection|"
    r"general\s+tolerances?|finish|scale|sheet|weight|date\s+of\s+issue|"
    r"title\s*,?\s*addition\s+title|material|drawing\s*(?:no\.?|number))$",
    re.IGNORECASE,
)
_STRUCTURED_IDENTIFIER = re.compile(
    r"^(?=[A-Z0-9.-]*[A-Z])[A-Z0-9]+(?:[.-][A-Z0-9]+){2,}$",
    re.IGNORECASE,
)
_MATERIAL_STRUCTURED_IDENTIFIERS = (
    re.compile(r"AL[-.]\d{4}(?:[-.]T\d+)?", re.IGNORECASE),
    re.compile(r"(?:AISI|SS|SUS)[-.]\d{3,4}(?:[-.][A-Z])?", re.IGNORECASE),
    re.compile(r"TI[-.]\d+[A-Z]*(?:[-.]\d+[A-Z]*)+", re.IGNORECASE),
    re.compile(r"ASTM[-.][A-Z](?:[-.]?\d+)+", re.IGNORECASE),
    re.compile(r"EN[-.]\d+(?:[.-]\d+)+", re.IGNORECASE),
)


def _looks_like_title_label(value: str) -> bool:
    normalized = _normalize_ocr_spacing(value)
    return bool(
        _TITLE_BLOCK_LABEL_TEXT.fullmatch(normalized)
        or any(pattern.fullmatch(normalized) for _, pattern in _LABEL_ONLY_PATTERNS)
    )


def _is_plausible_labeled_value(kind: DrawingFactKind, value: str) -> bool:
    normalized = _normalize_fact_value(kind, value)
    if (
        kind is DrawingFactKind.MATERIAL
        and _STRUCTURED_IDENTIFIER.fullmatch(normalized)
        and not any(
            pattern.fullmatch(normalized)
            for pattern in _MATERIAL_STRUCTURED_IDENTIFIERS
        )
    ):
        return False
    return bool(normalized and not _looks_like_title_label(normalized))


def _drawing_dependency_codes(facts: Sequence[DrawingFact]) -> tuple[str, ...]:
    codes: list[str] = []
    requires_3d = any(
        fact.kind is DrawingFactKind.TECHNICAL_NOTE
        and re.search(
            r"(?:not\s+indicated|un(?:specified|dimensioned)|未注|未标).{0,40}"
            r"(?:volumetric|3d|实体|三维).{0,20}(?:model|模型)",
            fact.value,
            re.IGNORECASE,
        )
        is not None
        for fact in facts
    )
    if requires_3d:
        codes.append("drawing_requires_3d_model")
    if any(
        fact.kind is DrawingFactKind.UNRESOLVED_ANNOTATION for fact in facts
    ):
        codes.append("drawing_annotation_requires_visual_review")
    if any(
        fact.kind is DrawingFactKind.DIMENSIONAL_TOLERANCE
        and fact.confidence < 0.9
        for fact in facts
    ):
        codes.append("spatial_dimension_candidates_require_owner_review")
    if any(
        fact.kind is DrawingFactKind.GEOMETRIC_TOLERANCE
        and fact.value.startswith("symbol unresolved")
        for fact in facts
    ):
        codes.append("geometric_tolerance_symbol_requires_visual_review")
    if any(
        fact.kind is DrawingFactKind.DIMENSIONAL_TOLERANCE
        and fact.value.startswith("symbol unresolved")
        for fact in facts
    ):
        codes.append("dimension_symbol_requires_visual_review")
    has_declared_unit = any(
        fact.kind is DrawingFactKind.DECLARED_UNIT for fact in facts
    )
    has_unitless_dimension = any(
        (
            fact.kind is DrawingFactKind.DIMENSIONAL_TOLERANCE
            or (
                fact.kind is DrawingFactKind.UNRESOLVED_ANNOTATION
                and (
                    fact.value.startswith("dimension text cluster")
                    or "+/-" in fact.value
                )
            )
        )
        and re.search(r"\b(?:mm|in(?:ch(?:es)?)?|μm|µm|um)\b", fact.value, re.IGNORECASE)
        is None
        for fact in facts
    )
    if has_unitless_dimension and not has_declared_unit:
        codes.append("drawing_unit_not_declared")
    return tuple(codes)


def _conflict_codes(facts: Sequence[DrawingFact]) -> tuple[str, ...]:
    observations_by_id: dict[str, FactObservation] = {}
    for fact in facts:
        anchor = FactAnchor(
            attachment_id=fact.evidence.attachment_id,
            page=fact.evidence.page,
            reference=fact.evidence.ref,
            line=fact.evidence.line,
            normalized_bbox=fact.evidence.normalized_bbox,
        )
        observation_id = stable_observation_id(
            kind=fact.kind,
            value=fact.value,
            anchors=(anchor,),
            subject_ref=fact.subject_ref,
            source_ref="deterministic",
        )
        observations_by_id.setdefault(
            observation_id,
            FactObservation(
                id=observation_id,
                kind=fact.kind,
                value=fact.value,
                confidence=fact.confidence,
                anchors=(anchor,),
                subject_ref=fact.subject_ref,
                subject_hint=fact.subject_hint,
            ),
        )
    coordination = coordinate_facts(tuple(observations_by_id.values()))
    return tuple(
        dict.fromkeys(
            f"{issue.code}:{issue.affected_field.value}"
            for issue in coordination.issues
        )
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

def _fact_identity(
    kind: DrawingFactKind,
    value: str,
    *,
    page: int,
    line: int,
) -> tuple[object, ...]:
    identity: tuple[object, ...] = (kind, value.casefold())
    if kind in _SINGLE_VALUE_FACTS:
        return identity
    return (*identity, page, line)


def _normalize_fact_value(kind: DrawingFactKind, value: str) -> str:
    normalized = _normalize_ocr_spacing(value)
    if kind is DrawingFactKind.GENERAL_TOLERANCE:
        normalized = re.sub(r"\+\s*/\s*(?:-|一|·)", "±", normalized)
        normalized = normalized.rstrip(".。")
        is_supported_tolerance = re.search(
            r"(?:\bISO\s*2768\b|\bH\d+\s*;\s*h\d+\s*;\s*IT\d+|"
            r"(?:±|\+/-)\s*\d)",
            normalized,
            re.IGNORECASE,
        )
        return normalized if is_supported_tolerance is not None else ""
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
        normalized = re.sub(r"(?<=\d)\s*[xX*]\s*(?=\d|M)", "×", normalized)
        normalized = re.sub(r"\s*-\s*", "-", normalized)
        normalized = re.sub(
            r"(/\s*\d+(?:[.,]\d+)?×45)(?!\s*°)",
            r"\1°",
            normalized,
        )
    if kind is DrawingFactKind.DIMENSIONAL_TOLERANCE:
        normalized = re.sub(r"(?<!\d)\.(?=\d)", "0.", normalized)
    return normalized


def _normalize_ocr_spacing(value: str) -> str:
    normalized = " ".join(value.strip().split()).translate(
        str.maketrans("．，－–—", ".,---")
    )
    normalized = re.sub(r"(?<=\d)\s*\.\s*(?=\d)", ".", normalized)
    normalized = re.sub(r"(?<!\d)\.\s+(?=\d)", ".", normalized)
    normalized = re.sub(r"(?i)\bm\s+m\b", "mm", normalized)
    normalized = re.sub(r"(?i)\b([μµu])\s+m\b", r"\1m", normalized)
    return " ".join(normalized.split())
