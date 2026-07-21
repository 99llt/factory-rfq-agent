"""Stable contracts for evidence-backed machining drawing understanding."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from re import fullmatch


class DrawingDisposition(StrEnum):
    """Fail-closed outcome of one immutable attachment analysis."""

    ANALYZED = "analyzed"
    REVIEW_REQUIRED = "review_required"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"


class DrawingFactKind(StrEnum):
    DRAWING_NUMBER = "drawing_number"
    REVISION = "revision"
    PART_NAME = "part_name"
    MATERIAL = "material"
    WEIGHT = "weight"
    DECLARED_UNIT = "declared_unit"
    GENERAL_TOLERANCE = "general_tolerance"
    DIMENSIONAL_TOLERANCE = "dimensional_tolerance"
    GEOMETRIC_TOLERANCE = "geometric_tolerance"
    UNRESOLVED_ANNOTATION = "unresolved_annotation"
    SURFACE_ROUGHNESS = "surface_roughness"
    THREAD = "thread"
    SURFACE_TREATMENT = "surface_treatment"
    HEAT_TREATMENT = "heat_treatment"
    INSPECTION_REQUIREMENT = "inspection_requirement"
    TECHNICAL_NOTE = "technical_note"
    CAD_UNIT = "cad_unit"
    CAD_BODY_COUNT = "cad_body_count"
    CAD_BOUNDING_BOX = "cad_bounding_box"
    CAD_VOLUME = "cad_volume"
    CAD_SURFACE_AREA = "cad_surface_area"
    CAD_BASIC_FEATURE = "cad_basic_feature"
    CAD_EXPLICIT_PMI = "cad_explicit_pmi"


class DrawingEvidenceKind(StrEnum):
    PDF_TEXT = "pdf_text"
    OCR_TEXT = "ocr_text"
    VISION_REGION = "vision_region"
    CAD_PROPERTY = "cad_property"


@dataclass(frozen=True, slots=True)
class DrawingAnalysisRequest:
    """Canonical archive identity; callers cannot pass arbitrary local paths."""

    attachment_id: str
    filename: str
    media_type: str
    size_bytes: int
    sha256: str
    storage_key: str
    inquiry_id: str | None = None
    inquiry_version: int | None = None
    cloud_processing_allowed: bool = False

    def __post_init__(self) -> None:
        for label, value in (
            ("attachment id", self.attachment_id),
            ("filename", self.filename),
            ("media type", self.media_type),
            ("storage key", self.storage_key),
        ):
            if not value.strip():
                raise ValueError(f"Drawing analysis {label} must not be empty.")
        if self.size_bytes < 1:
            raise ValueError("Drawing analysis attachment must not be empty.")
        if fullmatch(r"[0-9a-f]{64}", self.sha256) is None:
            raise ValueError("Drawing analysis sha256 must be lowercase hexadecimal.")
        if not self.storage_key.startswith("accepted/"):
            raise ValueError("Drawing analysis can only read an accepted attachment.")
        if self.inquiry_id is not None and not self.inquiry_id.strip():
            raise ValueError("Drawing analysis inquiry id cannot be empty.")
        if self.inquiry_version is not None and self.inquiry_version < 1:
            raise ValueError("Drawing analysis inquiry version must be positive.")


@dataclass(frozen=True, slots=True)
class DrawingEvidence:
    attachment_id: str
    attachment_sha256: str
    page: int
    text: str
    kind: DrawingEvidenceKind
    line: int | None = None
    normalized_bbox: tuple[float, float, float, float] | None = None

    def __post_init__(self) -> None:
        if not self.attachment_id.strip() or not self.text.strip():
            raise ValueError("Drawing evidence requires an attachment and bounded text.")
        if fullmatch(r"[0-9a-f]{64}", self.attachment_sha256) is None:
            raise ValueError("Drawing evidence sha256 must be lowercase hexadecimal.")
        if self.page < 1:
            raise ValueError("Drawing evidence page must be positive.")
        if self.line is not None and self.line < 1:
            raise ValueError("Drawing evidence line must be positive.")
        if self.kind is DrawingEvidenceKind.VISION_REGION and self.normalized_bbox is None:
            raise ValueError("Visual drawing evidence requires a normalized bbox.")
        if self.normalized_bbox is not None:
            x, y, width, height = self.normalized_bbox
            if not all(0 <= value <= 1 for value in self.normalized_bbox):
                raise ValueError("Drawing evidence bbox must be normalized.")
            if width <= 0 or height <= 0 or x + width > 1 or y + height > 1:
                raise ValueError("Drawing evidence bbox must have a valid area.")

    @property
    def ref(self) -> str:
        prefix = f"drawing:{self.attachment_sha256}:page:{self.page}"
        if self.kind is DrawingEvidenceKind.VISION_REGION:
            assert self.normalized_bbox is not None
            region = ",".join(_format_locator_number(value) for value in self.normalized_bbox)
            return f"{prefix}:region:{region}"
        if self.kind is DrawingEvidenceKind.CAD_PROPERTY:
            digest = sha256(self.text.encode("utf-8")).hexdigest()[:16]
            return f"{prefix}:cad:{digest}"
        line = self.line or 1
        return f"{prefix}:line:{line}"


def _format_locator_number(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".")


@dataclass(frozen=True, slots=True)
class DrawingFact:
    kind: DrawingFactKind
    value: str
    confidence: float
    evidence: DrawingEvidence
    requires_owner_confirmation: bool = True
    subject_ref: str | None = None
    subject_hint: str | None = None

    def __post_init__(self) -> None:
        if not self.value.strip():
            raise ValueError("Drawing facts must not be empty.")
        if not 0 <= self.confidence <= 1:
            raise ValueError("Drawing fact confidence must be between zero and one.")
        if self.subject_ref is not None and not self.subject_ref.strip():
            raise ValueError("Drawing fact subject refs cannot be empty.")
        if self.subject_hint is not None and not self.subject_hint.strip():
            raise ValueError("Drawing fact subject hints cannot be empty.")


@dataclass(frozen=True, slots=True)
class DrawingAnalysisResult:
    attachment_id: str
    attachment_sha256: str
    disposition: DrawingDisposition
    facts: tuple[DrawingFact, ...]
    blocker_codes: tuple[str, ...]
    warnings: tuple[str, ...]
    parser_version: str
    pages_processed: int = 0

    def __post_init__(self) -> None:
        if not self.attachment_id.strip():
            raise ValueError("Drawing analysis result attachment id must not be empty.")
        if fullmatch(r"[0-9a-f]{64}", self.attachment_sha256) is None:
            raise ValueError("Drawing analysis result sha256 must be lowercase hexadecimal.")
        if not self.parser_version.strip():
            raise ValueError("Drawing analysis parser version must not be empty.")
        if self.pages_processed < 0:
            raise ValueError("Drawing analysis pages processed must not be negative.")
        if any(not code.strip() for code in (*self.blocker_codes, *self.warnings)):
            raise ValueError("Drawing analysis codes must not be empty.")
        if any(
            fact.evidence.attachment_id != self.attachment_id
            or fact.evidence.attachment_sha256 != self.attachment_sha256
            for fact in self.facts
        ):
            raise ValueError("Every drawing fact must be bound to the analyzed attachment.")

    @property
    def requires_owner_review(self) -> bool:
        return (
            self.disposition is not DrawingDisposition.ANALYZED
            or bool(self.blocker_codes)
            or any(fact.requires_owner_confirmation for fact in self.facts)
        )


@dataclass(frozen=True, slots=True)
class ParsedDrawingRegion:
    """One addressable OCR/layout line; coordinates are normalized to its page."""

    line: int
    text: str
    normalized_bbox: tuple[float, float, float, float] | None = None
    confidence: float | None = None
    kind: DrawingEvidenceKind | None = None

    def __post_init__(self) -> None:
        if self.line < 1 or not self.text.strip():
            raise ValueError("Parsed drawing regions require a line number and text.")
        if self.confidence is not None and not 0 <= self.confidence <= 1:
            raise ValueError("Parsed drawing region confidence must be between zero and one.")
        if self.normalized_bbox is not None:
            x, y, width, height = self.normalized_bbox
            if not all(0 <= value <= 1 for value in self.normalized_bbox):
                raise ValueError("Parsed drawing region bbox must be normalized.")
            if width <= 0 or height <= 0 or x + width > 1 or y + height > 1:
                raise ValueError("Parsed drawing region bbox must have a valid area.")


@dataclass(frozen=True, slots=True)
class ParsedDrawingPage:
    page: int
    text: str
    kind: DrawingEvidenceKind = DrawingEvidenceKind.PDF_TEXT
    regions: tuple[ParsedDrawingRegion, ...] = ()
    spatial_analysis_discarded: bool = False

    def __post_init__(self) -> None:
        if self.page < 1:
            raise ValueError("Parsed drawing page must be positive.")
        if len({region.line for region in self.regions}) != len(self.regions):
            raise ValueError("Parsed drawing page regions must have unique line numbers.")


@dataclass(frozen=True, slots=True)
class ParsedDrawingDocument:
    disposition: str
    parser_version: str
    pages: tuple[ParsedDrawingPage, ...]
    blocker_codes: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    total_pages: int = 0

    def __post_init__(self) -> None:
        if self.disposition not in {"parsed", "review_required", "unsupported", "failed"}:
            raise ValueError("Unknown parsed drawing disposition.")
        if not self.parser_version.strip():
            raise ValueError("Parsed drawing parser version must not be empty.")
        if any(not code.strip() for code in (*self.blocker_codes, *self.warnings)):
            raise ValueError("Drawing parser codes must not be empty.")
        if self.total_pages < 0:
            raise ValueError("Parsed drawing total pages must not be negative.")
        if self.total_pages and any(page.page > self.total_pages for page in self.pages):
            raise ValueError("Parsed drawing pages cannot exceed the document page count.")
