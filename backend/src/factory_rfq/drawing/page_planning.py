"""Deterministic M2 page-quality checks and conservative layout proposals."""

from __future__ import annotations

import json
from collections import deque
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from typing import TYPE_CHECKING

from PIL import Image, ImageFilter, ImageStat, UnidentifiedImageError

from .ir import (
    DrawingCropPlan,
    DrawingCropProcessingStatus,
    DrawingExtractionHint,
    DrawingLayoutAcceptanceStatus,
    DrawingLayoutEvaluation,
    DrawingLayoutRegion,
    DrawingLayoutSemanticRole,
    DrawingLayoutSource,
    DrawingPagePlan,
    DrawingPageQuality,
    DrawingPageQualityStatus,
    DrawingRegion,
    DrawingRegionClassificationSource,
    DrawingRegionType,
    NormalizedBbox,
    drawing_layout_region_counts,
)

if TYPE_CHECKING:
    from .vision import RenderedDrawingPage

_M1_LAYOUT_ACCEPTANCE_COVERAGE = 0.9
_M1_LAYOUT_HARD_FAILURE_COVERAGE = 0.6


def plan_drawing_page(page: RenderedDrawingPage) -> DrawingPagePlan:
    quality = _page_quality(page)
    regions = tuple(
        DrawingRegion(
            id=_region_id(page, region_type, bbox),
            attachment_id=page.attachment_id,
            page=page.page,
            region_type=region_type,
            normalized_bbox=bbox,
            confidence=confidence,
            label=label,
        )
        for region_type, bbox, confidence, label in _localized_layout(page)
    )
    issue_codes = tuple(f"drawing_page_{reason}" for reason in quality.reason_codes)
    crops = _crops(page, regions)
    return DrawingPagePlan(
        attachment_id=page.attachment_id,
        attachment_sha256=page.attachment_sha256,
        page=page.page,
        quality=quality,
        regions=regions,
        whole_page_ref=f"drawing:{page.attachment_sha256}:page:{page.page}",
        crops=crops,
        issue_codes=issue_codes,
        retryable=quality.status is not DrawingPageQualityStatus.READABLE,
    )


def refine_page_plan(
    plan: DrawingPagePlan,
    hints: tuple[DrawingExtractionHint, ...],
) -> DrawingPagePlan:
    """Add evidence-localized regions while preserving conservative fallbacks."""

    if plan.layout_source is DrawingLayoutSource.VISION:
        # The dynamic page map is already the provider's coarse layout. Fact-
        # sized evidence boxes must not be promoted into dozens of fake regions.
        return plan
    regions = {item.id: item for item in plan.regions}
    for hint in hints:
        region_type = hint.region_type
        if region_type is None or region_type is DrawingRegionType.UNKNOWN:
            continue
        region = DrawingRegion(
            id=_hint_region_id(plan, hint),
            attachment_id=plan.attachment_id,
            page=plan.page,
            region_type=region_type,
            normalized_bbox=_expanded_bbox(hint.normalized_bbox),
            confidence=0.85,
            label=f"{region_type.value}（视觉定位）",
        )
        regions.setdefault(region.id, region)
    ordered_regions = tuple(sorted(regions.values(), key=lambda item: item.id))
    return replace(
        plan,
        regions=ordered_regions,
        # Crop plans are the regions actually scheduled for extraction. Visual
        # hints may refine the inspectable layout after extraction, but must not
        # create new "planned" crops that were never sent to the provider.
        crops=plan.crops,
    )


def reclassify_provisional_region_from_local_evidence(
    plan: DrawingPagePlan,
    *,
    source_region: NormalizedBbox,
    region_type: DrawingRegionType,
    confidence: float,
    evidence_refs: tuple[str, ...],
) -> DrawingPagePlan:
    """Resolve a coarse type or semantic-role uncertainty from local evidence."""

    if (
        region_type is DrawingRegionType.UNKNOWN
        or not 0 <= confidence <= 1
        or not evidence_refs
    ):
        return plan
    matched_regions = tuple(
        region
        for region in plan.regions
        if (
            region.region_type is DrawingRegionType.UNKNOWN
            or region.semantic_role is DrawingLayoutSemanticRole.UNKNOWN
            or region.region_type is not region_type
        )
        and region.normalized_bbox == source_region
    )
    matched_crops = tuple(
        crop
        for crop in plan.crops
        if crop.normalized_bbox == source_region
    )
    if not matched_regions or not matched_crops:
        return plan
    layout_unassigned_count = sum(
        region.semantic_role is DrawingLayoutSemanticRole.UNKNOWN
        and region.region_type is DrawingRegionType.UNKNOWN
        for region in matched_regions
    )
    pending_count = sum(
        region.region_type is DrawingRegionType.UNKNOWN
        and region.semantic_role is not DrawingLayoutSemanticRole.DOCUMENT_CONTROL
        for region in matched_regions
    )
    return replace(
        plan,
        regions=tuple(
            replace(
                region,
                region_type=region_type,
                confidence=min(region.confidence, confidence),
                label=f"{region_type.value} (local reread)",
                semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                initial_region_type=(
                    region.region_type
                    if region.region_type is not region_type
                    else None
                ),
                initial_semantic_role=(
                    region.semantic_role
                    if region.semantic_role
                    is not DrawingLayoutSemanticRole.MANUFACTURING
                    else None
                ),
                classification_source=(
                    DrawingRegionClassificationSource.LOCAL_REREAD
                ),
                classification_evidence_refs=evidence_refs,
            )
            if region in matched_regions
            else region
            for region in plan.regions
        ),
        crops=tuple(
            replace(crop, purpose=region_type)
            if crop in matched_crops
            else crop
            for crop in plan.crops
        ),
        issue_codes=tuple(
            dict.fromkeys(
                (*plan.issue_codes, "drawing_region_reclassified_from_evidence")
            )
        ),
        layout_unassigned_region_count=max(
            0,
            plan.layout_unassigned_region_count - layout_unassigned_count,
        ),
        layout_pending_region_count=max(
            0,
            plan.layout_pending_region_count - pending_count,
        ),
    )


