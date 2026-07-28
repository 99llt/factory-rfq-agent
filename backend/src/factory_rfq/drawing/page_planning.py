"""Deterministic M2 page-quality checks and conservative layout proposals."""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from typing import TYPE_CHECKING

from PIL import Image, ImageFilter, ImageStat, UnidentifiedImageError

from .ir import (
    DrawingCropPlan,
    DrawingExtractionHint,
    DrawingPagePlan,
    DrawingPageQuality,
    DrawingPageQualityStatus,
    DrawingRegion,
    DrawingRegionType,
    NormalizedBbox,
)

if TYPE_CHECKING:
    from .vision import RenderedDrawingPage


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
            id=_crop_id(page, region),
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
        )
        for region in regions
    )


def _crop_id(
    page: RenderedDrawingPage | DrawingPagePlan,
    region: DrawingRegion,
) -> str:
    raw = f"{page.attachment_id}|{page.page}|{region.id}|crop"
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
