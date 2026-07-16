"""Bounded page-layout relationships shared by drawing extractors."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from .model import ParsedDrawingRegion

NormalizedBbox = tuple[float, float, float, float]


class TitleLayoutIndex:
    """Assign each nearby value to at most one title label in bounded O(n²)."""

    def __init__(
        self,
        regions: Sequence[ParsedDrawingRegion],
        *,
        is_title_label: Callable[[str], bool],
    ) -> None:
        labels = tuple(
            region
            for region in regions
            if region.normalized_bbox is not None
            and is_title_label(normalized_region_text(region))
        )
        owned: dict[int, list[tuple[float, ParsedDrawingRegion]]] = {}
        for value in regions:
            if value.normalized_bbox is None:
                continue
            text = normalized_region_text(value)
            if not text or is_title_label(text):
                continue
            owners = sorted(
                (score, label.line)
                for label in labels
                if (score := _title_relationship_score(label, value)) is not None
            )
            if not owners:
                continue
            if len(owners) > 1 and abs(owners[0][0] - owners[1][0]) < 1e-9:
                continue
            score, label_line = owners[0]
            owned.setdefault(label_line, []).append((score, value))
        self._owned = {
            label_line: tuple(sorted(candidates, key=lambda item: item[0]))
            for label_line, candidates in owned.items()
        }

    def nearest_value(
        self,
        label: ParsedDrawingRegion | None,
        *,
        is_valid_value: Callable[[str], bool],
    ) -> ParsedDrawingRegion | None:
        if label is None:
            return None
        return next(
            (
                value
                for _, value in self._owned.get(label.line, ())
                if is_valid_value(normalized_region_text(value))
            ),
            None,
        )


def nearest_horizontal_value(
    label: ParsedDrawingRegion | None,
    regions: Sequence[ParsedDrawingRegion],
    *,
    is_title_label: Callable[[str], bool],
) -> ParsedDrawingRegion | None:
    if label is None or label.normalized_bbox is None:
        return None
    label_x, label_y, label_width, label_height = label.normalized_bbox
    label_right = label_x + label_width
    candidates: list[tuple[float, ParsedDrawingRegion]] = []
    for region in regions:
        if region.line == label.line or region.normalized_bbox is None:
            continue
        text = normalized_region_text(region)
        if not text or is_title_label(text):
            continue
        x, y, _, height = region.normalized_bbox
        horizontal_gap = x - label_right
        center_delta = abs((y + height / 2) - (label_y + label_height / 2))
        if not -0.01 <= horizontal_gap <= 0.12 or center_delta > 0.012:
            continue
        candidates.append((abs(horizontal_gap) + center_delta * 3, region))
    if not candidates:
        return None
    return min(candidates, key=lambda item: item[0])[1]


def nearest_marker(
    source: ParsedDrawingRegion | None,
    regions: Sequence[ParsedDrawingRegion],
    marker: str,
) -> ParsedDrawingRegion | None:
    if source is None or source.normalized_bbox is None:
        return None
    source_x, source_y, source_width, source_height = source.normalized_bbox
    source_center_y = source_y + source_height / 2
    candidates: list[tuple[float, ParsedDrawingRegion]] = []
    for region in regions:
        if (
            region.normalized_bbox is None
            or normalized_region_text(region) != marker
        ):
            continue
        x, y, _, height = region.normalized_bbox
        center_delta = abs((y + height / 2) - source_center_y)
        horizontal_gap = x - (source_x + source_width)
        if -0.03 <= horizontal_gap <= 0.04 and center_delta <= 0.01:
            candidates.append((abs(horizontal_gap) + center_delta * 3, region))
    if not candidates:
        return None
    return min(candidates, key=lambda item: item[0])[1]


def union_region_bboxes(
    regions: Sequence[ParsedDrawingRegion | None],
) -> NormalizedBbox | None:
    if not regions or any(
        region is None or region.normalized_bbox is None for region in regions
    ):
        return None
    boxes = [
        region.normalized_bbox
        for region in regions
        if region is not None and region.normalized_bbox is not None
    ]
    x = min(box[0] for box in boxes)
    y = min(box[1] for box in boxes)
    right = max(box[0] + box[2] for box in boxes)
    bottom = max(box[1] + box[3] for box in boxes)
    return tuple(
        round(value, 12)
        for value in (x, y, right - x, bottom - y)
    )  # type: ignore[return-value]


def normalized_region_text(region: ParsedDrawingRegion) -> str:
    return " ".join(region.text.strip().split())


def _title_relationship_score(
    label: ParsedDrawingRegion,
    value: ParsedDrawingRegion,
) -> float | None:
    if label.normalized_bbox is None or value.normalized_bbox is None:
        return None
    label_x, label_y, label_width, label_height = label.normalized_bbox
    value_x, value_y, _, value_height = value.normalized_bbox
    scores: list[float] = []

    horizontal_gap = value_x - (label_x + label_width)
    center_delta = abs(
        (value_y + value_height / 2) - (label_y + label_height / 2)
    )
    if -0.01 <= horizontal_gap <= 0.20 and center_delta <= 0.012:
        scores.append(abs(horizontal_gap) + center_delta * 3)

    vertical_gap = value_y - (label_y + label_height)
    start_delta = value_x - label_x
    if -0.005 <= vertical_gap <= 0.04 and -0.005 <= start_delta <= 0.15:
        scores.append(abs(vertical_gap) * 3 + abs(start_delta))

    return min(scores) if scores else None