def finalize_layout_statistics(
    plan: DrawingPagePlan,
    page: RenderedDrawingPage,
) -> DrawingPagePlan:
    """Refresh metrics from the complete M1 map after all regions are appended."""

    if plan.layout_status is DrawingCropProcessingStatus.PLANNED:
        return plan
    pending_count, document_control_count = drawing_layout_region_counts(
        plan.regions
    )
    return replace(
        plan,
        layout_final_coverage_ratio=round(
            _ink_coverage_ratio(
                page,
                tuple(region.normalized_bbox for region in plan.regions),
            ),
            4,
        ),
        layout_final_coverage_verified=True,
        layout_pending_region_count=pending_count,
        layout_document_control_region_count=document_control_count,
    )


def evaluate_layout_acceptance(
    plan: DrawingPagePlan,
    page: RenderedDrawingPage,
) -> DrawingPagePlan:
    """Freeze or refresh the M1 map verdict before omission regions are appended."""

    plan = finalize_layout_statistics(plan, page)
    role_conflict_count = _layout_semantic_role_conflict_count(plan)
    eligible_region_count = sum(
        region.semantic_role is not DrawingLayoutSemanticRole.DOCUMENT_CONTROL
        for region in plan.regions
    )
    duplicate_read_task_count = _duplicate_physical_read_count(plan.crops)
    reasons: list[str] = []
    layout_processed = _layout_is_processed(plan)
    acceptance_coverage = (
        plan.layout_final_coverage_ratio
        if layout_processed
        else plan.layout_coverage_ratio
    )
    if not layout_processed:
        reasons.append("layout_not_processed")
    if acceptance_coverage < _M1_LAYOUT_ACCEPTANCE_COVERAGE:
        reasons.append("layout_coverage_below_90_percent")
    if plan.layout_pending_region_count:
        reasons.append("layout_pending_regions")
    if role_conflict_count:
        reasons.append("layout_semantic_role_conflicts")
    if duplicate_read_task_count:
        reasons.append("layout_duplicate_read_tasks")
    if (
        not layout_processed
        or acceptance_coverage < _M1_LAYOUT_HARD_FAILURE_COVERAGE
    ):
        status = DrawingLayoutAcceptanceStatus.FAILED
    elif reasons:
        status = DrawingLayoutAcceptanceStatus.NEEDS_REVIEW
    else:
        status = DrawingLayoutAcceptanceStatus.PASSED
    evaluation = DrawingLayoutEvaluation(
        status=status,
        reason_codes=tuple(reasons),
        fingerprint=_layout_fingerprint(plan),
        coverage_ratio=acceptance_coverage,
        pending_region_count=plan.layout_pending_region_count,
        semantic_role_conflict_count=role_conflict_count,
        read_task_count=len(plan.crops),
        suppressed_duplicate_count=max(
            0,
            eligible_region_count - len(plan.crops),
        ),
    )
    return replace(
        plan,
        layout_evaluation=evaluation,
        issue_codes=tuple(
            dict.fromkeys(
                (
                    *(
                        code
                        for code in plan.issue_codes
                        if not code.startswith("drawing_m1_layout_")
                    ),
                    f"drawing_m1_layout_{status.value}",
                )
            )
        ),
    )


def defer_m2_for_failed_layout(plan: DrawingPagePlan) -> DrawingPagePlan:
    if plan.layout_evaluation.status is not DrawingLayoutAcceptanceStatus.FAILED:
        return plan
    return replace(
        plan,
        crops=tuple(
            replace(
                crop,
                processing_status=DrawingCropProcessingStatus.DEFERRED,
                failure_code="drawing_m2_blocked_by_m1_gate",
            )
            if crop.processing_status is DrawingCropProcessingStatus.PLANNED
            else crop
            for crop in plan.crops
        ),
        omission_audit_status=DrawingCropProcessingStatus.DEFERRED,
        issue_codes=tuple(
            dict.fromkeys(
                (
                    *plan.issue_codes,
                    "drawing_m2_blocked_by_m1_gate",
                )
            )
        ),
    )


