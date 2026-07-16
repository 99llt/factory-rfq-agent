"""Conservative spatial candidates for vector-text machining annotations."""

from __future__ import annotations

import re
from dataclasses import dataclass
from math import hypot

from .layout import union_region_bboxes
from .model import (
    DrawingEvidenceKind,
    DrawingFactKind,
    ParsedDrawingPage,
    ParsedDrawingRegion,
)

_NUMBER = re.compile(
    r"^(?P<prefix>[Ø⌀R]?)\s*(?P<number>\d+(?:[.,]\d+)?)"
    r"(?P<fit>\s*[A-Za-z]\d+)?$"
)
_DATUM = re.compile(r"^[A-Z]$")


@dataclass(frozen=True, slots=True)
class SpatialDrawingCandidate:
    kind: DrawingFactKind
    value: str
    line: int
    evidence_text: str
    normalized_bbox: tuple[float, float, float, float]
    confidence: float


@dataclass(frozen=True, slots=True)
class SpatialDrawingExtraction:
    candidates: tuple[SpatialDrawingCandidate, ...]
    blocker_codes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _NumberRegion:
    region: ParsedDrawingRegion
    rendered: str
    numeric: float
    is_plain: bool
    has_explicit_prefix: bool


def extract_spatial_drawing_candidates(
    page: ParsedDrawingPage,
    *,
    max_regions: int,
) -> SpatialDrawingExtraction:
    if max_regions < 1:
        raise ValueError("Spatial drawing region limit must be positive.")
    if len(page.regions) > max_regions:
        return SpatialDrawingExtraction(
            candidates=(),
            blocker_codes=("drawing_spatial_analysis_budget_exceeded",),
        )
    regions = tuple(
        region
        for region in page.regions
        if region.normalized_bbox is not None
        and region.kind is not DrawingEvidenceKind.OCR_TEXT
    )
    numbers = tuple(
        number
        for region in regions
        if (number := _as_number_region(region)) is not None
    )
    used_nominals: set[int] = set()
    used_tolerances: set[int] = set()
    candidates: list[SpatialDrawingCandidate] = []
    possible_control_frame_cluster = False

    for sign in (region for region in regions if _text(region) in {"+", "-", "±"}):
        tolerance = _nearest_signed_tolerance(sign, numbers, used_tolerances)
        if tolerance is None:
            continue
        nominal = _nearest_nominal(sign, tolerance, numbers, used_nominals)
        if nominal is None:
            continue
        used_nominals.add(nominal.region.line)
        used_tolerances.add(tolerance.region.line)
        sign_text = _text(sign)
        deviation = _canonical_number(tolerance.rendered)
        nominal_text = _canonical_number(nominal.rendered)
        if sign_text == "±":
            value = f"{nominal_text} ±{deviation}"
            if not nominal.has_explicit_prefix:
                value = f"symbol unresolved | {value}"
            kind = DrawingFactKind.DIMENSIONAL_TOLERANCE
            confidence = 0.82
        else:
            value = (
                "dimension text cluster | "
                f"nominal {nominal_text} | sign {sign_text} | deviation {deviation}"
            )
            kind = DrawingFactKind.UNRESOLVED_ANNOTATION
            confidence = 0.52
        candidates.append(
            _candidate(
                kind=kind,
                value=value,
                regions=(nominal.region, sign, tolerance.region),
                confidence=confidence,
            )
        )

    for nominal in numbers:
        if nominal.region.line in used_nominals or nominal.numeric <= 0:
            continue
        tolerance = _nearest_symmetric_tolerance(
            nominal,
            numbers,
            used_tolerances,
        )
        if tolerance is None:
            continue
        used_nominals.add(nominal.region.line)
        used_tolerances.add(tolerance.region.line)
        value = (
            "dimension text cluster | "
            f"nominal {_canonical_number(nominal.rendered)} | "
            f"adjacent {_canonical_number(tolerance.rendered)}"
        )
        candidates.append(
            _candidate(
                kind=DrawingFactKind.UNRESOLVED_ANNOTATION,
                value=value,
                regions=(nominal.region, tolerance.region),
                confidence=0.46,
            )
        )

    for tolerance in numbers:
        if not tolerance.is_plain or tolerance.numeric > 1:
            continue
        datum = _nearest_datum(tolerance.region, regions)
        if datum is None:
            continue
        possible_control_frame_cluster = True
        candidates.append(
            _candidate(
                kind=DrawingFactKind.UNRESOLVED_ANNOTATION,
                value=(
                    "possible control-frame text cluster | "
                    f"value {_canonical_number(tolerance.rendered)} | "
                    f"datum-like {_text(datum)}"
                ),
                regions=(tolerance.region, datum),
                confidence=0.35,
            )
        )

    unique: dict[tuple[DrawingFactKind, str, int], SpatialDrawingCandidate] = {}
    for candidate in candidates:
        unique.setdefault(
            (candidate.kind, candidate.value.casefold(), candidate.line),
            candidate,
        )
    unique_candidates = tuple(unique.values())
    blockers: list[str] = []
    if any(
        candidate.kind is DrawingFactKind.UNRESOLVED_ANNOTATION
        for candidate in unique_candidates
    ):
        blockers.append("drawing_annotation_requires_visual_review")
    if possible_control_frame_cluster:
        blockers.append(
            "possible_geometric_tolerance_graphics_require_visual_review"
        )
    return SpatialDrawingExtraction(
        candidates=unique_candidates,
        blocker_codes=tuple(blockers),
    )


