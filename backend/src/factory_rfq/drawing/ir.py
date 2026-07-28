"""Versioned, evidence-first intermediate representation for drawing understanding.

The IR is intentionally independent from quoting decisions.  It records what was
observed, where it was observed, and how confidently that observation was bound to
one physical feature.  Downstream modules may consume it, but M0-M4 only produce it
in shadow mode.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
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


class DrawingRegionType(StrEnum):
    DRAWING_VIEW = "drawing_view"
    DIMENSION_CLUSTER = "dimension_cluster"
    TITLE_BLOCK = "title_block"
    TECHNICAL_REQUIREMENTS = "technical_requirements"
    GENERAL_TOLERANCE = "general_tolerance"
    UNKNOWN = "unknown"


class DrawingObservationSource(StrEnum):
    PDF_TEXT = "pdf_text"
    OCR = "ocr"
    VISION = "vision"
    CAD = "cad"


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


@dataclass(frozen=True, slots=True)
class DrawingPageQuality:
    width: int
    height: int
    contrast: float
    edge_density: float
    score: float
    status: DrawingPageQualityStatus
    reason_codes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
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
class DrawingRegion:
    id: str
    attachment_id: str
    page: int
    region_type: DrawingRegionType
    normalized_bbox: NormalizedBbox
    confidence: float
    label: str

    def __post_init__(self) -> None:
        if not self.id.strip() or not self.attachment_id.strip() or not self.label.strip():
            raise ValueError("Drawing regions require identity, attachment and label.")
        if self.page < 1 or not 0 <= self.confidence <= 1:
            raise ValueError("Drawing region page or confidence is invalid.")
        _validate_bbox(self.normalized_bbox)


@dataclass(frozen=True, slots=True)
class DrawingPagePlan:
    attachment_id: str
    attachment_sha256: str
    page: int
    quality: DrawingPageQuality
    regions: tuple[DrawingRegion, ...]

    def __post_init__(self) -> None:
        if not self.attachment_id.strip() or len(self.attachment_sha256) != 64:
            raise ValueError("Drawing page plans require attachment identity.")
        if self.page < 1:
            raise ValueError("Drawing page plan page must be positive.")
        if len({item.id for item in self.regions}) != len(self.regions):
            raise ValueError("Drawing page plan region ids must be unique.")
        if any(
            item.attachment_id != self.attachment_id or item.page != self.page
            for item in self.regions
        ):
            raise ValueError("Drawing page plan regions must belong to their page.")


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
    region_type: DrawingRegionType | None = None
    feature_type: DrawingFeatureType | None = None
    feature_label: str | None = None
    binding_confidence: float | None = None

    def __post_init__(self) -> None:
        if not self.attachment_id.strip() or not self.value.strip() or self.page < 1:
            raise ValueError("Drawing extraction hints require a bounded observation.")
        _validate_bbox(self.normalized_bbox)
        if self.feature_label is not None and not self.feature_label.strip():
            raise ValueError("Drawing extraction feature labels cannot be empty.")
        if self.binding_confidence is not None and not 0 <= self.binding_confidence <= 1:
            raise ValueError("Drawing extraction binding confidence must be normalized.")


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

    def __post_init__(self) -> None:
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


@dataclass(frozen=True, slots=True)
class DrawingFeature:
    id: str
    feature_type: DrawingFeatureType
    label: str
    attachment_id: str
    page: int | None
    observation_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.id.strip() or not self.label.strip() or not self.attachment_id.strip():
            raise ValueError("Drawing features require identity, label and attachment.")
        if self.page is not None and self.page < 1:
            raise ValueError("Drawing feature pages must be positive.")
        if not self.observation_ids or any(not item.strip() for item in self.observation_ids):
            raise ValueError("Drawing features require observation ids.")
        if len(set(self.observation_ids)) != len(self.observation_ids):
            raise ValueError("Drawing feature observation ids must be unique.")


@dataclass(frozen=True, slots=True)
class DrawingFeatureBinding:
    observation_id: str
    feature_id: str | None
    confidence: float
    status: DrawingBindingStatus
    reason_codes: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.observation_id.strip() or not 0 <= self.confidence <= 1:
            raise ValueError("Drawing feature bindings require identity and confidence.")
        if self.feature_id is not None and not self.feature_id.strip():
            raise ValueError("Drawing feature binding feature ids cannot be empty.")
        if self.status is DrawingBindingStatus.BOUND and self.feature_id is None:
            raise ValueError("Bound drawing observations require a feature.")
        if not self.reason_codes or any(not item.strip() for item in self.reason_codes):
            raise ValueError("Drawing feature bindings require reason codes.")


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
class DrawingIR:
    schema_version: str
    mode: DrawingIrMode
    report_id: str
    pages: tuple[DrawingPagePlan, ...]
    observations: tuple[DrawingObservation, ...]
    features: tuple[DrawingFeature, ...]
    bindings: tuple[DrawingFeatureBinding, ...]

    def __post_init__(self) -> None:
        if self.schema_version != DRAWING_IR_SCHEMA_VERSION:
            raise ValueError("Unsupported Drawing IR schema version.")
        if not self.report_id.strip():
            raise ValueError("Drawing IR requires a report id.")
        observation_ids = {item.id for item in self.observations}
        if len(observation_ids) != len(self.observations):
            raise ValueError("Drawing IR observation ids must be unique.")
        if {item.observation_id for item in self.bindings} != observation_ids:
            raise ValueError("Drawing IR requires exactly one binding per observation.")
        graph = DrawingFeatureGraph(self.features, self.bindings)
        if any(
            observation_id not in observation_ids
            for feature in graph.features
            for observation_id in feature.observation_ids
        ):
            raise ValueError("Drawing features must reference known observations.")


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
                "quality": {
                    "width": page.quality.width,
                    "height": page.quality.height,
                    "contrast": page.quality.contrast,
                    "edge_density": page.quality.edge_density,
                    "score": page.quality.score,
                    "status": page.quality.status.value,
                    "reason_codes": list(page.quality.reason_codes),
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
                    }
                    for region in page.regions
                ],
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
                    list(item.normalized_bbox)
                    if item.normalized_bbox is not None
                    else None
                ),
                "source": item.source.value,
                "source_confidence": item.source_confidence,
                "technical_status": item.technical_status,
                "region_id": item.region_id,
                "region_type": item.region_type.value,
                "subject_ref": item.subject_ref,
                "subject_hint": item.subject_hint,
                "feature_type_hint": (
                    item.feature_type_hint.value
                    if item.feature_type_hint is not None
                    else None
                ),
                "feature_label_hint": item.feature_label_hint,
                "binding_confidence_hint": item.binding_confidence_hint,
            }
            for item in value.observations
        ],
        "features": [
            {
                "id": item.id,
                "feature_type": item.feature_type.value,
                "label": item.label,
                "attachment_id": item.attachment_id,
                "page": item.page,
                "observation_ids": list(item.observation_ids),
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
            }
            for item in value.bindings
        ],
    }


def drawing_ir_from_payload(value: dict[str, Any]) -> DrawingIR:
    return DrawingIR(
        schema_version=str(value["schema_version"]),
        mode=DrawingIrMode(str(value["mode"])),
        report_id=str(value["report_id"]),
        pages=tuple(_page_from_payload(cast(dict[str, Any], item)) for item in value["pages"]),
        observations=tuple(
            _observation_from_payload(cast(dict[str, Any], item))
            for item in value["observations"]
        ),
        features=tuple(
            DrawingFeature(
                id=str(item["id"]),
                feature_type=DrawingFeatureType(str(item["feature_type"])),
                label=str(item["label"]),
                attachment_id=str(item["attachment_id"]),
                page=int(item["page"]) if item.get("page") is not None else None,
                observation_ids=tuple(str(entry) for entry in item["observation_ids"]),
            )
            for item in value["features"]
        ),
        bindings=tuple(
            DrawingFeatureBinding(
                observation_id=str(item["observation_id"]),
                feature_id=(
                    str(item["feature_id"])
                    if item.get("feature_id") is not None
                    else None
                ),
                confidence=float(item["confidence"]),
                status=DrawingBindingStatus(str(item["status"])),
                reason_codes=tuple(str(entry) for entry in item["reason_codes"]),
            )
            for item in value["bindings"]
        ),
    )


def _page_from_payload(value: dict[str, Any]) -> DrawingPagePlan:
    quality = cast(dict[str, Any], value["quality"])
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
        ),
        regions=tuple(
            DrawingRegion(
                id=str(item["id"]),
                attachment_id=str(item["attachment_id"]),
                page=int(item["page"]),
                region_type=DrawingRegionType(str(item["region_type"])),
                normalized_bbox=_bbox(item["normalized_bbox"]),
                confidence=float(item["confidence"]),
                label=str(item["label"]),
            )
            for item in value["regions"]
        ),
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
        subject_ref=(
            str(value["subject_ref"]) if value.get("subject_ref") is not None else None
        ),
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