def _layout_fingerprint(plan: DrawingPagePlan) -> str:
    def quantized_bbox(bbox: NormalizedBbox) -> tuple[float, ...]:
        return tuple(round(value / 0.02) * 0.02 for value in bbox)

    payload = {
        "regions": sorted(
            (
                region.region_type.value,
                region.semantic_role.value,
                quantized_bbox(region.normalized_bbox),
            )
            for region in plan.regions
        ),
        "reads": sorted(
            (
                crop.purpose.value,
                quantized_bbox(crop.normalized_bbox),
            )
            for crop in plan.crops
        ),
    }
    return sha256(
        json.dumps(
            payload,
            ensure_ascii=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


def apply_dynamic_layout(
    plan: DrawingPagePlan,
    page: RenderedDrawingPage,
    proposals: tuple[DrawingLayoutRegion, ...],
    *,
    attempt_count: int,
    repair_attempt_count: int = 0,
) -> DrawingPagePlan:
    """Replace generic priors with one validated, inspectable whole-page map."""

    accepted = _accepted_layout_regions(proposals)
    if not accepted:
        return mark_layout_fallback(
            plan,
            attempt_count=attempt_count,
            failure_code="drawing_layout_empty",
        )
    validation_coverage = _ink_coverage_ratio(
        page,
        tuple(item.normalized_bbox for item in accepted),
    )
    if validation_coverage < 0.35:
        return mark_layout_fallback(
            plan,
            attempt_count=attempt_count,
            failure_code="drawing_layout_coverage_insufficient",
        )

    regions = [
        DrawingRegion(
            id=_region_id(page, item.region_type, item.normalized_bbox),
            attachment_id=page.attachment_id,
            page=page.page,
            region_type=item.region_type,
            normalized_bbox=_expanded_bbox(item.normalized_bbox),
            confidence=item.confidence,
            label=item.label,
            source=DrawingLayoutSource.VISION,
            semantic_role=item.semantic_role,
            detail_scan_required=item.detail_scan_required,
        )
        for item in accepted
    ]
    scout_bboxes = tuple(region.normalized_bbox for region in regions)
    scout_coverage = _ink_coverage_ratio(page, scout_bboxes)
    unassigned_bboxes = _uncovered_ink_regions(
        page,
        scout_bboxes,
    )
    for index, bbox in enumerate(unassigned_bboxes, start=1):
        expanded = _expanded_bbox(bbox)
        regions.append(
            DrawingRegion(
                id=_region_id(page, DrawingRegionType.UNKNOWN, expanded),
                attachment_id=page.attachment_id,
                page=page.page,
                region_type=DrawingRegionType.UNKNOWN,
                normalized_bbox=expanded,
                confidence=0.45,
                label=f"粗扫未覆盖区域 {index}",
                source=DrawingLayoutSource.VISION,
                semantic_role=DrawingLayoutSemanticRole.UNKNOWN,
                detail_scan_required=True,
            )
        )
    ordered = tuple(
        sorted(
            regions,
            key=lambda item: (
                item.normalized_bbox[1],
                item.normalized_bbox[0],
                item.region_type.value,
            ),
        )
    )
    crop_regions = tuple(
        (
            replace(item, region_type=DrawingRegionType.UNKNOWN)
            if item.semantic_role is DrawingLayoutSemanticRole.UNKNOWN
            else item
        )
        for item in ordered
        if item.semantic_role is not DrawingLayoutSemanticRole.DOCUMENT_CONTROL
        and item.detail_scan_required
    )
    issue_codes = tuple(
        dict.fromkeys(
            (
                *plan.issue_codes,
                "drawing_layout_dynamic",
                *(
                    ("drawing_layout_unassigned_regions",)
                    if unassigned_bboxes
                    else ()
                ),
            )
        )
    )
    pending_count, document_control_count = drawing_layout_region_counts(
        ordered
    )
    return replace(
        plan,
        regions=ordered,
        crops=_crops(page, crop_regions),
        issue_codes=issue_codes,
        layout_source=DrawingLayoutSource.VISION,
        layout_status=DrawingCropProcessingStatus.PROCESSED,
        layout_attempt_count=attempt_count,
        layout_repair_attempt_count=repair_attempt_count,
        layout_coverage_ratio=round(scout_coverage, 4),
        layout_final_coverage_ratio=round(scout_coverage, 4),
        layout_final_coverage_verified=False,
        layout_unassigned_region_count=len(unassigned_bboxes),
        layout_pending_region_count=pending_count,
        layout_document_control_region_count=document_control_count,
        layout_failure_code=None,
    )


def mark_layout_fallback(
    plan: DrawingPagePlan,
    *,
    attempt_count: int,
    failure_code: str,
) -> DrawingPagePlan:
    return replace(
        plan,
        issue_codes=tuple(
            dict.fromkeys((*plan.issue_codes, "drawing_layout_fallback"))
        ),
        layout_source=DrawingLayoutSource.DETERMINISTIC_FALLBACK,
        layout_status=DrawingCropProcessingStatus.FAILED,
        layout_attempt_count=attempt_count,
        layout_repair_attempt_count=0,
        layout_coverage_ratio=0,
        layout_final_coverage_ratio=0,
        layout_final_coverage_verified=False,
        layout_unassigned_region_count=0,
        layout_pending_region_count=0,
        layout_document_control_region_count=0,
        layout_failure_code=failure_code,
    )


def mark_layout_unreadable(plan: DrawingPagePlan) -> DrawingPagePlan:
    return replace(
        plan,
        layout_source=DrawingLayoutSource.DETERMINISTIC_FALLBACK,
        layout_status=DrawingCropProcessingStatus.UNREADABLE,
        layout_attempt_count=0,
        layout_repair_attempt_count=0,
        layout_coverage_ratio=0,
        layout_final_coverage_ratio=0,
        layout_final_coverage_verified=False,
        layout_unassigned_region_count=0,
        layout_pending_region_count=0,
        layout_document_control_region_count=0,
        layout_failure_code=None,
    )


def _accepted_layout_regions(
    proposals: tuple[DrawingLayoutRegion, ...],
) -> tuple[DrawingLayoutRegion, ...]:
    accepted: list[DrawingLayoutRegion] = []
    for proposal in sorted(
        proposals,
        key=lambda item: item.confidence,
        reverse=True,
    ):
        normalized_role = _normalized_layout_semantic_role(proposal)
        proposal = replace(
            proposal,
            semantic_role=normalized_role,
            detail_scan_required=(
                proposal.detail_scan_required
                or (
                    proposal.semantic_role
                    is DrawingLayoutSemanticRole.DOCUMENT_CONTROL
                    and normalized_role
                    is not DrawingLayoutSemanticRole.DOCUMENT_CONTROL
                )
            ),
        )
        if proposal.confidence < 0.35:
            continue
        if any(
            proposal.region_type is prior.region_type
            and _bbox_overlap_ratio(
                proposal.normalized_bbox,
                prior.normalized_bbox,
            )
            >= 0.85
            for prior in accepted
        ):
            continue
        accepted.append(proposal)
    return tuple(accepted[:16])


def layout_repair_reason_codes(
    plan: DrawingPagePlan,
) -> tuple[str, ...]:
    reasons: list[str] = []
    if not _layout_is_processed(plan):
        reasons.append("layout_initial_map_invalid")
        return tuple(reasons)
    if plan.layout_coverage_ratio < _M1_LAYOUT_HARD_FAILURE_COVERAGE:
        reasons.append("layout_scout_coverage_critically_low")
    return tuple(reasons)


def prefer_repaired_layout(
    initial: DrawingPagePlan,
    repaired: DrawingPagePlan,
) -> bool:
    if not _layout_is_processed(repaired):
        return False
    return _layout_quality_key(repaired) > _layout_quality_key(initial)


def _layout_quality_key(plan: DrawingPagePlan) -> tuple[int, int, int, float]:
    processed = int(_layout_is_processed(plan))
    return (
        processed,
        -_layout_semantic_role_conflict_count(plan),
        -plan.layout_unassigned_region_count,
        plan.layout_coverage_ratio,
    )


def _layout_is_processed(plan: DrawingPagePlan) -> bool:
    return (
        plan.layout_source is DrawingLayoutSource.VISION
        and plan.layout_status is DrawingCropProcessingStatus.PROCESSED
    )


def _layout_semantic_role_conflict_count(plan: DrawingPagePlan) -> int:
    return sum(
        (
            _looks_like_drawing_identity_label(region.label)
            and _looks_like_document_control_label(region.label)
        )
        or (
            region.region_type is DrawingRegionType.UNKNOWN
            and region.semantic_role is DrawingLayoutSemanticRole.DOCUMENT_CONTROL
            and _looks_like_drawing_identity_label(region.label)
        )
        for region in plan.regions
    )


def _looks_like_drawing_identity_label(label: str) -> bool:
    normalized = label.casefold().replace(".", " ")
    return any(
        token in normalized
        for token in (
            "图号",
            "标题栏",
            "零件名称",
            "材料",
            "重量",
            "版本",
            "drawing no",
            "drawing number",
            "dwg no",
            "part name",
            "material",
            "weight",
            "revision",
        )
    )


def _looks_like_document_control_label(label: str) -> bool:
    normalized = label.casefold().replace(".", " ")
    return any(
        token in normalized
        for token in (
            "审批",
            "批准",
            "发布",
            "发放",
            "受控文件",
            "保密",
            "水印",
            "签字",
            "会签",
            "approval",
            "approved",
            "release stamp",
            "release status",
            "release workflow",
            "document release",
            "production released",
            "drawing released",
            "confidential",
            "watermark",
            "controlled document",
            "document status",
            "control status",
            "revision table",
            "revision workflow",
            "change history",
            "signature",
        )
    )


def _normalized_layout_semantic_role(
    proposal: DrawingLayoutRegion,
) -> DrawingLayoutSemanticRole:
    has_identity = _looks_like_drawing_identity_label(proposal.label)
    has_document_control = _looks_like_document_control_label(proposal.label)
    if has_identity and has_document_control:
        # Keep the mixed block readable while forcing the one allowed split repair.
        return DrawingLayoutSemanticRole.UNKNOWN
    if has_document_control:
        return DrawingLayoutSemanticRole.DOCUMENT_CONTROL
    if (
        proposal.region_type is not DrawingRegionType.UNKNOWN
        or has_identity
    ):
        return DrawingLayoutSemanticRole.MANUFACTURING
    return proposal.semantic_role


def _ink_coverage_ratio(
    page: RenderedDrawingPage,
    bboxes: tuple[NormalizedBbox, ...],
) -> float:
    try:
        with Image.open(BytesIO(page.png_bytes)) as source:
            grayscale = source.convert("L")
            grayscale.thumbnail((360, 360))
            pixels = grayscale.tobytes()
            ink = 0
            covered = 0
            for y in range(grayscale.height):
                normalized_y = (y + 0.5) / grayscale.height
                for x in range(grayscale.width):
                    if pixels[y * grayscale.width + x] >= 210:
                        continue
                    normalized_x = (x + 0.5) / grayscale.width
                    if _is_outer_page_margin(normalized_x, normalized_y):
                        continue
                    ink += 1
                    if any(
                        left <= normalized_x <= left + width
                        and top <= normalized_y <= top + height
                        for left, top, width, height in bboxes
                    ):
                        covered += 1
    except (OSError, UnidentifiedImageError):
        return 0
    return covered / ink if ink else 0


def _uncovered_ink_regions(
    page: RenderedDrawingPage,
    bboxes: tuple[NormalizedBbox, ...],
) -> tuple[NormalizedBbox, ...]:
    columns = 24
    rows = 16
    try:
        with Image.open(BytesIO(page.png_bytes)) as source:
            grayscale = source.convert("L")
            grayscale.thumbnail((480, 320))
            pixels = grayscale.tobytes()
            cell_counts = [[0 for _ in range(columns)] for _ in range(rows)]
            for y in range(grayscale.height):
                normalized_y = (y + 0.5) / grayscale.height
                row = min(rows - 1, int(normalized_y * rows))
                for x in range(grayscale.width):
                    if pixels[y * grayscale.width + x] >= 210:
                        continue
                    normalized_x = (x + 0.5) / grayscale.width
                    if _is_outer_page_margin(normalized_x, normalized_y):
                        continue
                    if any(
                        left <= normalized_x <= left + width
                        and top <= normalized_y <= top + height
                        for left, top, width, height in bboxes
                    ):
                        continue
                    column = min(columns - 1, int(normalized_x * columns))
                    cell_counts[row][column] += 1
    except (OSError, UnidentifiedImageError):
        return ()

    minimum_cell_ink = max(
        3,
        round(grayscale.width * grayscale.height / columns / rows * 0.015),
    )
    occupied = {
        (row, column)
        for row in range(rows)
        for column in range(columns)
        if cell_counts[row][column] >= minimum_cell_ink
    }
    groups: list[tuple[int, tuple[tuple[int, int], ...]]] = []
    while occupied:
        start = occupied.pop()
        pending = deque((start,))
        group = [start]
        while pending:
            row, column = pending.popleft()
            for next_row, next_column in (
                (row - 1, column),
                (row + 1, column),
                (row, column - 1),
                (row, column + 1),
            ):
                neighbor = (next_row, next_column)
                if neighbor in occupied:
                    occupied.remove(neighbor)
                    pending.append(neighbor)
                    group.append(neighbor)
        ink_count = sum(cell_counts[row][column] for row, column in group)
        groups.append((ink_count, tuple(group)))

    regions: list[NormalizedBbox] = []
    for _, cells in sorted(groups, reverse=True)[:4]:
        group_rows = tuple(item[0] for item in cells)
        group_columns = tuple(item[1] for item in cells)
        row_span = max(group_rows) - min(group_rows) + 1
        column_span = max(group_columns) - min(group_columns) + 1
        touches_page_edges = sum(
            (
                min(group_rows) == 0,
                max(group_rows) == rows - 1,
                min(group_columns) == 0,
                max(group_columns) == columns - 1,
            )
        )
        cell_density = len(cells) / (row_span * column_span)
        if touches_page_edges >= 3 and cell_density <= 0.35:
            # A thin perimeter spanning nearly the full raster is normally the
            # sheet frame, not manufacturing content that needs another crop.
            continue
        left = min(group_columns) / columns
        top = min(group_rows) / rows
        right = (max(group_columns) + 1) / columns
        bottom = (max(group_rows) + 1) / rows
        regions.append((left, top, right - left, bottom - top))
    return tuple(regions)


def _is_outer_page_margin(normalized_x: float, normalized_y: float) -> bool:
    margin = 0.018
    return (
        normalized_x < margin
        or normalized_x > 1 - margin
        or normalized_y < margin
        or normalized_y > 1 - margin
    )


def _bbox_overlap_ratio(
    left: NormalizedBbox,
    right: NormalizedBbox,
) -> float:
    left_x, left_y, left_width, left_height = left
    right_x, right_y, right_width, right_height = right
    overlap_width = max(
        0.0,
        min(left_x + left_width, right_x + right_width) - max(left_x, right_x),
    )
    overlap_height = max(
        0.0,
        min(left_y + left_height, right_y + right_height) - max(left_y, right_y),
    )
    intersection = overlap_width * overlap_height
    return intersection / max(
        min(left_width * left_height, right_width * right_height),
        1e-12,
    )


def _page_quality(page: RenderedDrawingPage) -> DrawingPageQuality:
    reasons: list[str] = []
    try:
        with Image.open(BytesIO(page.png_bytes)) as source:
            grayscale = source.convert("L")
            contrast = min(1.0, ImageStat.Stat(grayscale).stddev[0] / 64)
            edges = grayscale.filter(ImageFilter.FIND_EDGES)
            histogram = edges.histogram()
            total = max(1, sum(histogram))
            edge_pixels = sum(histogram[24:])
            edge_density = min(1.0, edge_pixels / total * 5)
            reasons.extend(_visual_defect_codes(grayscale))
    except (OSError, UnidentifiedImageError):
        return DrawingPageQuality(
            width=page.width,
            height=page.height,
            contrast=0,
            edge_density=0,
            score=0,
            status=DrawingPageQualityStatus.UNREADABLE,
            reason_codes=("invalid_image",),
        )

    resolution_score = min(1.0, min(page.width / 1200, page.height / 800))
    if contrast < 0.08:
        reasons.append("low_contrast")
    if edge_density < 0.03:
        reasons.append("low_edge_density")
    if resolution_score < 0.65:
        reasons.append("low_resolution")
        if edge_density > 0.05:
            reasons.append("small_text_unreadable")
    score = round(
        min(1.0, resolution_score * 0.35 + contrast * 0.35 + edge_density * 0.30),
        4,
    )
    if (
        {"low_contrast", "low_edge_density"}.issubset(reasons)
        or "possible_clipped_content" in reasons
        or "severe_page_skew" in reasons
    ):
        status = DrawingPageQualityStatus.UNREADABLE
    elif score >= 0.55 and not {"low_contrast", "low_edge_density"} & set(reasons):
        status = DrawingPageQualityStatus.READABLE
    elif score >= 0.2:
        status = DrawingPageQualityStatus.DEGRADED
    else:
        status = DrawingPageQualityStatus.UNREADABLE
    return DrawingPageQuality(
        width=page.width,
        height=page.height,
        contrast=round(contrast, 4),
        edge_density=round(edge_density, 4),
        score=score,
        status=status,
        reason_codes=tuple(reasons),
    )


def _visual_defect_codes(grayscale: Image.Image) -> tuple[str, ...]:
    sample = grayscale.copy()
    sample.thumbnail((360, 360))
    ink = sample.point(lambda value: 255 if value < 210 else 0)
    bbox = ink.getbbox()
    if bbox is None:
        return ()
    reasons: list[str] = []
    ink_pixels = _nonzero_pixels(ink)
    border_width = max(1, min(sample.width, sample.height) // 200)
    border_pixels = (
        _nonzero_pixels(ink.crop((0, 0, sample.width, border_width)))
        + _nonzero_pixels(
            ink.crop(
                (
                    0,
                    sample.height - border_width,
                    sample.width,
                    sample.height,
                )
            )
        )
        + _nonzero_pixels(ink.crop((0, 0, border_width, sample.height)))
        + _nonzero_pixels(
            ink.crop(
                (
                    sample.width - border_width,
                    0,
                    sample.width,
                    sample.height,
                )
            )
        )
    )
    if ink_pixels >= 100 and border_pixels / ink_pixels >= 0.02:
        reasons.append("possible_clipped_content")
    if ink_pixels >= 300 and _estimated_skew_degrees(sample) >= 3.5:
        reasons.append("severe_page_skew")
    return tuple(reasons)


def _nonzero_pixels(image: Image.Image) -> int:
    return sum(1 for value in image.tobytes() if value)


def _estimated_skew_degrees(grayscale: Image.Image) -> float:
    base = _projection_alignment_score(grayscale)
    best_score = base
    best_angle = 0.0
    for angle in (-6.0, -4.0, -2.0, 2.0, 4.0, 6.0):
        rotated = grayscale.rotate(
            angle,
            resample=Image.Resampling.BILINEAR,
            expand=False,
            fillcolor=255,
        )
        score = _projection_alignment_score(rotated)
        if score > best_score:
            best_score = score
            best_angle = angle
    if base <= 0 or best_score < base * 1.12:
        return 0.0
    return abs(best_angle)


def _projection_alignment_score(grayscale: Image.Image) -> float:
    ink = grayscale.point(lambda value: 1 if value < 210 else 0)
    pixels = list(ink.tobytes())
    rows = [
        sum(pixels[row * ink.width : (row + 1) * ink.width])
        for row in range(ink.height)
    ]
    columns = [0] * ink.width
    for index, value in enumerate(pixels):
        columns[index % ink.width] += value
    return float(sum(value * value for value in (*rows, *columns)))


def _generic_layout(
    page: RenderedDrawingPage,
) -> tuple[tuple[DrawingRegionType, NormalizedBbox, float, str], ...]:
    """Propose broad regions without pretending their exact borders are known.

    These are generic mechanical-drawing priors.  Provider-supplied region hints
    refine the assignment later; they never turn a broad proposal into a fact.
    """

    landscape = page.width >= page.height
    if landscape:
        return (
            (
                DrawingRegionType.DRAWING_VIEW,
                (0.02, 0.02, 0.96, 0.72),
                0.62,
                "主要视图候选区",
            ),
            (
                DrawingRegionType.DIMENSION_CLUSTER,
                (0.04, 0.04, 0.90, 0.64),
                0.55,
                "尺寸密集候选区",
            ),
            (
                DrawingRegionType.TECHNICAL_REQUIREMENTS,
                (0.02, 0.68, 0.62, 0.30),
                0.58,
                "技术要求候选区",
            ),
            (
                DrawingRegionType.TITLE_BLOCK,
                (0.64, 0.70, 0.34, 0.28),
                0.72,
                "标题栏候选区",
            ),
            (
                DrawingRegionType.TITLE_BLOCK,
                (0.82, 0.02, 0.16, 0.18),
                0.54,
                "右上角图号与文档信息候选区",
            ),
            (
                DrawingRegionType.GENERAL_TOLERANCE,
                (0.02, 0.02, 0.30, 0.24),
                0.45,
                "通用公差候选区",
            ),
        )
    return (
        (
            DrawingRegionType.DRAWING_VIEW,
            (0.02, 0.02, 0.96, 0.74),
            0.58,
            "主要视图候选区",
        ),
        (
            DrawingRegionType.DIMENSION_CLUSTER,
            (0.04, 0.04, 0.90, 0.66),
            0.52,
            "尺寸密集候选区",
        ),
        (
            DrawingRegionType.TECHNICAL_REQUIREMENTS,
            (0.02, 0.72, 0.56, 0.26),
            0.52,
            "技术要求候选区",
        ),
        (
            DrawingRegionType.TITLE_BLOCK,
            (0.58, 0.72, 0.40, 0.26),
            0.64,
            "标题栏候选区",
        ),
        (
            DrawingRegionType.TITLE_BLOCK,
            (0.62, 0.02, 0.36, 0.18),
            0.50,
            "右上角图号与文档信息候选区",
        ),
        (
            DrawingRegionType.GENERAL_TOLERANCE,
            (0.02, 0.02, 0.34, 0.22),
            0.42,
            "通用公差候选区",
        ),
    )


def _localized_layout(
    page: RenderedDrawingPage,
) -> tuple[tuple[DrawingRegionType, NormalizedBbox, float, str], ...]:
    """Tighten conservative semantic priors around ink actually present."""

    priors = _generic_layout(page)
    try:
        with Image.open(BytesIO(page.png_bytes)) as source:
            grayscale = source.convert("L")
            localized: list[
                tuple[DrawingRegionType, NormalizedBbox, float, str]
            ] = []
            for region_type, prior, confidence, label in priors:
                detected = _ink_bbox(grayscale, prior)
                localized.append(
                    (
                        region_type,
                        detected or prior,
                        min(0.92, confidence + 0.12) if detected else confidence,
                        (
                            f"{label.removesuffix('候选区')}检测区"
                            if detected
                            else label
                        ),
                    )
                )
            return tuple(localized)
    except (OSError, UnidentifiedImageError):
        return priors


def _ink_bbox(
    grayscale: Image.Image,
    prior: NormalizedBbox,
) -> NormalizedBbox | None:
    x, y, width, height = prior
    left = int(x * grayscale.width)
    top = int(y * grayscale.height)
    right = max(left + 1, int((x + width) * grayscale.width))
    bottom = max(top + 1, int((y + height) * grayscale.height))
    crop = grayscale.crop((left, top, right, bottom))
    ink = crop.point(lambda value: 255 if value < 225 else 0)
    local = ink.getbbox()
    if local is None:
        return None
    local_left, local_top, local_right, local_bottom = local
    if (local_right - local_left) * (local_bottom - local_top) < 16:
        return None
    margin_x = max(4, int(crop.width * 0.01))
    margin_y = max(4, int(crop.height * 0.01))
    detected_left = max(left, left + local_left - margin_x)
    detected_top = max(top, top + local_top - margin_y)
    detected_right = min(right, left + local_right + margin_x)
    detected_bottom = min(bottom, top + local_bottom + margin_y)
    return (
        detected_left / grayscale.width,
        detected_top / grayscale.height,
        (detected_right - detected_left) / grayscale.width,
        (detected_bottom - detected_top) / grayscale.height,
    )


def _region_id(
    page: RenderedDrawingPage,
    region_type: DrawingRegionType,
    bbox: NormalizedBbox,
) -> str:
    raw = (
        f"{page.attachment_id}|{page.page}|{region_type.value}|"
        + ",".join(f"{item:.4f}" for item in bbox)
    )
    return f"region-{sha256(raw.encode()).hexdigest()[:16]}"


def _crops(
    page: RenderedDrawingPage | DrawingPagePlan,
    regions: tuple[DrawingRegion, ...],
) -> tuple[DrawingCropPlan, ...]:
    return tuple(
        DrawingCropPlan(
            id=_crop_id(page, region, source_region_ids),
            attachment_id=page.attachment_id,
            page=page.page,
            region_id=region.id,
            normalized_bbox=region.normalized_bbox,
            purpose=region.region_type,
            minimum_scale=(
                2.0
                if region.region_type
                in {
                    DrawingRegionType.DIMENSION_CLUSTER,
                    DrawingRegionType.TITLE_BLOCK,
                    DrawingRegionType.TECHNICAL_REQUIREMENTS,
                    DrawingRegionType.GENERAL_TOLERANCE,
                }
                else 1.0
            ),
            source_region_ids=source_region_ids,
        )
        for region, source_region_ids in _deduplicated_extraction_regions(regions)
    )


def _deduplicated_extraction_regions(
    regions: tuple[DrawingRegion, ...],
) -> tuple[tuple[DrawingRegion, tuple[str, ...]], ...]:
    """Read one physical region once even when the layout gives it two types."""

    selected: list[tuple[DrawingRegion, tuple[str, ...]]] = []
    for region in regions:
        matched_index = next(
            (
                index
                for index, (prior, _) in enumerate(selected)
                if region.source is DrawingLayoutSource.VISION
                and prior.source is DrawingLayoutSource.VISION
                and _same_physical_region(
                    prior.normalized_bbox,
                    region.normalized_bbox,
                )
            ),
            None,
        )
        if matched_index is None:
            selected.append((region, (region.id,)))
            continue
        prior, source_region_ids = selected[matched_index]
        selected[matched_index] = (
            _merged_extraction_region(prior, region),
            tuple(sorted({*source_region_ids, region.id})),
        )
    return tuple(selected)


def _merged_extraction_region(
    left: DrawingRegion,
    right: DrawingRegion,
) -> DrawingRegion:
    preferred = max((left, right), key=lambda item: item.confidence)
    region_types = {left.region_type, right.region_type}
    if region_types <= {
        DrawingRegionType.DRAWING_VIEW,
        DrawingRegionType.DIMENSION_CLUSTER,
    }:
        purpose = DrawingRegionType.DRAWING_VIEW
    elif len(region_types) == 1:
        purpose = preferred.region_type
    else:
        # Mixed semantic scopes use the evidence-bounded all-fields policy.
        purpose = DrawingRegionType.UNKNOWN
    return replace(
        preferred,
        region_type=purpose,
        normalized_bbox=_bbox_union(
            left.normalized_bbox,
            right.normalized_bbox,
        ),
        label=(
            preferred.label
            if len(region_types) == 1
            else "overlapping mixed extraction region"
        ),
        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
        detail_scan_required=(
            left.detail_scan_required or right.detail_scan_required
        ),
    )


def _duplicate_physical_read_count(
    crops: tuple[DrawingCropPlan, ...],
) -> int:
    selected: list[NormalizedBbox] = []
    duplicate_count = 0
    for crop in crops:
        if any(
            _same_physical_region(prior, crop.normalized_bbox)
            for prior in selected
        ):
            duplicate_count += 1
        else:
            selected.append(crop.normalized_bbox)
    return duplicate_count


def _same_physical_region(
    left: NormalizedBbox,
    right: NormalizedBbox,
) -> bool:
    return (
        _bbox_area_similarity(left, right) >= 0.75
        and _bbox_overlap_ratio(left, right) >= 0.85
    )


def _bbox_area_similarity(left: NormalizedBbox, right: NormalizedBbox) -> float:
    left_area = left[2] * left[3]
    right_area = right[2] * right[3]
    return min(left_area, right_area) / max(left_area, right_area, 1e-12)


def _bbox_union(left: NormalizedBbox, right: NormalizedBbox) -> NormalizedBbox:
    left_x, left_y, left_width, left_height = left
    right_x, right_y, right_width, right_height = right
    x = min(left_x, right_x)
    y = min(left_y, right_y)
    right_edge = max(left_x + left_width, right_x + right_width)
    bottom_edge = max(left_y + left_height, right_y + right_height)
    return (
        round(x, 4),
        round(y, 4),
        round(right_edge - x, 4),
        round(bottom_edge - y, 4),
    )


def _crop_id(
    page: RenderedDrawingPage | DrawingPagePlan,
    region: DrawingRegion,
    source_region_ids: tuple[str, ...],
) -> str:
    source_key = (
        region.id
        if len(source_region_ids) == 1
        else "+".join(sorted(source_region_ids))
    )
    raw = f"{page.attachment_id}|{page.page}|{source_key}|crop"
    return f"crop-{sha256(raw.encode()).hexdigest()[:16]}"


def _hint_region_id(
    plan: DrawingPagePlan,
    hint: DrawingExtractionHint,
) -> str:
    raw = (
        f"{plan.attachment_id}|{plan.page}|{hint.region_type}|"
        + ",".join(f"{item:.4f}" for item in hint.normalized_bbox)
    )
    return f"region-{sha256(raw.encode()).hexdigest()[:16]}"


def _expanded_bbox(value: NormalizedBbox) -> NormalizedBbox:
    x, y, width, height = value
    margin_x = min(0.02, x, 1 - x - width)
    margin_y = min(0.02, y, 1 - y - height)
    return (
        round(x - margin_x, 4),
        round(y - margin_y, 4),
        round(width + margin_x * 2, 4),
        round(height + margin_y * 2, 4),
    )