def _as_number_region(region: ParsedDrawingRegion) -> _NumberRegion | None:
    text = _text(region)
    match = _NUMBER.fullmatch(text)
    if match is None:
        return None
    numeric = float(match.group("number").replace(",", "."))
    return _NumberRegion(
        region=region,
        rendered=text,
        numeric=numeric,
        is_plain=not match.group("prefix") and not match.group("fit"),
        has_explicit_prefix=bool(match.group("prefix")),
    )


def _nearest_signed_tolerance(
    sign: ParsedDrawingRegion,
    numbers: tuple[_NumberRegion, ...],
    used: set[int],
) -> _NumberRegion | None:
    scored: list[tuple[float, _NumberRegion]] = []
    for number in numbers:
        if number.region.line in used or not number.is_plain or not 0 < number.numeric <= 1:
            continue
        distance = _center_distance(sign, number.region)
        if distance <= 0.035:
            scored.append((distance, number))
    return min(scored, default=(0.0, None), key=lambda item: item[0])[1]


def _nearest_nominal(
    sign: ParsedDrawingRegion,
    tolerance: _NumberRegion,
    numbers: tuple[_NumberRegion, ...],
    used: set[int],
) -> _NumberRegion | None:
    scored: list[tuple[float, _NumberRegion]] = []
    for number in numbers:
        if (
            number.region.line in used
            or number.region.line == tolerance.region.line
            or number.numeric < tolerance.numeric * 5
        ):
            continue
        distance = min(
            _center_distance(sign, number.region),
            _center_distance(tolerance.region, number.region),
        )
        if distance <= 0.075:
            scored.append((distance, number))
    return min(scored, default=(0.0, None), key=lambda item: item[0])[1]


def _nearest_symmetric_tolerance(
    nominal: _NumberRegion,
    numbers: tuple[_NumberRegion, ...],
    used: set[int],
) -> _NumberRegion | None:
    nominal_box = nominal.region.normalized_bbox
    if nominal_box is None:
        return None
    x, y, width, height = nominal_box
    scored: list[tuple[float, _NumberRegion]] = []
    for number in numbers:
        if (
            number.region.line in used
            or number.region.line == nominal.region.line
            or not number.is_plain
            or not 0 < number.numeric < nominal.numeric
            or number.numeric > 1
            or number.region.normalized_bbox is None
        ):
            continue
        other_x, other_y, _, other_height = number.region.normalized_bbox
        horizontal_gap = other_x - (x + width)
        center_delta = abs((other_y + other_height / 2) - (y + height / 2))
        if -0.006 <= horizontal_gap <= 0.025 and center_delta <= 0.007:
            scored.append((abs(horizontal_gap) + center_delta * 3, number))
    return min(scored, default=(0.0, None), key=lambda item: item[0])[1]


def _nearest_datum(
    tolerance: ParsedDrawingRegion,
    regions: tuple[ParsedDrawingRegion, ...],
) -> ParsedDrawingRegion | None:
    bbox = tolerance.normalized_bbox
    if bbox is None:
        return None
    x, y, width, height = bbox
    scored: list[tuple[float, ParsedDrawingRegion]] = []
    for region in regions:
        if region.line == tolerance.line or not _DATUM.fullmatch(_text(region)):
            continue
        other = region.normalized_bbox
        if other is None:
            continue
        other_x, other_y, _, other_height = other
        gap = other_x - (x + width)
        center_delta = abs((other_y + other_height / 2) - (y + height / 2))
        if -0.006 <= gap <= 0.025 and center_delta <= 0.008:
            scored.append((abs(gap) + center_delta * 3, region))
    return min(scored, default=(0.0, None), key=lambda item: item[0])[1]


def _candidate(
    *,
    kind: DrawingFactKind,
    value: str,
    regions: tuple[ParsedDrawingRegion, ...],
    confidence: float,
) -> SpatialDrawingCandidate:
    bbox = union_region_bboxes(regions)
    if bbox is None:
        raise ValueError("Spatial drawing candidates require complete bounded evidence.")
    return SpatialDrawingCandidate(
        kind=kind,
        value=value,
        line=regions[0].line,
        evidence_text=" | ".join(_text(region) for region in regions),
        normalized_bbox=bbox,
        confidence=confidence,
    )


def _center_distance(left: ParsedDrawingRegion, right: ParsedDrawingRegion) -> float:
    left_box = left.normalized_bbox
    right_box = right.normalized_bbox
    if left_box is None or right_box is None:
        return 1.0
    left_center = (left_box[0] + left_box[2] / 2, left_box[1] + left_box[3] / 2)
    right_center = (right_box[0] + right_box[2] / 2, right_box[1] + right_box[3] / 2)
    return hypot(left_center[0] - right_center[0], left_center[1] - right_center[1])


def _canonical_number(value: str) -> str:
    return value.replace(",", ".")


def _text(region: ParsedDrawingRegion) -> str:
    return " ".join(region.text.strip().split())
