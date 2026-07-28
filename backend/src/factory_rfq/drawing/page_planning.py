"""Deterministic M2 page-quality checks and conservative layout proposals."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from typing import TYPE_CHECKING

from PIL import Image, ImageFilter, ImageStat, UnidentifiedImageError

from .ir import (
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
        for region_type, bbox, confidence, label in _generic_layout(page)
    )
    return DrawingPagePlan(
        attachment_id=page.attachment_id,
        attachment_sha256=page.attachment_sha256,
        page=page.page,
        quality=quality,
        regions=regions,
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
    score = round(
        min(1.0, resolution_score * 0.35 + contrast * 0.35 + edge_density * 0.30),
        4,
    )
    if score >= 0.55 and not {"low_contrast", "low_edge_density"} & set(reasons):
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
