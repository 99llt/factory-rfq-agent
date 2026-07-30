"""Versioned, evidence-first intermediate representation for drawing understanding.

The IR is intentionally independent from quoting decisions.  It records what was
observed, where it was observed, and how confidently that observation was bound to
one physical feature.  Downstream modules may consume it, but M0-M4 only produce it
in shadow mode.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import StrEnum
from hashlib import sha256
from typing import Any, cast

from .model import DrawingFactKind

NormalizedBbox = tuple[float, float, float, float]
DRAWING_IR_SCHEMA_VERSION = "drawing-ir.v1"


class DrawingIrMode(StrEnum):
    LEGACY = "legacy"
    SHADOW = "shadow"
    ACTIVE = "active"


class DrawingPageQualityStatus(StrEnum):
    READABLE = "readable"
    DEGRADED = "degraded"
    UNREADABLE = "unreadable"


class DrawingCropProcessingStatus(StrEnum):
    PLANNED = "planned"
    DEFERRED = "deferred"
    PROCESSED = "processed"
    EMPTY = "empty"
    UNREADABLE = "unreadable"
    FAILED = "failed"


class DrawingCropProcessingMethod(StrEnum):
    UNASSIGNED = "unassigned"
    PDF_TEXT = "pdf_text"
    OCR = "ocr"
    VISION = "vision"
    VISION_TILED = "vision_tiled"


class DrawingCropRetryStrategy(StrEnum):
    DOWNSCALED_AFTER_PROVIDER_FAILURE = "downscaled_after_provider_failure"
    RATE_LIMIT_BACKOFF = "rate_limit_backoff"
    REPEAT_AFTER_EMPTY_RESULT = "repeat_after_empty_result"
    REREAD_AFTER_INCOMPLETE_RESULT = "reread_after_incomplete_result"


class DrawingRegionType(StrEnum):
    DRAWING_VIEW = "drawing_view"
    DIMENSION_CLUSTER = "dimension_cluster"
    TITLE_BLOCK = "title_block"
    TECHNICAL_REQUIREMENTS = "technical_requirements"
    GENERAL_TOLERANCE = "general_tolerance"
    UNKNOWN = "unknown"


class DrawingLayoutSource(StrEnum):
    DETERMINISTIC_FALLBACK = "deterministic_fallback"
    VISION = "vision"


class DrawingRegionClassificationSource(StrEnum):
    INITIAL_LAYOUT = "initial_layout"
    LOCAL_REREAD = "local_reread"


class DrawingLayoutSemanticRole(StrEnum):
    MANUFACTURING = "manufacturing"
    DOCUMENT_CONTROL = "document_control"
    UNKNOWN = "unknown"


class DrawingLayoutAcceptanceStatus(StrEnum):
    UNVERIFIED = "unverified"
    PASSED = "passed"
    NEEDS_REVIEW = "needs_review"
    FAILED = "failed"


class DrawingObservationSource(StrEnum):
    PDF_TEXT = "pdf_text"
    OCR = "ocr"
    VISION = "vision"
    CAD = "cad"


class DrawingObservationRegionStatus(StrEnum):
    """Terminal M2 result for one M1 region."""

    EXTRACTED = "extracted"
    EMPTY = "empty"
    EXCLUDED = "excluded"
    FAILED = "failed"
    NEEDS_REVIEW = "needs_review"


class DrawingFeatureType(StrEnum):
    PART = "part"
    THREAD = "thread"
    BORE = "bore"
    OUTER_CYLINDER = "outer_cylinder"
    SLOT = "slot"
    STEP = "step"
    OVERALL_ENVELOPE = "overall_envelope"
    SURFACE = "surface"
    DATUM = "datum"
    HOLE_PATTERN = "hole_pattern"
    UNKNOWN_FEATURE = "unknown_feature"
    # Legacy provider spelling accepted during the M0-M4 shadow period.
    UNKNOWN = "unknown"


class DrawingBindingStatus(StrEnum):
    BOUND = "bound"
    AMBIGUOUS = "ambiguous"
    UNBOUND = "unbound"


class DrawingBindingEvaluationStatus(StrEnum):
    NOT_RUN = "not_run"
    COMPLETED = "completed"
    FAILED = "failed"


class DrawingRelationType(StrEnum):
    SHOWN_IN_VIEW = "shown_in_view"
    DIMENSION_APPLIES_TO = "dimension_applies_to"
    TOLERANCE_APPLIES_TO = "tolerance_applies_to"
    ROUGHNESS_APPLIES_TO = "roughness_applies_to"
    TREATMENT_APPLIES_TO = "treatment_applies_to"
    SAME_FEATURE_ACROSS_VIEWS = "same_feature_across_views"
    EXCEPTION_TO_GENERAL_RULE = "exception_to_general_rule"


class DrawingRequirementKind(StrEnum):
    FACT = "fact"
    RULE_DERIVED = "rule_derived"
    INFERENCE = "inference"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class DrawingPageQuality:
    width: int
    height: int
    contrast: float
    edge_density: float
    score: float
    status: DrawingPageQualityStatus
    reason_codes: tuple[str, ...] = ()
    schema_version: str = DRAWING_IR_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _validate_schema_version(self.schema_version)
        if self.width < 1 or self.height < 1:
            raise ValueError("Drawing page quality requires positive dimensions.")
        for name, value in (
            ("contrast", self.contrast),
            ("edge density", self.edge_density),
            ("score", self.score),
        ):
            if not 0 <= value <= 1:
                raise ValueError(f"Drawing page {name} must be normalized.")
        if any(not item.strip() for item in self.reason_codes):
            raise ValueError("Drawing page quality reason codes cannot be empty.")


@dataclass(frozen=True, slots=True)
class DrawingLayoutRegion:
    """One coarse whole-page region proposal; it never carries drawing facts."""

    region_type: DrawingRegionType
    label: str
    normalized_bbox: NormalizedBbox
    confidence: float
    semantic_role: DrawingLayoutSemanticRole = DrawingLayoutSemanticRole.UNKNOWN

    def __post_init__(self) -> None:
        if not self.label.strip() or len(self.label) > 80:
            raise ValueError("Drawing layout regions require a concise label.")
        if not 0 <= self.confidence <= 1:
            raise ValueError("Drawing layout confidence must be normalized.")
        _validate_bbox(self.normalized_bbox)


@dataclass(frozen=True, slots=True)
class DrawingRegion:
    id: str
    attachment_id: str
    page: int
    region_type: DrawingRegionType
    normalized_bbox: NormalizedBbox
    confidence: float
    label: str
    source: DrawingLayoutSource = DrawingLayoutSource.DETERMINISTIC_FALLBACK
    semantic_role: DrawingLayoutSemanticRole = DrawingLayoutSemanticRole.UNKNOWN
    initial_region_type: DrawingRegionType | None = None
    initial_semantic_role: DrawingLayoutSemanticRole | None = None
    classification_source: DrawingRegionClassificationSource = (
        DrawingRegionClassificationSource.INITIAL_LAYOUT
    )
    classification_evidence_refs: tuple[str, ...] = ()
    schema_version: str = DRAWING_IR_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _validate_schema_version(self.schema_version)
        if not self.id.strip() or not self.attachment_id.strip() or not self.label.strip():
            raise ValueError("Drawing regions require identity, attachment and label.")
        if self.page < 1 or not 0 <= self.confidence <= 1:
            raise ValueError("Drawing region page or confidence is invalid.")
        if self.classification_source is DrawingRegionClassificationSource.LOCAL_REREAD:
            if (
                (self.initial_region_type is None or self.initial_region_type is self.region_type)
                and (
                    self.initial_semantic_role is None
                    or self.initial_semantic_role is self.semantic_role
                )
                or not self.classification_evidence_refs
            ):
                raise ValueError(
                    "Locally reclassified regions require a changed coarse "
                    "classification and evidence."
                )
        elif (
            self.initial_region_type is not None
            or self.initial_semantic_role is not None
            or self.classification_evidence_refs
        ):
            raise ValueError("Initial-layout regions cannot carry reclassification history.")
        if any(not item.strip() for item in self.classification_evidence_refs):
            raise ValueError("Drawing region classification evidence cannot be empty.")
        _validate_bbox(self.normalized_bbox)


def drawing_layout_region_counts(
    regions: tuple[DrawingRegion, ...],
) -> tuple[int, int]:
    """Return current unresolved-manufacturing and document-control region counts."""

    pending_region_count = sum(
        region.region_type is DrawingRegionType.UNKNOWN
        and region.semantic_role is not DrawingLayoutSemanticRole.DOCUMENT_CONTROL
        for region in regions
    )
    document_control_region_count = sum(
        region.semantic_role is DrawingLayoutSemanticRole.DOCUMENT_CONTROL for region in regions
    )
    return pending_region_count, document_control_region_count


@dataclass(frozen=True, slots=True)
class DrawingLayoutEvaluation:
    status: DrawingLayoutAcceptanceStatus = DrawingLayoutAcceptanceStatus.UNVERIFIED
    reason_codes: tuple[str, ...] = ()
    fingerprint: str = ""
    coverage_ratio: float = 0
    pending_region_count: int = 0
    semantic_role_conflict_count: int = 0
    read_task_count: int = 0
    suppressed_duplicate_count: int = 0
    schema_version: str = DRAWING_IR_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _validate_schema_version(self.schema_version)
        if not 0 <= self.coverage_ratio <= 1:
            raise ValueError("Drawing layout evaluation coverage is invalid.")
        if any(
            value < 0
            for value in (
                self.pending_region_count,
                self.semantic_role_conflict_count,
                self.read_task_count,
                self.suppressed_duplicate_count,
            )
        ):
            raise ValueError("Drawing layout evaluation counts cannot be negative.")
        if len(set(self.reason_codes)) != len(self.reason_codes) or any(
            not item.strip() for item in self.reason_codes
        ):
            raise ValueError("Drawing layout evaluation reasons must be unique.")
        if self.status is DrawingLayoutAcceptanceStatus.UNVERIFIED:
            if self.fingerprint:
                raise ValueError("Unverified drawing layouts cannot claim a fingerprint.")
        elif len(self.fingerprint) != 64 or any(
            char not in "0123456789abcdef" for char in self.fingerprint
        ):
            raise ValueError("Verified drawing layout fingerprints must be sha256.")
        if self.status is DrawingLayoutAcceptanceStatus.PASSED and self.reason_codes:
            raise ValueError("Passed drawing layouts cannot carry failure reasons.")
        if (
            self.status
            in {
                DrawingLayoutAcceptanceStatus.NEEDS_REVIEW,
                DrawingLayoutAcceptanceStatus.FAILED,
            }
            and not self.reason_codes
        ):
            raise ValueError("Unaccepted drawing layouts require reason codes.")


@dataclass(frozen=True, slots=True)
class DrawingCropPlan:
    id: str
    attachment_id: str
    page: int
    region_id: str
    normalized_bbox: NormalizedBbox
    purpose: DrawingRegionType
    minimum_scale: float
    processing_method: DrawingCropProcessingMethod = DrawingCropProcessingMethod.UNASSIGNED
    processing_status: DrawingCropProcessingStatus = DrawingCropProcessingStatus.PLANNED
    attempt_count: int = 0
    candidate_count: int = 0
    failure_code: str | None = None
    elapsed_ms: int | None = None
    tile_index: int = 1
    tile_count: int = 1
    retry_strategy: DrawingCropRetryStrategy | None = None
    source_region_ids: tuple[str, ...] = ()
    schema_version: str = DRAWING_IR_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _validate_schema_version(self.schema_version)
        if any(not value.strip() for value in (self.id, self.attachment_id, self.region_id)):
            raise ValueError("Drawing crop plans require stable identities.")
        if self.page < 1 or self.minimum_scale < 1:
            raise ValueError("Drawing crop plan page and scale must be positive.")
        if not isinstance(self.processing_method, DrawingCropProcessingMethod):
            raise ValueError("Drawing crop processing method is unsupported.")
        if self.attempt_count < 0 or self.candidate_count < 0:
            raise ValueError("Drawing crop processing counts cannot be negative.")
        if self.elapsed_ms is not None and self.elapsed_ms < 0:
            raise ValueError("Drawing crop elapsed time cannot be negative.")
        if self.tile_count < 1 or not 1 <= self.tile_index <= self.tile_count:
            raise ValueError("Drawing crop tile position is invalid.")
        if (
            len(set(self.source_region_ids)) != len(self.source_region_ids)
            or any(not item.strip() for item in self.source_region_ids)
            or (self.source_region_ids and self.region_id not in self.source_region_ids)
        ):
            raise ValueError("Drawing crop source regions must be unique and include its primary.")
        if self.tile_count > 1 and (
            self.processing_method is not DrawingCropProcessingMethod.VISION_TILED
        ):
            raise ValueError("Tiled drawing crops require the tiled vision method.")
        if self.retry_strategy is not None and not isinstance(
            self.retry_strategy,
            DrawingCropRetryStrategy,
        ):
            raise ValueError("Drawing crop retry strategy is unsupported.")
        if self.processing_status is DrawingCropProcessingStatus.PLANNED and (
            self.attempt_count
            or self.candidate_count
            or self.failure_code
            or self.elapsed_ms is not None
            or self.retry_strategy is not None
        ):
            raise ValueError("Unprocessed drawing crops cannot have processing results.")
        terminal_with_reason = {
            DrawingCropProcessingStatus.DEFERRED,
            DrawingCropProcessingStatus.FAILED,
        }
        if self.processing_status in terminal_with_reason and not (self.failure_code or "").strip():
            raise ValueError("Deferred or failed drawing crops require a reason code.")
        if self.processing_status not in terminal_with_reason and self.failure_code is not None:
            raise ValueError("Only deferred or failed drawing crops may have a reason code.")
        _validate_bbox(self.normalized_bbox)


@dataclass(frozen=True, slots=True)
class DrawingPagePlan:
    attachment_id: str
    attachment_sha256: str
    page: int
    quality: DrawingPageQuality
    regions: tuple[DrawingRegion, ...]
    whole_page_ref: str
    crops: tuple[DrawingCropPlan, ...]
    issue_codes: tuple[str, ...] = ()
    retryable: bool = False
    layout_source: DrawingLayoutSource = DrawingLayoutSource.DETERMINISTIC_FALLBACK
    layout_status: DrawingCropProcessingStatus = DrawingCropProcessingStatus.PLANNED
    layout_attempt_count: int = 0
    layout_repair_attempt_count: int = 0
    layout_coverage_ratio: float = 0
    layout_final_coverage_ratio: float = 0
    layout_final_coverage_verified: bool = False
    layout_unassigned_region_count: int = 0
    layout_pending_region_count: int = 0
    layout_document_control_region_count: int = 0
    layout_failure_code: str | None = None
    layout_evaluation: DrawingLayoutEvaluation = field(default_factory=DrawingLayoutEvaluation)
    omission_audit_status: DrawingCropProcessingStatus = DrawingCropProcessingStatus.PLANNED
    omission_audit_attempt_count: int = 0
    omission_audit_candidate_count: int = 0
    omission_audit_failure_code: str | None = None
    schema_version: str = DRAWING_IR_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _validate_schema_version(self.schema_version)
        if not self.attachment_id.strip() or len(self.attachment_sha256) != 64:
            raise ValueError("Drawing page plans require attachment identity.")
        if self.page < 1:
            raise ValueError("Drawing page plan page must be positive.")
        if len({item.id for item in self.regions}) != len(self.regions):
            raise ValueError("Drawing page plan region ids must be unique.")
        if not self.whole_page_ref.strip():
            raise ValueError("Drawing page plans require a whole-page reference.")
        if len({item.id for item in self.crops}) != len(self.crops):
            raise ValueError("Drawing page crop ids must be unique.")
        if (
            self.layout_attempt_count < 0
            or self.layout_repair_attempt_count < 0
            or self.layout_unassigned_region_count < 0
            or self.layout_pending_region_count < 0
            or self.layout_document_control_region_count < 0
            or not 0 <= self.layout_coverage_ratio <= 1
            or not 0 <= self.layout_final_coverage_ratio <= 1
        ):
            raise ValueError("Drawing layout planning metrics are invalid.")
        if self.layout_status is DrawingCropProcessingStatus.PLANNED and (
            self.layout_attempt_count
            or self.layout_repair_attempt_count
            or self.layout_coverage_ratio
            or self.layout_final_coverage_ratio
            or self.layout_final_coverage_verified
            or self.layout_unassigned_region_count
            or self.layout_pending_region_count
            or self.layout_document_control_region_count
            or self.layout_failure_code
        ):
            raise ValueError("Unprocessed drawing layouts cannot have results.")
        if (
            self.layout_status is DrawingCropProcessingStatus.FAILED
            and not (self.layout_failure_code or "").strip()
        ):
            raise ValueError("Failed drawing layouts require a failure code.")
        if (
            self.layout_status is not DrawingCropProcessingStatus.FAILED
            and self.layout_failure_code is not None
        ):
            raise ValueError("Only failed drawing layouts may have a failure code.")
        if self.omission_audit_attempt_count < 0 or self.omission_audit_candidate_count < 0:
            raise ValueError("Drawing omission-audit counts cannot be negative.")
        if self.omission_audit_status is DrawingCropProcessingStatus.PLANNED and (
            self.omission_audit_attempt_count
            or self.omission_audit_candidate_count
            or self.omission_audit_failure_code
        ):
            raise ValueError("Unprocessed drawing omission audits cannot have results.")
        if (
            self.omission_audit_status is DrawingCropProcessingStatus.FAILED
            and not (self.omission_audit_failure_code or "").strip()
        ):
            raise ValueError("Failed drawing omission audits require a failure code.")
        if (
            self.omission_audit_status is not DrawingCropProcessingStatus.FAILED
            and self.omission_audit_failure_code is not None
        ):
            raise ValueError("Only failed drawing omission audits may have a failure code.")
        if any(
            item.attachment_id != self.attachment_id or item.page != self.page
            for item in self.regions
        ):
            raise ValueError("Drawing page plan regions must belong to their page.")
        region_ids = {item.id for item in self.regions}
        if any(
            crop.attachment_id != self.attachment_id
            or crop.page != self.page
            or crop.region_id not in region_ids
            or any(
                source_region_id not in region_ids for source_region_id in crop.source_region_ids
            )
            for crop in self.crops
        ):
            raise ValueError("Drawing page crops must map to a region on their page.")
        if any(not item.strip() for item in self.issue_codes):
            raise ValueError("Drawing page issue codes cannot be empty.")


@dataclass(frozen=True, slots=True)
class DrawingExtractionHint:
    """Optional spatial semantics returned by a vision provider.

    Older provider responses omit these fields.  They are hints, not facts, and
    therefore never overwrite the evidence-backed observation.
    """

    attachment_id: str
    page: int
    kind: DrawingFactKind
    value: str
    normalized_bbox: NormalizedBbox
    region_id: str | None = None
    region_type: DrawingRegionType | None = None
    feature_type: DrawingFeatureType | None = None
    feature_label: str | None = None
    binding_confidence: float | None = None
    binding_basis: str | None = None
    feature_bbox: NormalizedBbox | None = None
    binding_evidence_bbox: NormalizedBbox | None = None

    def __post_init__(self) -> None:
        if not self.attachment_id.strip() or not self.value.strip() or self.page < 1:
            raise ValueError("Drawing extraction hints require a bounded observation.")
        if self.region_id is not None and not self.region_id.strip():
            raise ValueError("Drawing extraction region ids cannot be empty.")
        _validate_bbox(self.normalized_bbox)
        if self.feature_label is not None and not self.feature_label.strip():
            raise ValueError("Drawing extraction feature labels cannot be empty.")
        if self.binding_confidence is not None and not 0 <= self.binding_confidence <= 1:
            raise ValueError("Drawing extraction binding confidence must be normalized.")
        if self.binding_basis is not None and not self.binding_basis.strip():
            raise ValueError("Drawing extraction binding basis cannot be empty.")
        if self.feature_bbox is not None:
            _validate_bbox(self.feature_bbox)
        if self.binding_evidence_bbox is not None:
            _validate_bbox(self.binding_evidence_bbox)


@dataclass(frozen=True, slots=True)
class DrawingObservation:
    id: str
    kind: DrawingFactKind
    value: str
    attachment_id: str
    page: int
    evidence_ref: str
    evidence_text: str
    normalized_bbox: NormalizedBbox | None
    source: DrawingObservationSource
    source_confidence: float
    technical_status: str
    region_id: str | None
    region_type: DrawingRegionType
    subject_ref: str | None = None
    subject_hint: str | None = None
    feature_type_hint: DrawingFeatureType | None = None
    feature_label_hint: str | None = None
    binding_confidence_hint: float | None = None
    evidence_refs: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    extractor_version: str = "legacy"
    binding_basis_hint: str | None = None
    binding_evidence_bbox: NormalizedBbox | None = None
    normalized_value: str | None = None
    normalization_version: str = "drawing-observation.v1"
    schema_version: str = DRAWING_IR_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _validate_schema_version(self.schema_version)
        if any(
            not value.strip()
            for value in (
                self.id,
                self.value,
                self.attachment_id,
                self.evidence_ref,
                self.evidence_text,
                self.technical_status,
            )
        ):
            raise ValueError("Drawing observations require identity, value and evidence.")
        if self.page < 1 or not 0 <= self.source_confidence <= 1:
            raise ValueError("Drawing observation page or source confidence is invalid.")
        if self.normalized_bbox is not None:
            _validate_bbox(self.normalized_bbox)
        if self.binding_confidence_hint is not None and not 0 <= self.binding_confidence_hint <= 1:
            raise ValueError("Drawing observation binding hint must be normalized.")
        if not self.extractor_version.strip():
            raise ValueError("Drawing observations require an extractor version.")
        if self.evidence_refs and (
            self.evidence_ref not in self.evidence_refs
            or len(set(self.evidence_refs)) != len(self.evidence_refs)
        ):
            raise ValueError(
                "Drawing observation evidence refs must be unique and include primary."
            )
        if any(not item.strip() for item in self.sources):
            raise ValueError("Drawing observation sources cannot be empty.")
        if self.binding_basis_hint is not None and not self.binding_basis_hint.strip():
            raise ValueError("Drawing observation binding basis cannot be empty.")
        if self.binding_evidence_bbox is not None:
            _validate_bbox(self.binding_evidence_bbox)
        if self.normalized_value is not None and not self.normalized_value.strip():
            raise ValueError("Drawing observation normalized values cannot be empty.")
        if not self.normalization_version.strip():
            raise ValueError("Drawing observations require a normalization version.")


@dataclass(frozen=True, slots=True)
class DrawingObservationRegionOutcome:
    """Inspectable M2 completion state for one region from the M1 page map."""

    region_id: str
    attachment_id: str
    page: int
    status: DrawingObservationRegionStatus
    observation_ids: tuple[str, ...] = ()
    crop_ids: tuple[str, ...] = ()
    issue_codes: tuple[str, ...] = ()
    schema_version: str = DRAWING_IR_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _validate_schema_version(self.schema_version)
        if not self.region_id.strip() or not self.attachment_id.strip() or self.page < 1:
            raise ValueError("Drawing observation outcomes require a bounded region.")
        if len(set(self.observation_ids)) != len(self.observation_ids):
            raise ValueError("Drawing observation outcome ids must be unique.")
        if len(set(self.crop_ids)) != len(self.crop_ids):
            raise ValueError("Drawing observation crop ids must be unique.")
        if len(set(self.issue_codes)) != len(self.issue_codes) or any(
            not item.strip() for item in self.issue_codes
        ):
            raise ValueError("Drawing observation outcome issue codes must be unique.")
        if self.status is DrawingObservationRegionStatus.EXTRACTED and not self.observation_ids:
            raise ValueError("Extracted drawing regions require observations.")
        if self.status is DrawingObservationRegionStatus.EMPTY and self.observation_ids:
            raise ValueError("Empty drawing regions cannot reference observations.")


@dataclass(frozen=True, slots=True)
class DrawingFeature:
    id: str
    feature_type: DrawingFeatureType
    label: str
    attachment_id: str
    page: int | None
    observation_ids: tuple[str, ...]
    schema_version: str = DRAWING_IR_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _validate_schema_version(self.schema_version)
        if not self.id.strip() or not self.label.strip() or not self.attachment_id.strip():
            raise ValueError("Drawing features require identity, label and attachment.")
        if self.page is not None and self.page < 1:
            raise ValueError("Drawing feature pages must be positive.")
        if not self.observation_ids or any(not item.strip() for item in self.observation_ids):
            raise ValueError("Drawing features require observation ids.")
        if len(set(self.observation_ids)) != len(self.observation_ids):
            raise ValueError("Drawing feature observation ids must be unique.")


@dataclass(frozen=True, slots=True)
class DrawingFeatureBindingHint:
    """One M3-only proposal that refers to an existing M2 observation."""

    observation_id: str
    status: DrawingBindingStatus
    confidence: float
    feature_type: DrawingFeatureType | None = None
    feature_label: str | None = None
    feature_ref: str | None = None
    feature_bbox: NormalizedBbox | None = None
    view_region_id: str | None = None
    binding_basis: str | None = None
    evidence_bbox: NormalizedBbox | None = None

    def __post_init__(self) -> None:
        if not self.observation_id.strip() or not 0 <= self.confidence <= 1:
            raise ValueError("Drawing feature-binding hints require identity and confidence.")
        if self.feature_label is not None and not self.feature_label.strip():
            raise ValueError("Drawing feature-binding hint labels cannot be empty.")
        if self.feature_ref is not None and (
            not self.feature_ref.strip()
            or len(self.feature_ref) > 80
            or not all(
                character.isascii()
                and (character.isalnum() or character in {"-", "_", "."})
                for character in self.feature_ref
            )
        ):
            raise ValueError("Drawing feature-binding refs must be short stable identifiers.")
        if self.view_region_id is not None and not self.view_region_id.strip():
            raise ValueError("Drawing feature-binding view ids cannot be empty.")
        if self.feature_bbox is not None:
            _validate_bbox(self.feature_bbox)
        if self.binding_basis is not None and self.binding_basis not in {
            "leader",
            "arrow",
            "extension_lines",
            "view_geometry",
            "explicit_callout",
        }:
            raise ValueError("Drawing feature-binding hint basis is unsupported.")
        if self.evidence_bbox is not None:
            _validate_bbox(self.evidence_bbox)


@dataclass(frozen=True, slots=True)
class DrawingFeatureBinding:
    observation_id: str
    feature_id: str | None
    confidence: float
    status: DrawingBindingStatus
    reason_codes: tuple[str, ...]
    view_region_id: str | None = None
    binding_evidence_bbox: NormalizedBbox | None = None
    schema_version: str = DRAWING_IR_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _validate_schema_version(self.schema_version)
        if not self.observation_id.strip() or not 0 <= self.confidence <= 1:
            raise ValueError("Drawing feature bindings require identity and confidence.")
        if self.feature_id is not None and not self.feature_id.strip():
            raise ValueError("Drawing feature binding feature ids cannot be empty.")
        if self.status is DrawingBindingStatus.BOUND and self.feature_id is None:
            raise ValueError("Bound drawing observations require a feature.")
        if not self.reason_codes or any(not item.strip() for item in self.reason_codes):
            raise ValueError("Drawing feature bindings require reason codes.")
        if self.view_region_id is not None and not self.view_region_id.strip():
            raise ValueError("Drawing feature-binding view ids cannot be empty.")
        if self.binding_evidence_bbox is not None:
            _validate_bbox(self.binding_evidence_bbox)


@dataclass(frozen=True, slots=True)
class DrawingFeatureGraph:
    features: tuple[DrawingFeature, ...]
    bindings: tuple[DrawingFeatureBinding, ...]

    def __post_init__(self) -> None:
        feature_ids = {item.id for item in self.features}
        if len(feature_ids) != len(self.features):
            raise ValueError("Drawing feature ids must be unique.")
        if len({item.observation_id for item in self.bindings}) != len(self.bindings):
            raise ValueError("Each drawing observation may have only one active binding.")
        if any(
            item.feature_id is not None and item.feature_id not in feature_ids
            for item in self.bindings
        ):
            raise ValueError("Drawing feature bindings must reference known features.")


@dataclass(frozen=True, slots=True)
class DrawingBindingEvaluation:
    status: DrawingBindingEvaluationStatus
    observation_count: int
    bound_count: int
    ambiguous_count: int
    unbound_count: int
    issue_codes: tuple[str, ...]
    fingerprint: str
    eligible_observation_ids: tuple[str, ...] = ()
    schema_version: str = DRAWING_IR_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _validate_schema_version(self.schema_version)
        counts = (
            self.observation_count,
            self.bound_count,
            self.ambiguous_count,
            self.unbound_count,
        )
        if any(item < 0 for item in counts):
            raise ValueError("Drawing binding evaluation counts cannot be negative.")
        if sum(counts[1:]) != self.observation_count:
            raise ValueError("Drawing binding evaluation counts must cover every fact.")
        if len(set(self.issue_codes)) != len(self.issue_codes) or any(
            not item.strip() for item in self.issue_codes
        ):
            raise ValueError("Drawing binding evaluation issue codes must be unique.")
        if len(set(self.eligible_observation_ids)) != len(
            self.eligible_observation_ids
        ) or any(not item.strip() for item in self.eligible_observation_ids):
            raise ValueError("Drawing M3 eligible observation ids must be unique.")
        if (
            len(self.fingerprint) != 64
            or any(char not in "0123456789abcdef" for char in self.fingerprint)
        ):
            raise ValueError("Drawing binding evaluation fingerprint must be sha256.")


def drawing_binding_evaluation_fingerprint(
    *,
    status: DrawingBindingEvaluationStatus,
    issue_codes: tuple[str, ...],
    bindings: tuple[DrawingFeatureBinding, ...],
) -> str:
    canonical = {
        "status": status.value,
        "issues": issue_codes,
        "bindings": [
            {
                "observation_id": item.observation_id,
                "feature_id": item.feature_id,
                "view_region_id": item.view_region_id,
                "status": item.status.value,
                "confidence": item.confidence,
                "reason_codes": item.reason_codes,
                "evidence_bbox": item.binding_evidence_bbox,
            }
            for item in bindings
        ],
    }
    return sha256(
        json.dumps(
            canonical,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class DrawingView:
    id: str
    attachment_id: str
    page: int
    view_type: str
    label: str
    normalized_bbox: NormalizedBbox
    confidence: float
    region_id: str
    schema_version: str = DRAWING_IR_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _validate_schema_version(self.schema_version)
        if any(
            not value.strip()
            for value in (
                self.id,
                self.attachment_id,
                self.view_type,
                self.label,
                self.region_id,
            )
        ):
            raise ValueError("Drawing views require stable identity and labels.")
        if self.page < 1 or not 0 <= self.confidence <= 1:
            raise ValueError("Drawing view page or confidence is invalid.")
        _validate_bbox(self.normalized_bbox)


@dataclass(frozen=True, slots=True)
class DrawingRelation:
    id: str
    relation_type: DrawingRelationType
    source_id: str
    target_id: str
    confidence: float
    status: DrawingBindingStatus
    evidence_refs: tuple[str, ...]
    reason_codes: tuple[str, ...]
    binding_evidence_bbox: NormalizedBbox | None = None
    schema_version: str = DRAWING_IR_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _validate_schema_version(self.schema_version)
        if any(not value.strip() for value in (self.id, self.source_id, self.target_id)):
            raise ValueError("Drawing relations require stable endpoints.")
        if not 0 <= self.confidence <= 1:
            raise ValueError("Drawing relation confidence must be normalized.")
        if not self.evidence_refs or any(not item.strip() for item in self.evidence_refs):
            raise ValueError("Drawing relations require evidence.")
        if not self.reason_codes or any(not item.strip() for item in self.reason_codes):
            raise ValueError("Drawing relations require reason codes.")
        if self.binding_evidence_bbox is not None:
            _validate_bbox(self.binding_evidence_bbox)


@dataclass(frozen=True, slots=True)
class DrawingRequirement:
    id: str
    kind: DrawingRequirementKind
    field: DrawingFactKind
    value: str
    observation_ids: tuple[str, ...]
    relation_ids: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    schema_version: str = DRAWING_IR_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _validate_schema_version(self.schema_version)
        if not self.id.strip() or not self.value.strip() or not self.observation_ids:
            raise ValueError("Drawing requirements require identity and observations.")
        if not self.evidence_refs:
            raise ValueError("Drawing requirements require evidence.")


@dataclass(frozen=True, slots=True)
class DrawingUncertainty:
    id: str
    code: str
    detail: str
    observation_ids: tuple[str, ...]
    relation_ids: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    impacts_quote: bool
    retryable: bool
    region_ids: tuple[str, ...] = ()
    required_input: str | None = None
    schema_version: str = DRAWING_IR_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _validate_schema_version(self.schema_version)
        if any(not value.strip() for value in (self.id, self.code, self.detail)):
            raise ValueError("Drawing uncertainties require identity, code and detail.")
        if not self.observation_ids and not self.relation_ids and not self.region_ids:
            raise ValueError("Drawing uncertainties require a traceable dependency.")
        if not self.evidence_refs:
            raise ValueError("Drawing uncertainties require evidence.")
        if self.required_input is not None and not self.required_input.strip():
            raise ValueError("Drawing uncertainty required input cannot be empty.")


@dataclass(frozen=True, slots=True)
class DrawingIR:
    schema_version: str
    mode: DrawingIrMode
    report_id: str
    pages: tuple[DrawingPagePlan, ...]
    observations: tuple[DrawingObservation, ...]
    features: tuple[DrawingFeature, ...]
    bindings: tuple[DrawingFeatureBinding, ...]
    binding_evaluation: DrawingBindingEvaluation | None = None
    observation_outcomes: tuple[DrawingObservationRegionOutcome, ...] = ()
    unassigned_observation_ids: tuple[str, ...] = ()
    observation_fingerprint: str = ""
    views: tuple[DrawingView, ...] = ()
    relations: tuple[DrawingRelation, ...] = ()
    requirements: tuple[DrawingRequirement, ...] = ()
    uncertainties: tuple[DrawingUncertainty, ...] = ()
    comparison_fingerprint: str = ""

    def __post_init__(self) -> None:
        if self.schema_version != DRAWING_IR_SCHEMA_VERSION:
            raise ValueError("Unsupported Drawing IR schema version.")
        if not self.report_id.strip():
            raise ValueError("Drawing IR requires a report id.")
        if self.comparison_fingerprint and (
            len(self.comparison_fingerprint) != 64
            or any(char not in "0123456789abcdef" for char in self.comparison_fingerprint)
        ):
            raise ValueError("Drawing IR comparison fingerprint must be sha256.")
        observation_ids = {item.id for item in self.observations}
        region_ids = {region.id for page in self.pages for region in page.regions}
        if len(observation_ids) != len(self.observations):
            raise ValueError("Drawing IR observation ids must be unique.")
        if self.observation_fingerprint and (
            len(self.observation_fingerprint) != 64
            or any(char not in "0123456789abcdef" for char in self.observation_fingerprint)
        ):
            raise ValueError("Drawing IR observation fingerprint must be sha256.")
        outcome_region_ids = tuple(item.region_id for item in self.observation_outcomes)
        if len(set(outcome_region_ids)) != len(outcome_region_ids):
            raise ValueError("Drawing IR requires one M2 outcome per region.")
        if (self.observation_outcomes or self.observation_fingerprint) and set(
            outcome_region_ids
        ) != region_ids:
            raise ValueError("Current Drawing IR M2 output must cover every M1 region.")
        if any(
            outcome.region_id not in region_ids
            or any(
                observation_id not in observation_ids for observation_id in outcome.observation_ids
            )
            for outcome in self.observation_outcomes
        ):
            raise ValueError("Drawing M2 outcomes must reference known IR nodes.")
        if len(set(self.unassigned_observation_ids)) != len(self.unassigned_observation_ids) or any(
            observation_id not in observation_ids
            for observation_id in self.unassigned_observation_ids
        ):
            raise ValueError("Drawing M2 unassigned observations must reference known facts.")
        if {item.observation_id for item in self.bindings} != observation_ids:
            raise ValueError("Drawing IR requires exactly one binding per observation.")
        if any(
            item.view_region_id is not None
            and item.view_region_id not in region_ids
            for item in self.bindings
        ):
            raise ValueError("Drawing M3 bindings must reference known M1 view regions.")
        if (
            self.binding_evaluation is not None
            and any(
                observation_id not in observation_ids
                for observation_id in self.binding_evaluation.eligible_observation_ids
            )
        ):
            raise ValueError("Drawing M3 evaluation must reference known observations.")
        if self.binding_evaluation is not None:
            eligible_ids = set(self.binding_evaluation.eligible_observation_ids)
            evaluated_bindings = tuple(
                item
                for item in self.bindings
                if item.observation_id in eligible_ids
            )
            status_counts = {
                status: sum(
                    1 for item in evaluated_bindings if item.status is status
                )
                for status in DrawingBindingStatus
            }
            evaluation = self.binding_evaluation
            if (
                evaluation.observation_count != len(evaluated_bindings)
                or evaluation.bound_count
                != status_counts[DrawingBindingStatus.BOUND]
                or evaluation.ambiguous_count
                != status_counts[DrawingBindingStatus.AMBIGUOUS]
                or evaluation.unbound_count
                != status_counts[DrawingBindingStatus.UNBOUND]
            ):
                raise ValueError("Drawing M3 evaluation counts do not match bindings.")
            if evaluation.fingerprint != drawing_binding_evaluation_fingerprint(
                status=evaluation.status,
                issue_codes=evaluation.issue_codes,
                bindings=evaluated_bindings,
            ):
                raise ValueError("Drawing M3 evaluation fingerprint does not match bindings.")
        graph = DrawingFeatureGraph(self.features, self.bindings)
        feature_ids = {item.id for item in graph.features}
        if any(
            observation_id not in observation_ids
            for feature in graph.features
            for observation_id in feature.observation_ids
        ):
            raise ValueError("Drawing features must reference known observations.")
        view_ids = {item.id for item in self.views}
        relation_ids = {item.id for item in self.relations}
        known_targets = observation_ids | feature_ids | view_ids
        if len(view_ids) != len(self.views) or len(relation_ids) != len(self.relations):
            raise ValueError("Drawing view and relation ids must be unique.")
        if any(
            relation.source_id not in observation_ids | feature_ids
            or relation.target_id not in known_targets
            for relation in self.relations
        ):
            raise ValueError("Drawing relations must reference known graph nodes.")
        requirement_ids = {item.id for item in self.requirements}
        uncertainty_ids = {item.id for item in self.uncertainties}
        if len(requirement_ids) != len(self.requirements):
            raise ValueError("Drawing requirement ids must be unique.")
        if len(uncertainty_ids) != len(self.uncertainties):
            raise ValueError("Drawing uncertainty ids must be unique.")
        if any(
            observation_id not in observation_ids
            for requirement in self.requirements
            for observation_id in requirement.observation_ids
        ) or any(
            relation_id not in relation_ids
            for requirement in self.requirements
            for relation_id in requirement.relation_ids
        ):
            raise ValueError("Drawing requirements must reference known dependencies.")
        if (
            any(
                observation_id not in observation_ids
                for uncertainty in self.uncertainties
                for observation_id in uncertainty.observation_ids
            )
            or any(
                relation_id not in relation_ids
                for uncertainty in self.uncertainties
                for relation_id in uncertainty.relation_ids
            )
            or any(
                region_id not in region_ids
                for uncertainty in self.uncertainties
                for region_id in uncertainty.region_ids
            )
        ):
            raise ValueError("Drawing uncertainties must reference known dependencies.")


def drawing_ir_payload(value: DrawingIR) -> dict[str, Any]:
    return {
        "schema_version": value.schema_version,
        "mode": value.mode.value,
        "report_id": value.report_id,
        "pages": [
            {
                "attachment_id": page.attachment_id,
                "attachment_sha256": page.attachment_sha256,
                "page": page.page,
                "schema_version": page.schema_version,
                "quality": {
                    "width": page.quality.width,
                    "height": page.quality.height,
                    "contrast": page.quality.contrast,
                    "edge_density": page.quality.edge_density,
                    "score": page.quality.score,
                    "status": page.quality.status.value,
                    "reason_codes": list(page.quality.reason_codes),
                    "schema_version": page.quality.schema_version,
                },
                "regions": [
                    {
                        "id": region.id,
                        "attachment_id": region.attachment_id,
                        "page": region.page,
                        "region_type": region.region_type.value,
                        "normalized_bbox": list(region.normalized_bbox),
                        "confidence": region.confidence,
                        "label": region.label,
                        "source": region.source.value,
                        "semantic_role": region.semantic_role.value,
                        "initial_region_type": (
                            region.initial_region_type.value
                            if region.initial_region_type is not None
                            else None
                        ),
                        "initial_semantic_role": (
                            region.initial_semantic_role.value
                            if region.initial_semantic_role is not None
                            else None
                        ),
                        "classification_source": region.classification_source.value,
                        "classification_evidence_refs": list(region.classification_evidence_refs),
                        "schema_version": region.schema_version,
                    }
                    for region in page.regions
                ],
                "whole_page_ref": page.whole_page_ref,
                "crops": [
                    {
                        "id": crop.id,
                        "attachment_id": crop.attachment_id,
                        "page": crop.page,
                        "region_id": crop.region_id,
                        "normalized_bbox": list(crop.normalized_bbox),
                        "purpose": crop.purpose.value,
                        "minimum_scale": crop.minimum_scale,
                        "processing_method": crop.processing_method.value,
                        "processing_status": crop.processing_status.value,
                        "attempt_count": crop.attempt_count,
                        "candidate_count": crop.candidate_count,
                        "failure_code": crop.failure_code,
                        "elapsed_ms": crop.elapsed_ms,
                        "tile_index": crop.tile_index,
                        "tile_count": crop.tile_count,
                        "retry_strategy": (
                            crop.retry_strategy.value if crop.retry_strategy is not None else None
                        ),
                        "source_region_ids": list(crop.source_region_ids),
                        "schema_version": crop.schema_version,
                    }
                    for crop in page.crops
                ],
                "issue_codes": list(page.issue_codes),
                "retryable": page.retryable,
                "layout_source": page.layout_source.value,
                "layout_status": page.layout_status.value,
                "layout_attempt_count": page.layout_attempt_count,
                "layout_repair_attempt_count": page.layout_repair_attempt_count,
                "layout_coverage_ratio": page.layout_coverage_ratio,
                "layout_final_coverage_ratio": page.layout_final_coverage_ratio,
                "layout_final_coverage_verified": (page.layout_final_coverage_verified),
                "layout_unassigned_region_count": (page.layout_unassigned_region_count),
                "layout_pending_region_count": page.layout_pending_region_count,
                "layout_document_control_region_count": (page.layout_document_control_region_count),
                "layout_failure_code": page.layout_failure_code,
                "layout_evaluation": {
                    "status": page.layout_evaluation.status.value,
                    "reason_codes": list(page.layout_evaluation.reason_codes),
                    "fingerprint": page.layout_evaluation.fingerprint,
                    "coverage_ratio": page.layout_evaluation.coverage_ratio,
                    "pending_region_count": (page.layout_evaluation.pending_region_count),
                    "semantic_role_conflict_count": (
                        page.layout_evaluation.semantic_role_conflict_count
                    ),
                    "read_task_count": (page.layout_evaluation.read_task_count),
                    "suppressed_duplicate_count": (
                        page.layout_evaluation.suppressed_duplicate_count
                    ),
                    "schema_version": page.layout_evaluation.schema_version,
                },
                "omission_audit_status": page.omission_audit_status.value,
                "omission_audit_attempt_count": (page.omission_audit_attempt_count),
                "omission_audit_candidate_count": (page.omission_audit_candidate_count),
                "omission_audit_failure_code": page.omission_audit_failure_code,
            }
            for page in value.pages
        ],
        "observations": [
            {
                "id": item.id,
                "kind": item.kind.value,
                "value": item.value,
                "attachment_id": item.attachment_id,
                "page": item.page,
                "evidence_ref": item.evidence_ref,
                "evidence_text": item.evidence_text,
                "normalized_bbox": (
                    list(item.normalized_bbox) if item.normalized_bbox is not None else None
                ),
                "source": item.source.value,
                "source_confidence": item.source_confidence,
                "technical_status": item.technical_status,
                "region_id": item.region_id,
                "region_type": item.region_type.value,
                "subject_ref": item.subject_ref,
                "subject_hint": item.subject_hint,
                "feature_type_hint": (
                    item.feature_type_hint.value if item.feature_type_hint is not None else None
                ),
                "feature_label_hint": item.feature_label_hint,
                "binding_confidence_hint": item.binding_confidence_hint,
                "evidence_refs": list(item.evidence_refs),
                "sources": list(item.sources),
                "extractor_version": item.extractor_version,
                "binding_basis_hint": item.binding_basis_hint,
                "binding_evidence_bbox": (
                    list(item.binding_evidence_bbox)
                    if item.binding_evidence_bbox is not None
                    else None
                ),
                "normalized_value": item.normalized_value or item.value,
                "normalization_version": item.normalization_version,
                "schema_version": item.schema_version,
            }
            for item in value.observations
        ],
        "observation_outcomes": [
            {
                "region_id": item.region_id,
                "attachment_id": item.attachment_id,
                "page": item.page,
                "status": item.status.value,
                "observation_ids": list(item.observation_ids),
                "crop_ids": list(item.crop_ids),
                "issue_codes": list(item.issue_codes),
                "schema_version": item.schema_version,
            }
            for item in value.observation_outcomes
        ],
        "unassigned_observation_ids": list(value.unassigned_observation_ids),
        "observation_fingerprint": value.observation_fingerprint,
        "features": [
            {
                "id": item.id,
                "feature_type": item.feature_type.value,
                "label": item.label,
                "attachment_id": item.attachment_id,
                "page": item.page,
                "observation_ids": list(item.observation_ids),
                "schema_version": item.schema_version,
            }
            for item in value.features
        ],
        "bindings": [
            {
                "observation_id": item.observation_id,
                "feature_id": item.feature_id,
                "confidence": item.confidence,
                "status": item.status.value,
                "reason_codes": list(item.reason_codes),
                "view_region_id": item.view_region_id,
                "binding_evidence_bbox": (
                    list(item.binding_evidence_bbox)
                    if item.binding_evidence_bbox is not None
                    else None
                ),
                "schema_version": item.schema_version,
            }
            for item in value.bindings
        ],
        "binding_evaluation": (
            {
                "status": value.binding_evaluation.status.value,
                "observation_count": value.binding_evaluation.observation_count,
                "bound_count": value.binding_evaluation.bound_count,
                "ambiguous_count": value.binding_evaluation.ambiguous_count,
                "unbound_count": value.binding_evaluation.unbound_count,
                "issue_codes": list(value.binding_evaluation.issue_codes),
                "fingerprint": value.binding_evaluation.fingerprint,
                "eligible_observation_ids": list(
                    value.binding_evaluation.eligible_observation_ids
                ),
                "schema_version": value.binding_evaluation.schema_version,
            }
            if value.binding_evaluation is not None
            else None
        ),
        "views": [
            {
                "id": item.id,
                "attachment_id": item.attachment_id,
                "page": item.page,
                "view_type": item.view_type,
                "label": item.label,
                "normalized_bbox": list(item.normalized_bbox),
                "confidence": item.confidence,
                "region_id": item.region_id,
                "schema_version": item.schema_version,
            }
            for item in value.views
        ],
        "relations": [
            {
                "id": item.id,
                "relation_type": item.relation_type.value,
                "source_id": item.source_id,
                "target_id": item.target_id,
                "confidence": item.confidence,
                "status": item.status.value,
                "evidence_refs": list(item.evidence_refs),
                "reason_codes": list(item.reason_codes),
                "binding_evidence_bbox": (
                    list(item.binding_evidence_bbox)
                    if item.binding_evidence_bbox is not None
                    else None
                ),
                "schema_version": item.schema_version,
            }
            for item in value.relations
        ],
        "requirements": [
            {
                "id": item.id,
                "kind": item.kind.value,
                "field": item.field.value,
                "value": item.value,
                "observation_ids": list(item.observation_ids),
                "relation_ids": list(item.relation_ids),
                "evidence_refs": list(item.evidence_refs),
                "schema_version": item.schema_version,
            }
            for item in value.requirements
        ],
        "uncertainties": [
            {
                "id": item.id,
                "code": item.code,
                "detail": item.detail,
                "observation_ids": list(item.observation_ids),
                "relation_ids": list(item.relation_ids),
                "evidence_refs": list(item.evidence_refs),
                "impacts_quote": item.impacts_quote,
                "retryable": item.retryable,
                "region_ids": list(item.region_ids),
                "required_input": item.required_input,
                "schema_version": item.schema_version,
            }
            for item in value.uncertainties
        ],
        "comparison_fingerprint": value.comparison_fingerprint,
    }


def drawing_ir_from_payload(value: dict[str, Any]) -> DrawingIR:
    binding_evaluation = value.get("binding_evaluation")
    return DrawingIR(
        schema_version=str(value["schema_version"]),
        mode=DrawingIrMode(str(value["mode"])),
        report_id=str(value["report_id"]),
        pages=tuple(_page_from_payload(cast(dict[str, Any], item)) for item in value["pages"]),
        observations=tuple(
            _observation_from_payload(cast(dict[str, Any], item)) for item in value["observations"]
        ),
        observation_outcomes=tuple(
            DrawingObservationRegionOutcome(
                region_id=str(item["region_id"]),
                attachment_id=str(item["attachment_id"]),
                page=int(item["page"]),
                status=DrawingObservationRegionStatus(str(item["status"])),
                observation_ids=tuple(str(entry) for entry in item.get("observation_ids", ())),
                crop_ids=tuple(str(entry) for entry in item.get("crop_ids", ())),
                issue_codes=tuple(str(entry) for entry in item.get("issue_codes", ())),
                schema_version=str(item.get("schema_version", DRAWING_IR_SCHEMA_VERSION)),
            )
            for item in value.get("observation_outcomes", ())
        ),
        unassigned_observation_ids=tuple(
            str(item) for item in value.get("unassigned_observation_ids", ())
        ),
        observation_fingerprint=str(value.get("observation_fingerprint", "")),
        features=tuple(
            DrawingFeature(
                id=str(item["id"]),
                feature_type=DrawingFeatureType(str(item["feature_type"])),
                label=str(item["label"]),
                attachment_id=str(item["attachment_id"]),
                page=int(item["page"]) if item.get("page") is not None else None,
                observation_ids=tuple(str(entry) for entry in item["observation_ids"]),
                schema_version=str(item.get("schema_version", DRAWING_IR_SCHEMA_VERSION)),
            )
            for item in value["features"]
        ),
        bindings=tuple(
            DrawingFeatureBinding(
                observation_id=str(item["observation_id"]),
                feature_id=(
                    str(item["feature_id"]) if item.get("feature_id") is not None else None
                ),
                confidence=float(item["confidence"]),
                status=DrawingBindingStatus(str(item["status"])),
                reason_codes=tuple(str(entry) for entry in item["reason_codes"]),
                view_region_id=(
                    str(item["view_region_id"])
                    if item.get("view_region_id") is not None
                    else None
                ),
                binding_evidence_bbox=(
                    _bbox(item["binding_evidence_bbox"])
                    if item.get("binding_evidence_bbox") is not None
                    else None
                ),
                schema_version=str(item.get("schema_version", DRAWING_IR_SCHEMA_VERSION)),
            )
            for item in value["bindings"]
        ),
        binding_evaluation=(
            DrawingBindingEvaluation(
                status=DrawingBindingEvaluationStatus(
                    str(binding_evaluation["status"])
                ),
                observation_count=int(binding_evaluation["observation_count"]),
                bound_count=int(binding_evaluation["bound_count"]),
                ambiguous_count=int(binding_evaluation["ambiguous_count"]),
                unbound_count=int(binding_evaluation["unbound_count"]),
                issue_codes=tuple(
                    str(item) for item in binding_evaluation.get("issue_codes", ())
                ),
                fingerprint=str(binding_evaluation["fingerprint"]),
                eligible_observation_ids=tuple(
                    str(item)
                    for item in binding_evaluation.get(
                        "eligible_observation_ids",
                        tuple(
                            str(binding["observation_id"])
                            for binding in value["bindings"]
                        ),
                    )
                ),
                schema_version=str(
                    binding_evaluation.get(
                        "schema_version",
                        DRAWING_IR_SCHEMA_VERSION,
                    )
                ),
            )
            if isinstance(binding_evaluation, dict)
            else None
        ),
        views=tuple(
            DrawingView(
                id=str(item["id"]),
                attachment_id=str(item["attachment_id"]),
                page=int(item["page"]),
                view_type=str(item["view_type"]),
                label=str(item["label"]),
                normalized_bbox=_bbox(item["normalized_bbox"]),
                confidence=float(item["confidence"]),
                region_id=str(item["region_id"]),
                schema_version=str(item.get("schema_version", DRAWING_IR_SCHEMA_VERSION)),
            )
            for item in value.get("views", ())
        ),
        relations=tuple(
            DrawingRelation(
                id=str(item["id"]),
                relation_type=DrawingRelationType(str(item["relation_type"])),
                source_id=str(item["source_id"]),
                target_id=str(item["target_id"]),
                confidence=float(item["confidence"]),
                status=DrawingBindingStatus(str(item["status"])),
                evidence_refs=tuple(str(entry) for entry in item["evidence_refs"]),
                reason_codes=tuple(str(entry) for entry in item["reason_codes"]),
                binding_evidence_bbox=(
                    _bbox(item["binding_evidence_bbox"])
                    if item.get("binding_evidence_bbox") is not None
                    else None
                ),
                schema_version=str(item.get("schema_version", DRAWING_IR_SCHEMA_VERSION)),
            )
            for item in value.get("relations", ())
        ),
        requirements=tuple(
            DrawingRequirement(
                id=str(item["id"]),
                kind=DrawingRequirementKind(str(item["kind"])),
                field=DrawingFactKind(str(item["field"])),
                value=str(item["value"]),
                observation_ids=tuple(str(entry) for entry in item["observation_ids"]),
                relation_ids=tuple(str(entry) for entry in item["relation_ids"]),
                evidence_refs=tuple(str(entry) for entry in item["evidence_refs"]),
                schema_version=str(item.get("schema_version", DRAWING_IR_SCHEMA_VERSION)),
            )
            for item in value.get("requirements", ())
        ),
        uncertainties=tuple(
            DrawingUncertainty(
                id=str(item["id"]),
                code=str(item["code"]),
                detail=str(item["detail"]),
                observation_ids=tuple(str(entry) for entry in item["observation_ids"]),
                relation_ids=tuple(str(entry) for entry in item["relation_ids"]),
                evidence_refs=tuple(str(entry) for entry in item["evidence_refs"]),
                impacts_quote=bool(item["impacts_quote"]),
                retryable=bool(item["retryable"]),
                region_ids=tuple(str(entry) for entry in item.get("region_ids", ())),
                required_input=(
                    str(item["required_input"]) if item.get("required_input") is not None else None
                ),
                schema_version=str(item.get("schema_version", DRAWING_IR_SCHEMA_VERSION)),
            )
            for item in value.get("uncertainties", ())
        ),
        comparison_fingerprint=str(value.get("comparison_fingerprint", "")),
    )


def _page_from_payload(value: dict[str, Any]) -> DrawingPagePlan:
    quality = cast(dict[str, Any], value["quality"])
    layout_evaluation = cast(
        dict[str, Any],
        value.get("layout_evaluation", {}),
    )
    regions = tuple(
        DrawingRegion(
            id=str(item["id"]),
            attachment_id=str(item["attachment_id"]),
            page=int(item["page"]),
            region_type=DrawingRegionType(str(item["region_type"])),
            normalized_bbox=_bbox(item["normalized_bbox"]),
            confidence=float(item["confidence"]),
            label=str(item["label"]),
            source=DrawingLayoutSource(str(item.get("source", "deterministic_fallback"))),
            semantic_role=DrawingLayoutSemanticRole(str(item.get("semantic_role", "unknown"))),
            initial_region_type=(
                DrawingRegionType(str(item["initial_region_type"]))
                if item.get("initial_region_type") is not None
                else None
            ),
            initial_semantic_role=(
                DrawingLayoutSemanticRole(str(item["initial_semantic_role"]))
                if item.get("initial_semantic_role") is not None
                else None
            ),
            classification_source=DrawingRegionClassificationSource(
                str(item.get("classification_source", "initial_layout"))
            ),
            classification_evidence_refs=tuple(
                str(reference) for reference in item.get("classification_evidence_refs", ())
            ),
            schema_version=str(item.get("schema_version", DRAWING_IR_SCHEMA_VERSION)),
        )
        for item in value["regions"]
    )
    legacy_pending_count, legacy_document_control_count = drawing_layout_region_counts(regions)
    return DrawingPagePlan(
        attachment_id=str(value["attachment_id"]),
        attachment_sha256=str(value["attachment_sha256"]),
        page=int(value["page"]),
        quality=DrawingPageQuality(
            width=int(quality["width"]),
            height=int(quality["height"]),
            contrast=float(quality["contrast"]),
            edge_density=float(quality["edge_density"]),
            score=float(quality["score"]),
            status=DrawingPageQualityStatus(str(quality["status"])),
            reason_codes=tuple(str(item) for item in quality["reason_codes"]),
            schema_version=str(quality.get("schema_version", DRAWING_IR_SCHEMA_VERSION)),
        ),
        regions=regions,
        whole_page_ref=str(
            value.get(
                "whole_page_ref",
                f"drawing:{value['attachment_sha256']}:page:{value['page']}",
            )
        ),
        crops=tuple(
            DrawingCropPlan(
                id=str(item["id"]),
                attachment_id=str(item["attachment_id"]),
                page=int(item["page"]),
                region_id=str(item["region_id"]),
                normalized_bbox=_bbox(item["normalized_bbox"]),
                purpose=DrawingRegionType(str(item["purpose"])),
                minimum_scale=float(item["minimum_scale"]),
                processing_method=DrawingCropProcessingMethod(
                    str(item.get("processing_method", "unassigned"))
                ),
                processing_status=DrawingCropProcessingStatus(
                    str(item.get("processing_status", "planned"))
                ),
                attempt_count=int(item.get("attempt_count", 0)),
                candidate_count=int(item.get("candidate_count", 0)),
                failure_code=(
                    str(item["failure_code"]) if item.get("failure_code") is not None else None
                ),
                elapsed_ms=(
                    int(item["elapsed_ms"]) if item.get("elapsed_ms") is not None else None
                ),
                tile_index=int(item.get("tile_index", 1)),
                tile_count=int(item.get("tile_count", 1)),
                retry_strategy=(
                    DrawingCropRetryStrategy(str(item["retry_strategy"]))
                    if item.get("retry_strategy") is not None
                    else None
                ),
                source_region_ids=tuple(
                    str(reference)
                    for reference in item.get(
                        "source_region_ids",
                        (str(item["region_id"]),),
                    )
                ),
                schema_version=str(item.get("schema_version", DRAWING_IR_SCHEMA_VERSION)),
            )
            for item in value.get("crops", ())
        ),
        issue_codes=tuple(str(item) for item in value.get("issue_codes", ())),
        retryable=bool(value.get("retryable", False)),
        layout_source=DrawingLayoutSource(
            str(value.get("layout_source", "deterministic_fallback"))
        ),
        layout_status=DrawingCropProcessingStatus(str(value.get("layout_status", "planned"))),
        layout_attempt_count=int(value.get("layout_attempt_count", 0)),
        layout_repair_attempt_count=int(value.get("layout_repair_attempt_count", 0)),
        layout_coverage_ratio=float(value.get("layout_coverage_ratio", 0)),
        layout_final_coverage_ratio=float(
            value.get(
                "layout_final_coverage_ratio",
                value.get("layout_coverage_ratio", 0),
            )
        ),
        layout_final_coverage_verified=bool(value.get("layout_final_coverage_verified", False)),
        layout_unassigned_region_count=int(value.get("layout_unassigned_region_count", 0)),
        layout_pending_region_count=int(
            value.get(
                "layout_pending_region_count",
                legacy_pending_count,
            )
        ),
        layout_document_control_region_count=int(
            value.get(
                "layout_document_control_region_count",
                legacy_document_control_count,
            )
        ),
        layout_failure_code=(
            str(value["layout_failure_code"])
            if value.get("layout_failure_code") is not None
            else None
        ),
        layout_evaluation=DrawingLayoutEvaluation(
            status=DrawingLayoutAcceptanceStatus(
                str(layout_evaluation.get("status", "unverified"))
            ),
            reason_codes=tuple(str(item) for item in layout_evaluation.get("reason_codes", ())),
            fingerprint=str(layout_evaluation.get("fingerprint", "")),
            coverage_ratio=float(layout_evaluation.get("coverage_ratio", 0)),
            pending_region_count=int(layout_evaluation.get("pending_region_count", 0)),
            semantic_role_conflict_count=int(
                layout_evaluation.get(
                    "semantic_role_conflict_count",
                    0,
                )
            ),
            read_task_count=int(layout_evaluation.get("read_task_count", 0)),
            suppressed_duplicate_count=int(layout_evaluation.get("suppressed_duplicate_count", 0)),
            schema_version=str(
                layout_evaluation.get(
                    "schema_version",
                    DRAWING_IR_SCHEMA_VERSION,
                )
            ),
        ),
        omission_audit_status=DrawingCropProcessingStatus(
            str(value.get("omission_audit_status", "planned"))
        ),
        omission_audit_attempt_count=int(value.get("omission_audit_attempt_count", 0)),
        omission_audit_candidate_count=int(value.get("omission_audit_candidate_count", 0)),
        omission_audit_failure_code=(
            str(value["omission_audit_failure_code"])
            if value.get("omission_audit_failure_code") is not None
            else None
        ),
        schema_version=str(value.get("schema_version", DRAWING_IR_SCHEMA_VERSION)),
    )


def _observation_from_payload(value: dict[str, Any]) -> DrawingObservation:
    bbox_value = value.get("normalized_bbox")
    return DrawingObservation(
        id=str(value["id"]),
        kind=DrawingFactKind(str(value["kind"])),
        value=str(value["value"]),
        attachment_id=str(value["attachment_id"]),
        page=int(value["page"]),
        evidence_ref=str(value["evidence_ref"]),
        evidence_text=str(value["evidence_text"]),
        normalized_bbox=_bbox(bbox_value) if bbox_value is not None else None,
        source=DrawingObservationSource(str(value["source"])),
        source_confidence=float(value["source_confidence"]),
        technical_status=str(value["technical_status"]),
        region_id=str(value["region_id"]) if value.get("region_id") is not None else None,
        region_type=DrawingRegionType(str(value["region_type"])),
        subject_ref=(str(value["subject_ref"]) if value.get("subject_ref") is not None else None),
        subject_hint=(
            str(value["subject_hint"]) if value.get("subject_hint") is not None else None
        ),
        feature_type_hint=(
            DrawingFeatureType(str(value["feature_type_hint"]))
            if value.get("feature_type_hint") is not None
            else None
        ),
        feature_label_hint=(
            str(value["feature_label_hint"])
            if value.get("feature_label_hint") is not None
            else None
        ),
        binding_confidence_hint=(
            float(value["binding_confidence_hint"])
            if value.get("binding_confidence_hint") is not None
            else None
        ),
        evidence_refs=tuple(
            str(item) for item in value.get("evidence_refs", (str(value["evidence_ref"]),))
        ),
        sources=tuple(str(item) for item in value.get("sources", (str(value["source"]),))),
        extractor_version=str(value.get("extractor_version", "legacy")),
        binding_basis_hint=(
            str(value["binding_basis_hint"])
            if value.get("binding_basis_hint") is not None
            else None
        ),
        binding_evidence_bbox=(
            _bbox(value["binding_evidence_bbox"])
            if value.get("binding_evidence_bbox") is not None
            else None
        ),
        normalized_value=str(value.get("normalized_value", value["value"])),
        normalization_version=str(value.get("normalization_version", "drawing-observation.v1")),
        schema_version=str(value.get("schema_version", DRAWING_IR_SCHEMA_VERSION)),
    )


def _bbox(value: object) -> NormalizedBbox:
    items = tuple(float(item) for item in cast(list[Any], value))
    if len(items) != 4:
        raise ValueError("Drawing IR bboxes require four values.")
    result = (items[0], items[1], items[2], items[3])
    _validate_bbox(result)
    return result


def _validate_bbox(value: NormalizedBbox) -> None:
    x, y, width, height = value
    if not all(0 <= item <= 1 for item in value):
        raise ValueError("Drawing IR bbox values must be normalized.")
    if width <= 0 or height <= 0 or x + width > 1 or y + height > 1:
        raise ValueError("Drawing IR bbox must have a valid area.")


def _validate_schema_version(value: str) -> None:
    if value != DRAWING_IR_SCHEMA_VERSION:
        raise ValueError("Unsupported nested Drawing IR schema version.")
