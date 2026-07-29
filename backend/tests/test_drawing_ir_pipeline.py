from __future__ import annotations

import json
import threading
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from unittest.mock import patch

from PIL import Image, ImageDraw

from factory_rfq.drawing.analysis_module import (
    DrawingAnalysisReport,
    DrawingAnalysisTask,
    DrawingAnalysisVersions,
    DrawingAttachmentRole,
    DrawingPackage,
    DrawingPackageAttachment,
    DrawingTaskStatus,
    DrawingTechnicalStatus,
    PackageDrawingFact,
)
from factory_rfq.drawing.feature_graph import build_feature_graph
from factory_rfq.drawing.ir import (
    DrawingBindingStatus,
    DrawingCropProcessingMethod,
    DrawingCropProcessingStatus,
    DrawingFeatureType,
    DrawingIrMode,
    DrawingLayoutRegion,
    DrawingLayoutSemanticRole,
    DrawingLayoutSource,
    DrawingObservationRegionStatus,
    DrawingRegionClassificationSource,
    DrawingRegionType,
    DrawingRelationType,
    DrawingRequirementKind,
    drawing_ir_from_payload,
    drawing_ir_payload,
)
from factory_rfq.drawing.ir_pipeline import DrawingIrPipeline
from factory_rfq.drawing.model import (
    DrawingEvidence,
    DrawingEvidenceKind,
    DrawingFactKind,
)
from factory_rfq.drawing.observations import (
    DrawingObservationExtractor,
    build_drawing_observations,
    project_binding_observations,
)
from factory_rfq.drawing.page_planning import plan_drawing_page
from factory_rfq.drawing.vision import (
    DrawingOmissionRegion,
    DrawingVisionApiProfile,
    DrawingVisionCandidate,
    DrawingVisionCompletion,
    DrawingVisionConfig,
    DrawingVisionExtractionMode,
    DrawingVisionProviderError,
    DrawingVisionProviderHttpError,
    DrawingVisionSemanticRole,
    EvidenceVerifiedDrawingPackageProcessor,
    RenderedDrawingPage,
    _analyze_extraction,
    _analyze_extractions_parallel,
    _completion,
    _completion_on_full_page,
    _request_payload,
)
from factory_rfq.persistence.drawing_repository import _report, _report_payload
from factory_rfq.persistence.models import DrawingAnalysisReportRecord

NOW = datetime(2026, 7, 28, 9, 0, tzinfo=UTC)


def _png(*, blank: bool = False) -> bytes:
    image = Image.new("RGB", (1400, 900), "white")
    if not blank:
        draw = ImageDraw.Draw(image)
        draw.rectangle((80, 80, 1000, 650), outline="black", width=5)
        draw.line((120, 180, 920, 180), fill="black", width=4)
        draw.text((980, 760), "M11x1  HPb59-1", fill="black")
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _png_with_uncovered_block() -> bytes:
    image = Image.new("RGB", (1400, 900), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((80, 80, 1000, 650), outline="black", width=5)
    draw.line((120, 180, 920, 180), fill="black", width=4)
    draw.rectangle((1160, 90, 1320, 190), fill="black")
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _dense_dimension_png() -> bytes:
    image = Image.new("RGB", (3200, 2400), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((140, 120, 3000, 2180), outline="black", width=8)
    for row in range(10):
        y = 260 + row * 170
        draw.line((240, y, 2880, y), fill="black", width=4)
        for column in range(9):
            x = 320 + column * 285
            draw.text((x, y - 42), f"{10 + row}.{column}", fill="black")
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _dense_small_dimension_jpeg() -> bytes:
    image = Image.new("RGB", (3408, 2512), "white")
    draw = ImageDraw.Draw(image)
    left, top, right, bottom = 170, 126, 1124, 830
    draw.rectangle((left, top, right, bottom), outline="black", width=5)
    for row in range(9):
        y = top + 55 + row * 70
        draw.line((left + 30, y, right - 30, y), fill="black", width=3)
        for column in range(8):
            x = left + 45 + column * 108
            draw.text((x, y - 20), f"D{row}{column}", fill="black")
    output = BytesIO()
    image.save(output, format="JPEG", quality=88, dpi=(300, 300))
    return output.getvalue()


def _evidence(
    text: str,
    bbox: tuple[float, float, float, float],
    *,
    page: int = 1,
) -> DrawingEvidence:
    return DrawingEvidence(
        attachment_id="attachment-1",
        attachment_sha256="a" * 64,
        page=page,
        text=text,
        kind=DrawingEvidenceKind.VISION_REGION,
        normalized_bbox=bbox,
    )


def _text_evidence(
    text: str,
    bbox: tuple[float, float, float, float],
    *,
    kind: DrawingEvidenceKind,
    line: int,
) -> DrawingEvidence:
    return DrawingEvidence(
        attachment_id="attachment-1",
        attachment_sha256="a" * 64,
        page=1,
        line=line,
        text=text,
        kind=kind,
        normalized_bbox=bbox,
    )


def _report_with_thread_facts() -> DrawingAnalysisReport:
    return DrawingAnalysisReport(
        report_id="report-1",
        task_id="task-1",
        package_id="package-1",
        package_version=1,
        fingerprint="f" * 64,
        technical_status=DrawingTechnicalStatus.UNCERTAIN,
        facts=(
            PackageDrawingFact(
                kind=DrawingFactKind.MATERIAL,
                value="HPb59-1",
                confidence=0.98,
                technical_status=DrawingTechnicalStatus.VERIFIED,
                evidence=(_evidence("HPb59-1", (0.76, 0.84, 0.1, 0.03)),),
            ),
            PackageDrawingFact(
                kind=DrawingFactKind.THREAD,
                value="M11x1",
                confidence=0.96,
                technical_status=DrawingTechnicalStatus.UNCERTAIN,
                evidence=(_evidence("M11x1", (0.18, 0.32, 0.08, 0.03)),),
                subject_hint="中心内螺纹",
            ),
            PackageDrawingFact(
                kind=DrawingFactKind.THREAD,
                value="M11x1",
                confidence=0.94,
                technical_status=DrawingTechnicalStatus.UNCERTAIN,
                evidence=(_evidence("M11x1", (0.67, 0.33, 0.08, 0.03)),),
                subject_hint="右侧接口螺纹",
            ),
        ),
        issues=(),
        attachments=(),
        versions=DrawingAnalysisVersions(
            analyzer="analyzer-v1",
            model="model-v1",
            prompt="prompt-v1",
            verifier="verifier-v1",
            policy="policy-v1",
        ),
        completed_at=NOW,
    )


class _StaticProcessor:
    def __init__(self, report: DrawingAnalysisReport) -> None:
        self._report = report

    def process(
        self,
        task: DrawingAnalysisTask,
        *,
        report_id: str,
        completed_at: datetime,
        heartbeat: object = None,
    ) -> DrawingAnalysisReport:
        del task, heartbeat
        return replace(self._report, report_id=report_id, completed_at=completed_at)


class _StaticRenderer:
    def __init__(self, page: RenderedDrawingPage) -> None:
        self._page = page

    def render(self, attachment: DrawingPackageAttachment) -> tuple[RenderedDrawingPage, ...]:
        del attachment
        return (self._page,)


class _StaticVision:
    def __init__(self) -> None:
        self.calls = 0

    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        del image
        self.calls += 1
        return DrawingVisionCompletion(
            model_id="vision-v1",
            candidates=(
                DrawingVisionCandidate(
                    kind=DrawingFactKind.THREAD,
                    value="M11x1",
                    visible_text="M11x1",
                    page=1,
                    normalized_bbox=(0.18, 0.32, 0.08, 0.03),
                    confidence=0.96,
                    subject_hint="中心内螺纹",
                    region_type=DrawingRegionType.DIMENSION_CLUSTER,
                    feature_type=DrawingFeatureType.THREAD,
                    feature_label="中心内螺纹",
                    binding_confidence=0.86,
                    binding_basis="leader",
                    binding_evidence_bbox=(0.15, 0.28, 0.18, 0.09),
                    semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                ),
            ),
        )


class _EmptyVision:
    def __init__(self) -> None:
        self.images: list[RenderedDrawingPage] = []

    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


def _valid_m1_layout_completion() -> DrawingVisionCompletion:
    """Return a complete, non-overlapping page map for M2-focused tests."""

    return DrawingVisionCompletion(
        model_id="vision-v1",
        candidates=(),
        layout_regions=(
            DrawingLayoutRegion(
                region_type=DrawingRegionType.GENERAL_TOLERANCE,
                label="general-tolerance",
                normalized_bbox=(0.0, 0.0, 0.25, 0.2),
                confidence=0.96,
                semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
            ),
            DrawingLayoutRegion(
                region_type=DrawingRegionType.TECHNICAL_REQUIREMENTS,
                label="technical-requirements",
                normalized_bbox=(0.0, 0.2, 0.25, 0.55),
                confidence=0.96,
                semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
            ),
            DrawingLayoutRegion(
                region_type=DrawingRegionType.DRAWING_VIEW,
                label="drawing-view",
                normalized_bbox=(0.25, 0.0, 0.4, 0.75),
                confidence=0.96,
                semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
            ),
            DrawingLayoutRegion(
                region_type=DrawingRegionType.DIMENSION_CLUSTER,
                label="dimension-cluster",
                normalized_bbox=(0.65, 0.0, 0.35, 0.75),
                confidence=0.96,
                semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
            ),
            DrawingLayoutRegion(
                region_type=DrawingRegionType.TITLE_BLOCK,
                label="title-block-left",
                normalized_bbox=(0.0, 0.75, 0.55, 0.25),
                confidence=0.96,
                semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
            ),
            DrawingLayoutRegion(
                region_type=DrawingRegionType.TITLE_BLOCK,
                label="title-block-right",
                normalized_bbox=(0.55, 0.75, 0.45, 0.25),
                confidence=0.96,
                semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
            ),
        ),
    )


class _ValidM1EmptyVision(_EmptyVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return _valid_m1_layout_completion()
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _SelectiveM2Vision(_EmptyVision):
    """M1 maps the page; M2 extracts facts from each manufacturing region."""

    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.DRAWING_VIEW,
                        label="主视图",
                        normalized_bbox=(0.02, 0.02, 0.73, 0.74),
                        confidence=0.95,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.TITLE_BLOCK,
                        label="标题栏",
                        normalized_bbox=(0.65, 0.75, 0.35, 0.25),
                        confidence=0.97,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                ),
            )
        if image.planned_region is DrawingRegionType.TITLE_BLOCK:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(
                    DrawingVisionCandidate(
                        kind=DrawingFactKind.DRAWING_NUMBER,
                        value="LJ0124",
                        visible_text="图号 LJ0124",
                        page=1,
                        normalized_bbox=(0.2, 0.2, 0.4, 0.2),
                        confidence=0.97,
                        region_type=DrawingRegionType.TITLE_BLOCK,
                        semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                    ),
                ),
            )
        if image.planned_region is DrawingRegionType.DRAWING_VIEW:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(
                    DrawingVisionCandidate(
                        kind=DrawingFactKind.THREAD,
                        value="M11×1",
                        visible_text="M11×1",
                        page=1,
                        normalized_bbox=(0.38, 0.42, 0.12, 0.05),
                        confidence=0.95,
                        region_type=DrawingRegionType.DRAWING_VIEW,
                        semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                    ),
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _DynamicLayoutVision(_EmptyVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.DRAWING_VIEW,
                        label="主视图",
                        normalized_bbox=(0.03, 0.03, 0.75, 0.72),
                        confidence=0.96,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.TITLE_BLOCK,
                        label="顶部标题栏",
                        normalized_bbox=(0.65, 0.75, 0.33, 0.22),
                        confidence=0.94,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _PartialDynamicLayoutVision(_EmptyVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.DRAWING_VIEW,
                        label="主视图",
                        normalized_bbox=(0.03, 0.03, 0.72, 0.72),
                        confidence=0.96,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _LayoutStatisticsVision(_EmptyVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.DRAWING_VIEW,
                        label="主视图",
                        normalized_bbox=(0.03, 0.03, 0.75, 0.72),
                        confidence=0.96,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.UNKNOWN,
                        label="受控文件标记",
                        normalized_bbox=(0.65, 0.75, 0.33, 0.22),
                        confidence=0.94,
                        semantic_role=DrawingLayoutSemanticRole.DOCUMENT_CONTROL,
                    ),
                ),
            )
        if image.extraction_mode is DrawingVisionExtractionMode.FACT_OMISSION_AUDIT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                omission_regions=(
                    DrawingOmissionRegion(
                        normalized_bbox=(0.82, 0.08, 0.13, 0.16),
                        confidence=0.93,
                        semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                    ),
                ),
            )
        if image.extraction_mode is DrawingVisionExtractionMode.OMISSION_REGION_EXTRACTION:
            raise DrawingVisionProviderError("targeted omission failure")
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _RepairingLayoutVision(_EmptyVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.DRAWING_VIEW,
                        label="主视图",
                        normalized_bbox=(0.03, 0.03, 0.70, 0.72),
                        confidence=0.95,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.UNKNOWN,
                        label="图号标注区",
                        normalized_bbox=(0.65, 0.75, 0.33, 0.22),
                        confidence=0.91,
                        semantic_role=DrawingLayoutSemanticRole.DOCUMENT_CONTROL,
                    ),
                ),
            )
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_REPAIR:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.DRAWING_VIEW,
                        label="主视图",
                        normalized_bbox=(0.03, 0.03, 0.75, 0.72),
                        confidence=0.96,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.DIMENSION_CLUSTER,
                        label="右上尺寸区",
                        normalized_bbox=(0.80, 0.05, 0.17, 0.22),
                        confidence=0.93,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.TITLE_BLOCK,
                        label="标题栏",
                        normalized_bbox=(0.65, 0.75, 0.33, 0.22),
                        confidence=0.95,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _UnknownRegionReclassifiedVision(_EmptyVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.UNKNOWN,
                        label="unclassified visible region",
                        normalized_bbox=(0.02, 0.02, 0.96, 0.96),
                        confidence=0.94,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                ),
            )
        if image.planned_region is DrawingRegionType.UNKNOWN:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(
                    DrawingVisionCandidate(
                        kind=DrawingFactKind.WEIGHT,
                        value="36.429 g",
                        visible_text="Weight 36.429 g",
                        page=1,
                        normalized_bbox=(0.76, 0.82, 0.18, 0.05),
                        confidence=0.96,
                        region_type=DrawingRegionType.TITLE_BLOCK,
                        semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                    ),
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _MixedUnknownRegionVision(_UnknownRegionReclassifiedVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        if image.planned_region is not DrawingRegionType.UNKNOWN:
            return super().analyze(image)
        self.images.append(image)
        return DrawingVisionCompletion(
            model_id="vision-v1",
            candidates=(
                DrawingVisionCandidate(
                    kind=DrawingFactKind.WEIGHT,
                    value="36.429 g",
                    visible_text="Weight 36.429 g",
                    page=1,
                    normalized_bbox=(0.74, 0.82, 0.20, 0.05),
                    confidence=0.96,
                    region_type=DrawingRegionType.TITLE_BLOCK,
                    semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                ),
                DrawingVisionCandidate(
                    kind=DrawingFactKind.SURFACE_TREATMENT,
                    value="hard anodized",
                    visible_text="Hard anodized",
                    page=1,
                    normalized_bbox=(0.10, 0.72, 0.20, 0.05),
                    confidence=0.94,
                    region_type=DrawingRegionType.TECHNICAL_REQUIREMENTS,
                    semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                ),
            ),
        )


class _InvalidUnknownRegionClassificationVision(_UnknownRegionReclassifiedVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        if image.planned_region is not DrawingRegionType.UNKNOWN:
            return super().analyze(image)
        self.images.append(image)
        return DrawingVisionCompletion(
            model_id="vision-v1",
            candidates=(
                DrawingVisionCandidate(
                    kind=DrawingFactKind.WEIGHT,
                    value="36.429 g",
                    visible_text="Weight 36.429 g",
                    page=1,
                    normalized_bbox=(0.74, 0.82, 0.20, 0.05),
                    confidence=0.96,
                    region_type=DrawingRegionType.TECHNICAL_REQUIREMENTS,
                    semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                ),
            ),
        )


class _MissingUnknownRegionClassificationVision(_UnknownRegionReclassifiedVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        if image.planned_region is not DrawingRegionType.UNKNOWN:
            return super().analyze(image)
        self.images.append(image)
        return DrawingVisionCompletion(
            model_id="vision-v1",
            candidates=(
                DrawingVisionCandidate(
                    kind=DrawingFactKind.WEIGHT,
                    value="36.429 g",
                    visible_text="Weight 36.429 g",
                    page=1,
                    normalized_bbox=(0.74, 0.82, 0.20, 0.05),
                    confidence=0.96,
                    semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                ),
            ),
        )


class _WholePageScoutOnlyVision(_EmptyVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if (
            image.source_region is None
            and image.planned_region is None
            and image.extraction_mode
            in {
                DrawingVisionExtractionMode.STANDARD,
                DrawingVisionExtractionMode.QUOTE_SCAN_FALLBACK,
            }
        ):
            values = (
                (DrawingFactKind.DRAWING_NUMBER, "LJ0124", (0.89, 0.08, 0.06, 0.04)),
                (DrawingFactKind.WEIGHT, "6 g", (0.84, 0.78, 0.04, 0.04)),
                (DrawingFactKind.DECLARED_UNIT, "mm", (0.91, 0.80, 0.04, 0.04)),
                (
                    DrawingFactKind.GENERAL_TOLERANCE,
                    "0<a<=6:+/-0.1; 6<a<=30:+/-0.2",
                    (0.16, 0.08, 0.30, 0.06),
                ),
            )
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=tuple(
                    DrawingVisionCandidate(
                        kind=kind,
                        value=value,
                        visible_text=value,
                        page=1,
                        normalized_bbox=bbox,
                        confidence=0.95,
                        semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                    )
                    for kind, value, bbox in values
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _EmptyThenRecoveredTargetVision(_EmptyVision):
    def __init__(self) -> None:
        super().__init__()
        self.target_attempts = 0

    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return _valid_m1_layout_completion()
        if image.extraction_mode is DrawingVisionExtractionMode.FACT_OMISSION_AUDIT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                omission_regions=(
                    DrawingOmissionRegion(
                        normalized_bbox=(0.08, 0.70, 0.18, 0.04),
                        confidence=0.92,
                        semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                    ),
                ),
            )
        if image.extraction_mode is DrawingVisionExtractionMode.OMISSION_REGION_EXTRACTION:
            self.target_attempts += 1
            if self.target_attempts == 1:
                return DrawingVisionCompletion(model_id="vision-v1", candidates=())
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(
                    DrawingVisionCandidate(
                        kind=DrawingFactKind.TECHNICAL_NOTE,
                        value="unspecified chamfer C0.5",
                        visible_text="unspecified chamfer C0.5",
                        page=1,
                        normalized_bbox=(0.1, 0.2, 0.7, 0.5),
                        confidence=0.94,
                        semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                    ),
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _MultipleEmptyThenRecoveredTargetVision(_EmptyVision):
    def __init__(self) -> None:
        super().__init__()
        self.target_attempts: dict[tuple[float, float, float, float], int] = {}

    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return _valid_m1_layout_completion()
        if image.extraction_mode is DrawingVisionExtractionMode.FACT_OMISSION_AUDIT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                omission_regions=tuple(
                    DrawingOmissionRegion(
                        normalized_bbox=bbox,
                        confidence=0.92,
                        semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                    )
                    for bbox in (
                        (0.10, 0.20, 0.08, 0.04),
                        (0.35, 0.25, 0.08, 0.04),
                        (0.60, 0.30, 0.08, 0.04),
                    )
                ),
            )
        if image.extraction_mode is DrawingVisionExtractionMode.OMISSION_REGION_EXTRACTION:
            assert image.source_region is not None
            key = image.source_region
            self.target_attempts[key] = self.target_attempts.get(key, 0) + 1
            if self.target_attempts[key] == 1:
                return DrawingVisionCompletion(model_id="vision-v1", candidates=())
            index = tuple(sorted(self.target_attempts)).index(key) + 1
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(
                    DrawingVisionCandidate(
                        kind=DrawingFactKind.TECHNICAL_NOTE,
                        value=f"recovered omission {index}",
                        visible_text=f"recovered omission {index}",
                        page=1,
                        normalized_bbox=(0.1, 0.2, 0.7, 0.5),
                        confidence=0.94,
                        semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                    ),
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _Lj0124CoverageVision:
    def __init__(self) -> None:
        self.audit_known_facts: tuple[str, ...] = ()

    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        candidates: tuple[DrawingVisionCandidate, ...]
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return _valid_m1_layout_completion()
        if image.planned_region is DrawingRegionType.TITLE_BLOCK:
            candidates = (
                self._candidate(DrawingFactKind.PART_NAME, "内套", 0.95),
                self._candidate(DrawingFactKind.DRAWING_NUMBER, "LJ0124", 0.95),
                self._candidate(DrawingFactKind.MATERIAL, "HPb59-1", 0.95),
                self._candidate(DrawingFactKind.WEIGHT, "6 g", 0.92),
                self._candidate(DrawingFactKind.DECLARED_UNIT, "mm", 0.96),
                self._candidate(DrawingFactKind.REVISION, "0", 0.92),
            )
        elif image.planned_region is DrawingRegionType.DRAWING_VIEW:
            candidates = (
                self._candidate(DrawingFactKind.THREAD, "M11×1", 0.94),
                self._candidate(
                    DrawingFactKind.DIMENSIONAL_TOLERANCE,
                    "Ø7 +0.2/0",
                    0.93,
                ),
                self._candidate(
                    DrawingFactKind.SURFACE_ROUGHNESS,
                    "Ra3.2",
                    0.91,
                ),
            )
        elif image.planned_region is DrawingRegionType.DIMENSION_CLUSTER:
            candidates = (
                self._candidate(
                    DrawingFactKind.DIMENSIONAL_TOLERANCE,
                    "Ø12.7 0/-0.1",
                    0.93,
                ),
                self._candidate(
                    DrawingFactKind.DIMENSIONAL_TOLERANCE,
                    "Ø12.9 0/-0.1",
                    0.93,
                ),
                self._candidate(
                    DrawingFactKind.DIMENSIONAL_TOLERANCE,
                    "10.2±0.1",
                    0.94,
                ),
                self._candidate(
                    DrawingFactKind.DIMENSIONAL_TOLERANCE,
                    "12.2",
                    0.94,
                ),
                self._candidate(
                    DrawingFactKind.DIMENSIONAL_TOLERANCE,
                    "槽宽 2",
                    0.91,
                ),
                self._candidate(
                    DrawingFactKind.SURFACE_ROUGHNESS,
                    "Ra1.6",
                    0.91,
                ),
            )
        elif image.planned_region is DrawingRegionType.TECHNICAL_REQUIREMENTS:
            candidates = (
                self._candidate(
                    DrawingFactKind.SURFACE_TREATMENT,
                    "白镍 3μm≤Ni≤10μm",
                    0.93,
                ),
                self._candidate(DrawingFactKind.TECHNICAL_NOTE, "未注倒角 C0.5", 0.94),
                self._candidate(
                    DrawingFactKind.TECHNICAL_NOTE,
                    "螺纹与 AT13 系列接头配合",
                    0.92,
                ),
                self._candidate(
                    DrawingFactKind.TECHNICAL_NOTE,
                    "其余未标尺寸参考 3D",
                    0.93,
                ),
            )
        elif image.planned_region is DrawingRegionType.GENERAL_TOLERANCE:
            candidates = (
                self._candidate(
                    DrawingFactKind.GENERAL_TOLERANCE,
                    "未注尺寸公差 ±0.1/±0.2/±0.3/±0.5；角度 ±0.5°",
                    0.92,
                ),
            )
        elif image.extraction_mode is DrawingVisionExtractionMode.FACT_OMISSION_AUDIT:
            self.audit_known_facts = image.omission_audit_known_facts
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                omission_regions=(
                    DrawingOmissionRegion(
                        normalized_bbox=(0.72, 0.76, 0.12, 0.06),
                        confidence=0.9,
                        semantic_role=(DrawingVisionSemanticRole.MANUFACTURING_FACT),
                    ),
                ),
            )
        elif image.extraction_mode is DrawingVisionExtractionMode.OMISSION_REGION_EXTRACTION:
            candidates = (
                self._candidate(
                    DrawingFactKind.TECHNICAL_NOTE,
                    "车削表面清洁，无严重磕碰，去毛刺",
                    0.9,
                ),
            )
        else:
            candidates = ()
        return DrawingVisionCompletion(
            model_id="vision-v1",
            candidates=candidates,
        )

    @staticmethod
    def _candidate(
        kind: DrawingFactKind,
        value: str,
        confidence: float,
    ) -> DrawingVisionCandidate:
        return DrawingVisionCandidate(
            kind=kind,
            value=value,
            visible_text=value,
            page=1,
            normalized_bbox=(0.1, 0.1, 0.2, 0.05),
            confidence=confidence,
            semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
        )


class _RetryTechnicalRegionOnceVision(_Lj0124CoverageVision):
    def __init__(self) -> None:
        super().__init__()
        self.region_attempts: dict[DrawingRegionType | None, int] = {}

    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        key = image.planned_region
        self.region_attempts[key] = self.region_attempts.get(key, 0) + 1
        if key is DrawingRegionType.TECHNICAL_REQUIREMENTS and self.region_attempts[key] == 1:
            raise DrawingVisionProviderError("temporary region failure")
        return super().analyze(image)


class _FailTechnicalRegionVision(_Lj0124CoverageVision):
    def __init__(self) -> None:
        super().__init__()
        self.technical_attempts = 0

    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        if image.planned_region is DrawingRegionType.TECHNICAL_REQUIREMENTS:
            self.technical_attempts += 1
            raise DrawingVisionProviderError("persistent region failure")
        return super().analyze(image)


class _DocumentControlNoiseVision(_EmptyVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return _valid_m1_layout_completion()
        if image.planned_region is DrawingRegionType.DRAWING_VIEW:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(
                    DrawingVisionCandidate(
                        kind=DrawingFactKind.UNRESOLVED_ANNOTATION,
                        value="PRODUCTION RELEASED",
                        visible_text="PRODUCTION RELEASED",
                        page=1,
                        normalized_bbox=(0.1, 0.1, 0.2, 0.05),
                        confidence=0.95,
                        semantic_role=DrawingVisionSemanticRole.DOCUMENT_CONTROL,
                    ),
                    DrawingVisionCandidate(
                        kind=DrawingFactKind.TECHNICAL_NOTE,
                        value="unclassified administrative label",
                        visible_text="unclassified administrative label",
                        page=1,
                        normalized_bbox=(0.6, 0.1, 0.2, 0.05),
                        confidence=0.95,
                    ),
                    DrawingVisionCandidate(
                        kind=DrawingFactKind.UNRESOLVED_ANNOTATION,
                        value="plain unclassified stamp",
                        visible_text="plain unclassified stamp",
                        page=1,
                        normalized_bbox=(0.35, 0.1, 0.2, 0.05),
                        confidence=0.95,
                    ),
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _DualLaneDocumentControlVision(_DocumentControlNoiseVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        if (
            image.source_region is None
            and image.planned_region is None
            and image.extraction_mode
            in {
                DrawingVisionExtractionMode.STANDARD,
                DrawingVisionExtractionMode.QUOTE_SCAN_FALLBACK,
            }
        ):
            self.images.append(image)
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(
                    DrawingVisionCandidate(
                        kind=DrawingFactKind.TECHNICAL_NOTE,
                        value="document status marker",
                        visible_text="document status marker",
                        page=1,
                        normalized_bbox=(0.1, 0.1, 0.2, 0.05),
                        confidence=0.95,
                        semantic_role=DrawingVisionSemanticRole.DOCUMENT_CONTROL,
                    ),
                ),
            )
        return super().analyze(image)


class _InvalidAuditCandidateVision(_EmptyVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return _valid_m1_layout_completion()
        if image.extraction_mode is DrawingVisionExtractionMode.FACT_OMISSION_AUDIT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(
                    DrawingVisionCandidate(
                        kind=DrawingFactKind.TECHNICAL_NOTE,
                        value="audit must not create this fact",
                        visible_text="audit must not create this fact",
                        page=1,
                        normalized_bbox=(0.6, 0.6, 0.2, 0.05),
                        confidence=0.95,
                        semantic_role=(DrawingVisionSemanticRole.MANUFACTURING_FACT),
                    ),
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _TargetedOmissionVision(_EmptyVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return _valid_m1_layout_completion()
        if image.extraction_mode is DrawingVisionExtractionMode.FACT_OMISSION_AUDIT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                omission_regions=(
                    DrawingOmissionRegion(
                        normalized_bbox=(0.65, 0.65, 0.12, 0.08),
                        confidence=0.94,
                        semantic_role=(DrawingVisionSemanticRole.MANUFACTURING_FACT),
                    ),
                    DrawingOmissionRegion(
                        normalized_bbox=(0.8, 0.8, 0.1, 0.05),
                        confidence=0.96,
                        semantic_role=DrawingVisionSemanticRole.DOCUMENT_CONTROL,
                    ),
                ),
            )
        if image.extraction_mode is DrawingVisionExtractionMode.OMISSION_REGION_EXTRACTION:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(
                    DrawingVisionCandidate(
                        kind=DrawingFactKind.SURFACE_TREATMENT,
                        value="white nickel 3-10 um",
                        visible_text="white nickel 3-10 um",
                        page=1,
                        normalized_bbox=(0.05, 0.05, 0.9, 0.6),
                        confidence=0.93,
                        region_type=DrawingRegionType.TECHNICAL_REQUIREMENTS,
                        semantic_role=(DrawingVisionSemanticRole.MANUFACTURING_FACT),
                    ),
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _FailTargetedOmissionVision(_TargetedOmissionVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        if image.extraction_mode is DrawingVisionExtractionMode.OMISSION_REGION_EXTRACTION:
            self.images.append(image)
            raise DrawingVisionProviderError("targeted omission failure")
        return super().analyze(image)


class _ConcurrentRegionalVision(_EmptyVision):
    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._two_regions_started = threading.Event()
        self.active_regions = 0
        self.max_active_regions = 0
        self.regional_calls = 0

    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return _valid_m1_layout_completion()
        if image.planned_region is not None:
            with self._lock:
                self.regional_calls += 1
                self.active_regions += 1
                self.max_active_regions = max(
                    self.max_active_regions,
                    self.active_regions,
                )
                if self.active_regions >= 2:
                    self._two_regions_started.set()
            if not self._two_regions_started.wait(timeout=1):
                raise AssertionError("Independent drawing regions ran sequentially.")
            with self._lock:
                self.active_regions -= 1
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _DenseDimensionLayoutVision(_EmptyVision):
    def __init__(
        self,
        bbox: tuple[float, float, float, float] = (0.04, 0.04, 0.92, 0.88),
    ) -> None:
        super().__init__()
        self.dimension_images: list[RenderedDrawingPage] = []
        self.bbox = bbox

    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.DIMENSION_CLUSTER,
                        label="主视图尺寸密集区",
                        normalized_bbox=self.bbox,
                        confidence=0.97,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                ),
            )
        if image.planned_region is DrawingRegionType.DIMENSION_CLUSTER:
            self.dimension_images.append(image)
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _OverlappingViewAndDimensionLayoutVision(_EmptyVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            shared_bbox = (0.02, 0.02, 0.96, 0.92)
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.DRAWING_VIEW,
                        label="主视图",
                        normalized_bbox=shared_bbox,
                        confidence=0.96,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.DIMENSION_CLUSTER,
                        label="主视图尺寸标注",
                        normalized_bbox=shared_bbox,
                        confidence=0.90,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _OverlappingMixedLayoutVision(_EmptyVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            shared_bbox = (0.02, 0.02, 0.96, 0.92)
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.TITLE_BLOCK,
                        label="part identity block",
                        normalized_bbox=shared_bbox,
                        confidence=0.96,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.TECHNICAL_REQUIREMENTS,
                        label="technical requirements",
                        normalized_bbox=shared_bbox,
                        confidence=0.90,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _SemanticRoleGuardVision(_EmptyVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.DRAWING_VIEW,
                        label="quick release machining view",
                        normalized_bbox=(0.02, 0.02, 0.50, 0.92),
                        confidence=0.97,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.TITLE_BLOCK,
                        label="approval and release stamp",
                        normalized_bbox=(0.52, 0.02, 0.22, 0.92),
                        confidence=0.95,
                        semantic_role=DrawingLayoutSemanticRole.DOCUMENT_CONTROL,
                    ),
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.TITLE_BLOCK,
                        label="material and weight",
                        normalized_bbox=(0.74, 0.02, 0.24, 0.92),
                        confidence=0.94,
                        semantic_role=DrawingLayoutSemanticRole.DOCUMENT_CONTROL,
                    ),
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _MixedSemanticRoleRepairVision(_EmptyVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.DRAWING_VIEW,
                        label="main view",
                        normalized_bbox=(0.02, 0.02, 0.60, 0.92),
                        confidence=0.97,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.TITLE_BLOCK,
                        label="标题栏、材料、重量及审批",
                        normalized_bbox=(0.62, 0.02, 0.36, 0.92),
                        confidence=0.95,
                        semantic_role=DrawingLayoutSemanticRole.DOCUMENT_CONTROL,
                    ),
                ),
            )
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_REPAIR:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.DRAWING_VIEW,
                        label="main view",
                        normalized_bbox=(0.02, 0.02, 0.60, 0.92),
                        confidence=0.97,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.TITLE_BLOCK,
                        label="材料和重量",
                        normalized_bbox=(0.62, 0.02, 0.18, 0.92),
                        confidence=0.96,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.UNKNOWN,
                        label="审批签字区",
                        normalized_bbox=(0.80, 0.02, 0.18, 0.92),
                        confidence=0.96,
                        semantic_role=DrawingLayoutSemanticRole.DOCUMENT_CONTROL,
                    ),
                ),
            )
        if image.planned_region is DrawingRegionType.UNKNOWN:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(
                    DrawingVisionCandidate(
                        kind=DrawingFactKind.MATERIAL,
                        value="HPb59-1",
                        visible_text="材料 HPb59-1",
                        page=1,
                        normalized_bbox=(0.10, 0.20, 0.30, 0.08),
                        confidence=0.96,
                        region_type=DrawingRegionType.TITLE_BLOCK,
                        semantic_role=(
                            DrawingVisionSemanticRole.MANUFACTURING_FACT
                        ),
                    ),
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _NestedDimensionLayoutVision(_EmptyVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.DRAWING_VIEW,
                        label="main-view",
                        normalized_bbox=(0.02, 0.02, 0.94, 0.90),
                        confidence=0.96,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.DIMENSION_CLUSTER,
                        label="local-dimensions",
                        normalized_bbox=(0.20, 0.20, 0.25, 0.20),
                        confidence=0.90,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _BudgetExhaustionDuringCriticalRecheckVision(_EmptyVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.TITLE_BLOCK,
                        label="标题栏",
                        normalized_bbox=(0.02, 0.02, 0.96, 0.92),
                        confidence=0.96,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                ),
            )
        if image.planned_region is DrawingRegionType.TITLE_BLOCK:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=tuple(
                    DrawingVisionCandidate(
                        kind=DrawingFactKind.MATERIAL,
                        value=(
                            "6061 Alloy"
                            if index == 0
                            else f"6061 Alloy candidate {index + 1}"
                        ),
                        visible_text=f"Material candidate {index + 1}",
                        page=1,
                        normalized_bbox=(0.05, 0.05 + index * 0.08, 0.5, 0.05),
                        confidence=0.82,
                        needs_recheck=True,
                        semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                    )
                    for index in range(9)
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _ManyRegionalLayoutVision(_EmptyVision):
    def __init__(self) -> None:
        super().__init__()
        self.regional_calls = 0

    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=tuple(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.TECHNICAL_REQUIREMENTS,
                        label=f"region-{index}",
                        normalized_bbox=(0.01, index / 14, 0.98, 0.07),
                        confidence=0.95,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    )
                    for index in range(14)
                ),
            )
        if image.planned_region is not None:
            self.regional_calls += 1
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _RetryingManyRegionalLayoutVision(_ManyRegionalLayoutVision):
    def __init__(self) -> None:
        super().__init__()
        self.layout_attempts = 0
        self.audit_calls = 0

    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            self.images.append(image)
            self.layout_attempts += 1
            if self.layout_attempts < 3:
                raise DrawingVisionProviderError("temporary layout failure")
            return super().analyze(image)
        if image.extraction_mode is DrawingVisionExtractionMode.FACT_OMISSION_AUDIT:
            self.images.append(image)
            self.audit_calls += 1
            return DrawingVisionCompletion(model_id="vision-v1", candidates=())
        if image.planned_region is not None:
            self.images.append(image)
            self.regional_calls += 1
            raise DrawingVisionProviderError("temporary regional failure")
        return super().analyze(image)


class _RetryWithChangedImageVision(_EmptyVision):
    def __init__(self) -> None:
        super().__init__()
        self.technical_images: list[RenderedDrawingPage] = []

    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.TECHNICAL_REQUIREMENTS,
                        label="技术要求",
                        normalized_bbox=(0.02, 0.02, 0.96, 0.92),
                        confidence=0.96,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                ),
            )
        if image.planned_region is DrawingRegionType.TECHNICAL_REQUIREMENTS:
            self.technical_images.append(image)
            if len(self.technical_images) == 1:
                raise DrawingVisionProviderError("temporary provider failure")
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _MisclassifiedNamedRegionVision(_EmptyVision):
    def __init__(self, *, region_confidence: float = 0.97) -> None:
        super().__init__()
        self.region_confidence = region_confidence

    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.TITLE_BLOCK,
                        label="粗扫误判的标题栏",
                        normalized_bbox=(0.02, 0.02, 0.96, 0.96),
                        confidence=0.94,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                ),
            )
        if image.planned_region is DrawingRegionType.TITLE_BLOCK:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(
                    DrawingVisionCandidate(
                        kind=DrawingFactKind.TECHNICAL_NOTE,
                        value="未注倒角 C0.5",
                        visible_text="未注倒角 C0.5",
                        page=1,
                        normalized_bbox=(0.10, 0.20, 0.30, 0.08),
                        confidence=0.97,
                        region_type=DrawingRegionType.TECHNICAL_REQUIREMENTS,
                        region_confidence=self.region_confidence,
                        semantic_role=(
                            DrawingVisionSemanticRole.MANUFACTURING_FACT
                        ),
                    ),
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _RetryLayoutWithChangedImageVision(_EmptyVision):
    def __init__(self) -> None:
        super().__init__()
        self.layout_images: list[RenderedDrawingPage] = []

    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            self.layout_images.append(image)
            if len(self.layout_images) == 1:
                raise DrawingVisionProviderError("temporary layout failure")
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.DRAWING_VIEW,
                        label="主视图",
                        normalized_bbox=(0.04, 0.04, 0.92, 0.8),
                        confidence=0.96,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                ),
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _RateLimitedLayoutVision(_EmptyVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode in {
            DrawingVisionExtractionMode.LAYOUT_SCOUT,
            DrawingVisionExtractionMode.LAYOUT_REPAIR,
        }:
            raise DrawingVisionProviderHttpError(429)
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _RateLimitedThenSuccessfulVision(_EmptyVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if len(self.images) == 1:
            raise DrawingVisionProviderHttpError(
                429,
                provider_error_type="rate_limit_reached_error",
                retry_after_seconds=9,
            )
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _RegionRoutingVision(_EmptyVision):
    def __init__(self) -> None:
        super().__init__()
        self.regional_calls: list[DrawingRegionType] = []

    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.images.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                layout_regions=(
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.GENERAL_TOLERANCE,
                        label="通用公差",
                        normalized_bbox=(0.02, 0.02, 0.28, 0.2),
                        confidence=0.96,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.DIMENSION_CLUSTER,
                        label="尺寸区",
                        normalized_bbox=(0.04, 0.05, 0.7, 0.66),
                        confidence=0.96,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.TECHNICAL_REQUIREMENTS,
                        label="技术要求",
                        normalized_bbox=(0.04, 0.72, 0.5, 0.25),
                        confidence=0.96,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                    DrawingLayoutRegion(
                        region_type=DrawingRegionType.TITLE_BLOCK,
                        label="标题栏",
                        normalized_bbox=(0.62, 0.72, 0.36, 0.25),
                        confidence=0.96,
                        semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
                    ),
                ),
            )
        if image.planned_region is not None:
            self.regional_calls.append(image.planned_region)
        return DrawingVisionCompletion(model_id="vision-v1", candidates=())


class _BrokenIrPipeline:
    def build(self, **_: object) -> object:
        raise RuntimeError("synthetic IR failure")


def _task() -> DrawingAnalysisTask:
    attachment = DrawingPackageAttachment(
        attachment_id="attachment-1",
        role=DrawingAttachmentRole.PRIMARY_DRAWING,
        filename="drawing.png",
        media_type="image/png",
        size_bytes=100,
        sha256="a" * 64,
        storage_key="accepted/drawing.png",
    )
    return DrawingAnalysisTask(
        task_id="task-1",
        package=DrawingPackage(
            package_id="package-1",
            package_version=1,
            customer_ref="customer-1",
            inquiry_id="inquiry-1",
            inquiry_version=1,
            attachments=(attachment,),
        ),
        fingerprint="f" * 64,
        versions=DrawingAnalysisVersions(
            analyzer="analyzer-v1",
            model="model-v1",
            prompt="prompt-v1",
            verifier="verifier-v1",
            policy="policy-v1",
        ),
        status=DrawingTaskStatus.RUNNING,
        created_at=NOW,
        attempt_count=1,
    )


class DrawingIrPipelineTests(unittest.TestCase):
    def test_shadow_ir_reclassifies_a_clear_unknown_region_from_local_evidence(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_UnknownRegionReclassifiedVision(),
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-reclassified-unknown-region",
            completed_at=NOW,
        )

        self.assertEqual(result.facts, ())
        self.assertEqual(result.issues, ())
        assert result.drawing_ir is not None
        page_plan = result.drawing_ir.pages[0]
        observation = next(
            item
            for item in result.drawing_ir.observations
            if item.kind is DrawingFactKind.WEIGHT
        )
        self.assertIs(observation.region_type, DrawingRegionType.TITLE_BLOCK)
        self.assertIsNotNone(observation.region_id)
        assert observation.region_id is not None
        region = next(
            item for item in page_plan.regions if item.id == observation.region_id
        )
        self.assertIs(region.region_type, DrawingRegionType.TITLE_BLOCK)
        self.assertIs(region.initial_region_type, DrawingRegionType.UNKNOWN)
        self.assertIs(
            region.classification_source,
            DrawingRegionClassificationSource.LOCAL_REREAD,
        )
        self.assertIn(observation.evidence_ref, region.classification_evidence_refs)
        crop = next(item for item in page_plan.crops if item.region_id == region.id)
        self.assertIs(crop.purpose, DrawingRegionType.TITLE_BLOCK)
        self.assertEqual(crop.processing_status.value, "processed")

    def test_shadow_ir_keeps_a_mixed_unknown_region_pending(self) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_MixedUnknownRegionVision(),
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-mixed-unknown-region",
            completed_at=NOW,
        )

        self.assertEqual(result.facts, ())
        self.assertEqual(result.issues, ())
        assert result.drawing_ir is not None
        page_plan = result.drawing_ir.pages[0]
        self.assertEqual(
            {region.region_type for region in page_plan.regions},
            {DrawingRegionType.UNKNOWN},
        )
        observations = {
            item.kind: item for item in result.drawing_ir.observations
        }
        self.assertIs(
            observations[DrawingFactKind.WEIGHT].region_type,
            DrawingRegionType.TITLE_BLOCK,
        )
        self.assertIs(
            observations[DrawingFactKind.SURFACE_TREATMENT].region_type,
            DrawingRegionType.TECHNICAL_REQUIREMENTS,
        )
        self.assertTrue(
            all(item.normalized_bbox is not None for item in observations.values())
        )
        self.assertTrue(
            all(
                item.evidence_ref and item.evidence_ref in item.evidence_refs
                for item in observations.values()
            )
        )

    def test_shadow_ir_rejects_a_field_region_type_mismatch(self) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_InvalidUnknownRegionClassificationVision(),
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-invalid-unknown-region-classification",
            completed_at=NOW,
        )

        self.assertEqual(result.facts, ())
        self.assertEqual(result.issues, ())
        assert result.drawing_ir is not None
        observation = next(
            item
            for item in result.drawing_ir.observations
            if item.kind is DrawingFactKind.WEIGHT
        )
        self.assertIs(observation.region_type, DrawingRegionType.UNKNOWN)
        self.assertEqual(
            {region.region_type for region in result.drawing_ir.pages[0].regions},
            {DrawingRegionType.UNKNOWN},
        )

    def test_shadow_ir_keeps_a_missing_region_type_pending_with_evidence(self) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_MissingUnknownRegionClassificationVision(),
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-missing-unknown-region-classification",
            completed_at=NOW,
        )

        self.assertEqual(result.facts, ())
        self.assertEqual(result.issues, ())
        assert result.drawing_ir is not None
        observation = next(
            item
            for item in result.drawing_ir.observations
            if item.kind is DrawingFactKind.WEIGHT
        )
        self.assertIs(observation.region_type, DrawingRegionType.UNKNOWN)
        self.assertIsNotNone(observation.normalized_bbox)
        self.assertTrue(observation.evidence_ref)
        self.assertIn(observation.evidence_ref, observation.evidence_refs)
        region = result.drawing_ir.pages[0].regions[0]
        self.assertIs(region.region_type, DrawingRegionType.UNKNOWN)
        self.assertIs(
            region.classification_source,
            DrawingRegionClassificationSource.INITIAL_LAYOUT,
        )
        self.assertEqual(region.classification_evidence_refs, ())

    def test_shadow_pipeline_uses_the_dynamic_layout_map_before_regional_extraction(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _DynamicLayoutVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-dynamic-layout",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        page_plan = result.drawing_ir.pages[0]
        self.assertIs(page_plan.layout_source, DrawingLayoutSource.VISION)
        self.assertEqual(page_plan.layout_status.value, "processed")
        self.assertEqual(page_plan.layout_attempt_count, 1)
        self.assertGreater(page_plan.layout_coverage_ratio, 0.8)
        self.assertEqual(
            page_plan.layout_final_coverage_ratio,
            page_plan.layout_coverage_ratio,
        )
        self.assertTrue(page_plan.layout_final_coverage_verified)
        self.assertEqual(page_plan.layout_unassigned_region_count, 0)
        self.assertEqual(
            {region.region_type for region in page_plan.regions},
            {DrawingRegionType.DRAWING_VIEW, DrawingRegionType.TITLE_BLOCK},
        )
        self.assertEqual(
            {
                image.planned_region
                for image in vision.images
                if image.planned_region is not None
            },
            {DrawingRegionType.DRAWING_VIEW, DrawingRegionType.TITLE_BLOCK},
        )
        self.assertIs(
            vision.images[0].extraction_mode,
            DrawingVisionExtractionMode.LAYOUT_SCOUT,
        )
        self.assertEqual(result.drawing_ir.observations, ())

    def test_m1_layout_fingerprint_is_stable_across_replays(self) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )

        fingerprints: list[str] = []
        for report_id in ("report-layout-replay-1", "report-layout-replay-2"):
            result = EvidenceVerifiedDrawingPackageProcessor(
                deterministic=_StaticProcessor(baseline),
                renderer=_StaticRenderer(page),
                vision=_DynamicLayoutVision(),
                ir_mode=DrawingIrMode.SHADOW,
            ).process(
                _task(),
                report_id=report_id,
                completed_at=NOW,
            )
            assert result.drawing_ir is not None
            evaluation = result.drawing_ir.pages[0].layout_evaluation
            self.assertEqual(evaluation.status.value, "passed")
            self.assertEqual(len(evaluation.fingerprint), 64)
            fingerprints.append(evaluation.fingerprint)

        self.assertEqual(fingerprints[0], fingerprints[1])

    def test_layout_scout_response_parses_regions_without_creating_facts(
        self,
    ) -> None:
        body = json.dumps(
            {
                "model": "vision-v1",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "candidates": [],
                                    "layout_regions": [
                                        {
                                            "region_type": "drawing_view",
                                            "label": "A-A剖视图",
                                            "bbox": [0.12, 0.18, 0.42, 0.5],
                                            "confidence": 0.93,
                                            "semantic_role": "manufacturing",
                                        },
                                        {
                                            "region_type": "unknown",
                                            "label": "受控文件标记",
                                            "bbox": [0.8, 0.02, 0.16, 0.08],
                                            "confidence": 0.88,
                                            "semantic_role": "document_control",
                                        },
                                    ],
                                    "omission_regions": [],
                                    "instruction_regions": [],
                                }
                            )
                        }
                    }
                ],
            }
        )

        completion = _completion(
            body,
            page=1,
            configured_model="vision-v1",
        )

        self.assertEqual(completion.candidates, ())
        self.assertEqual(len(completion.layout_regions), 2)
        self.assertIs(
            completion.layout_regions[0].region_type,
            DrawingRegionType.DRAWING_VIEW,
        )
        self.assertIs(
            completion.layout_regions[1].semantic_role,
            DrawingLayoutSemanticRole.DOCUMENT_CONTROL,
        )

    def test_layout_scout_does_not_delegate_m2_routing_to_the_provider(self) -> None:
        body = json.dumps(
            {
                "model": "vision-v1",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "candidates": [
                                        {
                                            "field": "drawing_number",
                                            "value": "LJ0124",
                                            "visible_text": "图号 LJ0124",
                                            "page": 1,
                                            "bbox": [0.72, 0.82, 0.12, 0.04],
                                            "confidence": 0.97,
                                            "region_type": "title_block",
                                            "semantic_role": "manufacturing_fact",
                                        }
                                    ],
                                    "layout_regions": [
                                        {
                                            "region_type": "title_block",
                                            "label": "标题栏",
                                            "bbox": [0.65, 0.75, 0.35, 0.25],
                                            "confidence": 0.97,
                                            "semantic_role": "manufacturing",
                                            "detail_scan_required": False,
                                        },
                                        {
                                            "region_type": "drawing_view",
                                            "label": "主视图",
                                            "bbox": [0.02, 0.02, 0.73, 0.74],
                                            "confidence": 0.95,
                                            "semantic_role": "manufacturing",
                                            "detail_scan_required": True,
                                        },
                                    ],
                                    "omission_regions": [],
                                    "instruction_regions": [],
                                }
                            )
                        }
                    }
                ],
            }
        )

        completion = _completion(
            body,
            page=1,
            configured_model="vision-v1",
        )

        self.assertEqual(len(completion.candidates), 1)
        self.assertFalse(
            hasattr(completion.layout_regions[0], "detail_scan_required")
        )
        self.assertFalse(
            hasattr(completion.layout_regions[1], "detail_scan_required")
        )

    def test_m1_maps_and_m2_reads_each_manufacturing_region_without_whole_page_audit(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _SelectiveM2Vision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-selective-m2",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        modes = [image.extraction_mode for image in vision.images]
        self.assertEqual(
            sum(
                image.planned_region is DrawingRegionType.DRAWING_VIEW
                for image in vision.images
            ),
            1,
        )
        self.assertEqual(
            sum(
                image.planned_region is DrawingRegionType.TITLE_BLOCK
                for image in vision.images
            ),
            1,
        )
        self.assertNotIn(DrawingVisionExtractionMode.FACT_OMISSION_AUDIT, modes)
        self.assertNotIn(
            DrawingVisionExtractionMode.OMISSION_REGION_EXTRACTION,
            modes,
        )
        observed = {
            (item.kind, item.value)
            for item in result.drawing_ir.observations
        }
        self.assertIn((DrawingFactKind.DRAWING_NUMBER, "LJ0124"), observed)
        self.assertIn((DrawingFactKind.THREAD, "M11×1"), observed)
        title_region = next(
            region
            for region in result.drawing_ir.pages[0].regions
            if region.region_type is DrawingRegionType.TITLE_BLOCK
        )
        self.assertTrue(
            any(
                crop.region_id == title_region.id
                for crop in result.drawing_ir.pages[0].crops
            )
        )
        title_outcome = next(
            outcome
            for outcome in result.drawing_ir.observation_outcomes
            if outcome.region_id == title_region.id
        )
        self.assertIs(
            title_outcome.status,
            DrawingObservationRegionStatus.EXTRACTED,
        )

    def test_dynamic_layout_preserves_uncovered_ink_as_an_unknown_region(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png_with_uncovered_block(),
            width=1400,
            height=900,
        )
        vision = _PartialDynamicLayoutVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-layout-unassigned",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        page_plan = result.drawing_ir.pages[0]
        self.assertIs(page_plan.layout_source, DrawingLayoutSource.VISION)
        self.assertGreaterEqual(page_plan.layout_unassigned_region_count, 1)
        unknown = tuple(
            region
            for region in page_plan.regions
            if region.region_type is DrawingRegionType.UNKNOWN
        )
        self.assertTrue(unknown)
        self.assertTrue(
            any(
                crop.purpose is DrawingRegionType.UNKNOWN
                and crop.processing_status.value == "empty"
                for crop in page_plan.crops
            )
        )

    def test_shadow_page_reports_truthful_final_layout_statistics(self) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png_with_uncovered_block(),
            width=1400,
            height=900,
        )

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_LayoutStatisticsVision(),
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-layout-statistics",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        page_plan = result.drawing_ir.pages[0]
        self.assertEqual(page_plan.layout_document_control_region_count, 1)
        self.assertGreaterEqual(
            page_plan.layout_pending_region_count,
            page_plan.layout_unassigned_region_count,
        )
        self.assertEqual(
            page_plan.layout_pending_region_count,
            sum(
                region.region_type is DrawingRegionType.UNKNOWN
                and region.semantic_role
                is not DrawingLayoutSemanticRole.DOCUMENT_CONTROL
                for region in page_plan.regions
            ),
        )
        self.assertGreater(
            page_plan.layout_final_coverage_ratio,
            page_plan.layout_coverage_ratio,
        )
        self.assertTrue(page_plan.layout_final_coverage_verified)

    def test_shadow_layout_defers_soft_uncertainty_to_local_extraction(self) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png_with_uncovered_block(),
            width=1400,
            height=900,
        )
        vision = _RepairingLayoutVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-layout-soft-uncertainty",
            completed_at=NOW,
        )

        self.assertEqual(result.facts, ())
        self.assertEqual(result.issues, ())
        assert result.drawing_ir is not None
        page_plan = result.drawing_ir.pages[0]
        self.assertEqual(page_plan.layout_repair_attempt_count, 0)
        self.assertNotIn("drawing_layout_repair_applied", page_plan.issue_codes)
        self.assertEqual(
            page_plan.layout_evaluation.status.value,
            "needs_review",
        )
        self.assertTrue(
            any(
                image.planned_region is DrawingRegionType.UNKNOWN
                for image in vision.images
            )
        )
        self.assertEqual(
            sum(
                image.extraction_mode
                in {
                    DrawingVisionExtractionMode.LAYOUT_SCOUT,
                    DrawingVisionExtractionMode.LAYOUT_REPAIR,
                }
                for image in vision.images
            ),
            1,
        )

    def test_legacy_page_payload_derives_new_layout_counts(self) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png_with_uncovered_block(),
            width=1400,
            height=900,
        )
        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_LayoutStatisticsVision(),
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-legacy-layout-statistics",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        payload = drawing_ir_payload(result.drawing_ir)
        page_payload = payload["pages"][0]
        page_payload.pop("layout_repair_attempt_count")
        page_payload.pop("layout_final_coverage_ratio")
        page_payload.pop("layout_final_coverage_verified")
        page_payload.pop("layout_pending_region_count")
        page_payload.pop("layout_document_control_region_count")
        page_payload.pop("layout_evaluation")
        for crop_payload in page_payload["crops"]:
            crop_payload.pop("source_region_ids")

        restored = drawing_ir_from_payload(payload).pages[0]

        self.assertEqual(
            restored.layout_final_coverage_ratio,
            restored.layout_coverage_ratio,
        )
        self.assertFalse(restored.layout_final_coverage_verified)
        self.assertEqual(restored.layout_repair_attempt_count, 0)
        self.assertEqual(
            restored.layout_evaluation.status.value,
            "unverified",
        )
        self.assertEqual(restored.layout_document_control_region_count, 1)
        self.assertTrue(
            all(
                crop.source_region_ids == (crop.region_id,)
                for crop in restored.crops
            )
        )
        self.assertGreaterEqual(
            restored.layout_pending_region_count,
            restored.layout_unassigned_region_count,
        )

    def test_shadow_layout_failure_keeps_fixed_regions_as_an_explicit_fallback(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_EmptyVision(),
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-layout-fallback",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        page_plan = result.drawing_ir.pages[0]
        self.assertIs(
            page_plan.layout_source,
            DrawingLayoutSource.DETERMINISTIC_FALLBACK,
        )
        self.assertEqual(page_plan.layout_status.value, "failed")
        self.assertEqual(
            page_plan.layout_failure_code,
            "visual_layout_contract_invalid",
        )
        self.assertIn("drawing_layout_fallback", page_plan.issue_codes)
        self.assertGreater(len(page_plan.crops), 0)

    def test_failed_m1_layout_gate_defers_m2_region_reads(self) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _EmptyVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-m1-gate-failed",
            completed_at=NOW,
        )

        self.assertEqual(result.facts, ())
        self.assertEqual(result.issues, ())
        assert result.drawing_ir is not None
        page_plan = result.drawing_ir.pages[0]
        self.assertEqual(page_plan.layout_evaluation.status.value, "failed")
        self.assertIn(
            "layout_not_processed",
            page_plan.layout_evaluation.reason_codes,
        )
        self.assertFalse(
            any(image.planned_region is not None for image in vision.images)
        )
        self.assertEqual(
            [
                image.extraction_mode
                for image in vision.images
                if image.extraction_mode
                in {
                    DrawingVisionExtractionMode.LAYOUT_SCOUT,
                    DrawingVisionExtractionMode.LAYOUT_REPAIR,
                }
            ],
            [
                DrawingVisionExtractionMode.LAYOUT_SCOUT,
                DrawingVisionExtractionMode.LAYOUT_REPAIR,
            ],
        )
        self.assertTrue(page_plan.crops)
        self.assertTrue(
            all(
                crop.processing_status.value == "deferred"
                for crop in page_plan.crops
            )
        )
        self.assertEqual(page_plan.omission_audit_status.value, "deferred")

    def test_rate_limited_layout_does_not_run_semantic_repair_after_transport_retries(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _RateLimitedLayoutVision()

        with patch("factory_rfq.drawing.vision.time.sleep"):
            result = EvidenceVerifiedDrawingPackageProcessor(
                deterministic=_StaticProcessor(baseline),
                renderer=_StaticRenderer(page),
                vision=vision,
                ir_mode=DrawingIrMode.SHADOW,
            ).process(
                _task(),
                report_id="report-rate-limited-layout",
                completed_at=NOW,
            )

        assert result.drawing_ir is not None
        page_plan = result.drawing_ir.pages[0]
        self.assertEqual(page_plan.layout_attempt_count, 3)
        self.assertEqual(page_plan.layout_repair_attempt_count, 0)
        self.assertEqual(
            page_plan.layout_failure_code,
            "visual_provider_http_429",
        )
        self.assertEqual(page_plan.layout_evaluation.status.value, "failed")
        self.assertEqual(page_plan.layout_evaluation.coverage_ratio, 0)
        self.assertFalse(
            any(image.planned_region is not None for image in vision.images)
        )

    def test_rate_limit_retry_waits_without_downscaling_the_drawing(self) -> None:
        vision = _RateLimitedThenSuccessfulVision()
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
            extraction_mode=DrawingVisionExtractionMode.LAYOUT_SCOUT,
        )

        with patch("factory_rfq.drawing.vision.time.sleep") as sleep:
            result = _analyze_extraction(vision, page, None)

        self.assertEqual(result.attempts, 2)
        sleep.assert_called_once_with(9)
        self.assertEqual(vision.images[0].png_bytes, vision.images[1].png_bytes)
        self.assertEqual(vision.images[0].width, vision.images[1].width)
        self.assertEqual(vision.images[0].height, vision.images[1].height)
        self.assertEqual(result.retry_strategy, "rate_limit_backoff")

    def test_parallel_region_rate_limit_waits_once_without_downscaling(self) -> None:
        vision = _RateLimitedThenSuccessfulVision()
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
            planned_region=DrawingRegionType.DIMENSION_CLUSTER,
        )

        with patch("factory_rfq.drawing.vision.time.sleep") as sleep:
            results = _analyze_extractions_parallel(
                vision,
                ((page, DrawingRegionType.DIMENSION_CLUSTER),),
                heartbeat=None,
            )

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].attempts, 2)
        sleep.assert_called_once_with(9)
        self.assertEqual(vision.images[0].png_bytes, vision.images[1].png_bytes)
        self.assertEqual(results[0].retry_strategy, "rate_limit_backoff")

    def test_vision_response_parses_semantic_roles_and_omission_regions(
        self,
    ) -> None:
        body = json.dumps(
            {
                "model": "vision-v1",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "candidates": [
                                        {
                                            "field": "unresolved_annotation",
                                            "value": "release stamp",
                                            "visible_text": "release stamp",
                                            "bbox": [0.1, 0.1, 0.2, 0.05],
                                            "confidence": 0.95,
                                            "needs_recheck": False,
                                            "semantic_role": "document_control",
                                        }
                                    ],
                                    "omission_regions": [
                                        {
                                            "bbox": [0.6, 0.6, 0.1, 0.08],
                                            "confidence": 0.91,
                                            "semantic_role": "manufacturing_fact",
                                        }
                                    ],
                                    "instruction_regions": [],
                                }
                            )
                        }
                    }
                ],
            }
        )

        completion = _completion(
            body,
            page=1,
            configured_model="vision-v1",
        )

        self.assertEqual(
            completion.candidates[0].semantic_role,
            DrawingVisionSemanticRole.DOCUMENT_CONTROL,
        )
        self.assertEqual(
            completion.omission_regions[0].semantic_role,
            DrawingVisionSemanticRole.MANUFACTURING_FACT,
        )

    def test_vision_response_accepts_optional_feature_binding_semantics(self) -> None:
        body = json.dumps(
            {
                "model": "vision-v1",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "candidates": [
                                        {
                                            "field": "thread",
                                            "value": "M11x1",
                                            "visible_text": "M11x1",
                                            "bbox": [0.2, 0.3, 0.1, 0.04],
                                            "confidence": 0.96,
                                            "needs_recheck": False,
                                            "region_type": "dimension_cluster",
                                            "region_confidence": 0.93,
                                            "feature_type": "thread",
                                            "feature_label": "中心内螺纹",
                                            "binding_confidence": 0.84,
                                            "binding_basis": "leader",
                                            "binding_evidence_bbox": [0.16, 0.27, 0.22, 0.11],
                                        }
                                    ],
                                    "instruction_regions": [],
                                }
                            )
                        }
                    }
                ],
            }
        )

        completion = _completion(body, page=1, configured_model="vision-v1")

        candidate = completion.candidates[0]
        self.assertEqual(candidate.region_type, DrawingRegionType.DIMENSION_CLUSTER)
        self.assertEqual(candidate.region_confidence, 0.93)
        self.assertEqual(candidate.feature_type, DrawingFeatureType.THREAD)
        self.assertEqual(candidate.feature_label, "中心内螺纹")
        self.assertEqual(candidate.binding_confidence, 0.84)
        self.assertEqual(candidate.binding_basis, "leader")
        self.assertEqual(candidate.binding_evidence_bbox, (0.16, 0.27, 0.22, 0.11))

    def test_vision_response_keeps_legacy_candidates_compatible(self) -> None:
        body = json.dumps(
            {
                "model": "vision-v1",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "candidates": [
                                        {
                                            "field": "material",
                                            "value": "6061",
                                            "visible_text": "6061",
                                            "bbox": [0.7, 0.8, 0.1, 0.04],
                                            "confidence": 0.98,
                                            "needs_recheck": False,
                                        }
                                    ]
                                }
                            )
                        }
                    }
                ],
            }
        )

        candidate = _completion(
            body,
            page=1,
            configured_model="vision-v1",
        ).candidates[0]

        self.assertIsNone(candidate.region_type)
        self.assertIsNone(candidate.feature_type)
        self.assertIsNone(candidate.binding_confidence)
        self.assertIsNone(candidate.binding_evidence_bbox)

    def test_m2_reclassifies_an_explicit_ra_callout_out_of_dimensions(self) -> None:
        body = json.dumps(
            {
                "model": "vision-v1",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "candidates": [
                                        {
                                            "field": "dimensional_tolerance",
                                            "value": "Ra 3.2",
                                            "visible_text": "Ra 3.2",
                                            "bbox": [0.4, 0.2, 0.08, 0.04],
                                            "confidence": 0.94,
                                            "needs_recheck": False,
                                            "region_type": "dimension_cluster",
                                        }
                                    ],
                                    "instruction_regions": [],
                                }
                            )
                        }
                    }
                ],
            }
        )

        candidate = _completion(
            body,
            page=1,
            configured_model="vision-v1",
        ).candidates[0]

        self.assertIs(candidate.kind, DrawingFactKind.SURFACE_ROUGHNESS)

    def test_overlapping_planned_crops_keep_disjoint_field_scopes(self) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=400,
            height=200,
            source_region=(0.6, 0.7, 0.35, 0.25),
            planned_region=DrawingRegionType.TITLE_BLOCK,
        )
        completion = DrawingVisionCompletion(
            model_id="vision-v1",
            candidates=(
                DrawingVisionCandidate(
                    kind=DrawingFactKind.MATERIAL,
                    value="6061",
                    visible_text="6061",
                    page=1,
                    normalized_bbox=(0.1, 0.2, 0.2, 0.1),
                    confidence=0.98,
                ),
                DrawingVisionCandidate(
                    kind=DrawingFactKind.THREAD,
                    value="M6x1",
                    visible_text="M6x1",
                    page=1,
                    normalized_bbox=(0.3, 0.3, 0.2, 0.1),
                    confidence=0.96,
                ),
            ),
        )

        mapped = _completion_on_full_page(
            completion,
            page,
            planned_region=DrawingRegionType.TITLE_BLOCK,
        )

        self.assertEqual(
            tuple(item.kind for item in mapped.candidates),
            (DrawingFactKind.MATERIAL,),
        )
        self.assertEqual(
            mapped.candidates[0].region_type,
            DrawingRegionType.TITLE_BLOCK,
        )
        for actual, expected in zip(
            mapped.candidates[0].normalized_bbox,
            (0.635, 0.75, 0.07, 0.025),
            strict=True,
        ):
            self.assertAlmostEqual(actual, expected)

    def test_page_plan_exposes_quality_and_generic_regions(self) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )

        plan = plan_drawing_page(page)

        self.assertGreater(plan.quality.score, 0.5)
        self.assertEqual(plan.quality.width, 1400)
        self.assertTrue(plan.whole_page_ref.endswith(":page:1"))
        self.assertEqual(len(plan.crops), len(plan.regions))
        self.assertTrue(all(crop.normalized_bbox for crop in plan.crops))
        self.assertIn(DrawingRegionType.DRAWING_VIEW, {item.region_type for item in plan.regions})
        self.assertIn(DrawingRegionType.TITLE_BLOCK, {item.region_type for item in plan.regions})
        self.assertTrue(all(item.normalized_bbox is not None for item in plan.regions))

    def test_blank_page_is_degraded_instead_of_treated_as_readable(self) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(blank=True),
            width=1400,
            height=900,
        )

        plan = plan_drawing_page(page)

        self.assertLess(plan.quality.score, 0.5)
        self.assertIn("low_contrast", plan.quality.reason_codes)
        self.assertIn("drawing_page_low_contrast", plan.issue_codes)
        self.assertTrue(plan.retryable)

    def test_page_quality_detects_content_clipped_at_the_sheet_edge(self) -> None:
        image = Image.new("RGB", (1400, 900), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 100, 900, 700), outline="black", width=8)
        output = BytesIO()
        image.save(output, format="PNG")
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=output.getvalue(),
            width=1400,
            height=900,
        )

        plan = plan_drawing_page(page)

        self.assertIn(
            "possible_clipped_content",
            plan.quality.reason_codes,
        )
        self.assertEqual(plan.quality.status.value, "unreadable")
        self.assertIn(
            "drawing_page_possible_clipped_content",
            plan.issue_codes,
        )

    def test_page_quality_detects_severe_page_skew(self) -> None:
        image = Image.new("RGB", (1400, 900), "white")
        draw = ImageDraw.Draw(image)
        for y in range(100, 800, 70):
            draw.line((100, y, 1300, y), fill="black", width=4)
        image = image.rotate(
            6,
            resample=Image.Resampling.BILINEAR,
            expand=False,
            fillcolor="white",
        )
        output = BytesIO()
        image.save(output, format="PNG")
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=output.getvalue(),
            width=1400,
            height=900,
        )

        plan = plan_drawing_page(page)

        self.assertIn("severe_page_skew", plan.quality.reason_codes)
        self.assertEqual(plan.quality.status.value, "unreadable")

    def test_observations_preserve_evidence_and_keep_source_confidence_separate(self) -> None:
        report = _report_with_thread_facts()
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        plan = plan_drawing_page(page)

        observations = build_drawing_observations(report, (plan,))

        material = next(item for item in observations if item.kind is DrawingFactKind.MATERIAL)
        thread = next(item for item in observations if item.subject_hint == "中心内螺纹")
        self.assertEqual(material.region_type, DrawingRegionType.TITLE_BLOCK)
        self.assertEqual(material.source_confidence, 0.98)
        self.assertEqual(thread.evidence_ref, report.facts[1].evidence[0].ref)
        self.assertEqual(thread.subject_hint, "中心内螺纹")
        self.assertEqual(thread.extractor_version, "analyzer-v1/model-v1")

    def test_m2_observation_batch_exposes_normalized_facts_and_every_region_outcome(
        self,
    ) -> None:
        report = _report_with_thread_facts()
        report = replace(
            report,
            facts=(
                *report.facts,
                PackageDrawingFact(
                    kind=DrawingFactKind.THREAD,
                    value="M42x4(P1)-6g",
                    confidence=0.95,
                    technical_status=DrawingTechnicalStatus.UNCERTAIN,
                    evidence=(
                        _evidence(
                            "M42x4(P1)-6g",
                            (0.42, 0.45, 0.12, 0.04),
                        ),
                    ),
                ),
            ),
        )
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        planned = plan_drawing_page(page)
        completed = replace(
            planned,
            crops=tuple(
                replace(
                    crop,
                    processing_method=DrawingCropProcessingMethod.VISION,
                    processing_status=(
                        DrawingCropProcessingStatus.PROCESSED
                        if crop.purpose
                        in {
                            DrawingRegionType.TITLE_BLOCK,
                            DrawingRegionType.DIMENSION_CLUSTER,
                        }
                        else DrawingCropProcessingStatus.EMPTY
                    ),
                    attempt_count=1,
                    candidate_count=(
                        1
                        if crop.purpose
                        in {
                            DrawingRegionType.TITLE_BLOCK,
                            DrawingRegionType.DIMENSION_CLUSTER,
                        }
                        else 0
                    ),
                    elapsed_ms=25,
                )
                for crop in planned.crops
            ),
        )

        batch = DrawingObservationExtractor().extract(
            report=report,
            pages=(completed,),
        )

        material = next(
            item
            for item in batch.observations
            if item.kind is DrawingFactKind.MATERIAL
        )
        self.assertEqual(material.evidence_text, "HPb59-1")
        self.assertEqual(material.normalized_value, "HPb59-1")
        self.assertIsNotNone(material.normalized_bbox)
        normalized_thread = next(
            item
            for item in batch.observations
            if item.value == "M42x4(P1)-6g"
        )
        self.assertEqual(normalized_thread.normalized_value, "M42×4(P1)-6g")
        self.assertTrue(
            all(
                item.subject_hint is None
                and item.feature_type_hint is None
                and item.feature_label_hint is None
                and item.binding_confidence_hint is None
                and item.binding_basis_hint is None
                and item.binding_evidence_bbox is None
                for item in batch.observations
            )
        )
        self.assertEqual(len(batch.region_outcomes), len(completed.regions))
        self.assertEqual(len(batch.fingerprint), 64)
        self.assertTrue(
            all(
                outcome.status
                in {
                    DrawingObservationRegionStatus.EXTRACTED,
                    DrawingObservationRegionStatus.EMPTY,
                    DrawingObservationRegionStatus.EXCLUDED,
                    DrawingObservationRegionStatus.FAILED,
                    DrawingObservationRegionStatus.NEEDS_REVIEW,
                }
                for outcome in batch.region_outcomes
            )
        )
        assigned_observation = next(
            item for item in batch.observations if item.region_id is not None
        )
        assigned_outcome = next(
            outcome
            for outcome in batch.region_outcomes
            if outcome.region_id == assigned_observation.region_id
        )
        self.assertIs(
            assigned_outcome.status,
            DrawingObservationRegionStatus.EXTRACTED,
        )
        self.assertIn(
            assigned_observation.id,
            assigned_outcome.observation_ids,
        )

    def test_same_physical_evidence_is_one_observation_even_if_legacy_facts_repeat(self) -> None:
        report = _report_with_thread_facts()
        duplicated = replace(report, facts=(*report.facts, report.facts[1]))
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )

        observations = build_drawing_observations(
            duplicated,
            (plan_drawing_page(page),),
        )

        self.assertEqual(len(observations), 3)
        self.assertEqual(len({item.id for item in observations}), 3)

    def test_m2_does_not_force_an_observation_into_a_distant_same_type_region(
        self,
    ) -> None:
        baseline = _report_with_thread_facts()
        report = replace(
            baseline,
            facts=(
                PackageDrawingFact(
                    kind=DrawingFactKind.MATERIAL,
                    value="6061",
                    confidence=0.93,
                    technical_status=DrawingTechnicalStatus.UNCERTAIN,
                    evidence=(_evidence("6061", (0.05, 0.05, 0.05, 0.03)),),
                ),
            ),
        )
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )

        batch = DrawingObservationExtractor().extract(
            report=report,
            pages=(plan_drawing_page(page),),
        )

        self.assertIsNone(batch.observations[0].region_id)
        self.assertEqual(
            batch.unassigned_observation_ids,
            (batch.observations[0].id,),
        )

    def test_m2_region_outcome_preserves_the_crop_failure_reason(self) -> None:
        report = _report_with_thread_facts()
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        planned = plan_drawing_page(page)
        deferred_crop = replace(
            planned.crops[0],
            processing_method=DrawingCropProcessingMethod.VISION,
            processing_status=DrawingCropProcessingStatus.DEFERRED,
            attempt_count=1,
            elapsed_ms=25,
            failure_code="visual_extraction_deferred_for_verification_budget",
        )
        completed = replace(
            planned,
            crops=(deferred_crop, *planned.crops[1:]),
        )

        batch = DrawingObservationExtractor().extract(
            report=report,
            pages=(completed,),
        )
        outcome = next(
            item
            for item in batch.region_outcomes
            if item.region_id == deferred_crop.region_id
        )

        self.assertIs(
            outcome.status,
            DrawingObservationRegionStatus.NEEDS_REVIEW,
        )
        self.assertIn(
            "visual_extraction_deferred_for_verification_budget",
            outcome.issue_codes,
        )

    def test_m2_shared_crop_completes_every_source_region(self) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        planned = plan_drawing_page(page)
        primary = replace(
            planned.regions[0],
            region_type=DrawingRegionType.DRAWING_VIEW,
            semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
            confidence=0.95,
        )
        alias = replace(
            planned.regions[1],
            id="region-shared-crop-alias",
            region_type=DrawingRegionType.DRAWING_VIEW,
            normalized_bbox=primary.normalized_bbox,
            semantic_role=DrawingLayoutSemanticRole.MANUFACTURING,
            confidence=0.85,
        )
        shared_crop = replace(
            planned.crops[0],
            region_id=primary.id,
            normalized_bbox=primary.normalized_bbox,
            purpose=DrawingRegionType.DRAWING_VIEW,
            processing_method=DrawingCropProcessingMethod.VISION,
            processing_status=DrawingCropProcessingStatus.PROCESSED,
            attempt_count=1,
            candidate_count=1,
            elapsed_ms=25,
            source_region_ids=(primary.id, alias.id),
        )
        completed = replace(
            planned,
            regions=(primary, alias),
            crops=(shared_crop,),
        )
        report = replace(
            _report_with_thread_facts(),
            facts=(
                PackageDrawingFact(
                    kind=DrawingFactKind.THREAD,
                    value="M11x1",
                    confidence=0.95,
                    technical_status=DrawingTechnicalStatus.UNCERTAIN,
                    evidence=(
                        _evidence(
                            "M11x1",
                            primary.normalized_bbox,
                        ),
                    ),
                ),
            ),
        )

        batch = DrawingObservationExtractor().extract(
            report=report,
            pages=(completed,),
        )

        self.assertEqual(len(batch.observations), 1)
        outcomes = {
            outcome.region_id: outcome
            for outcome in batch.region_outcomes
        }
        self.assertIs(
            outcomes[primary.id].status,
            DrawingObservationRegionStatus.EXTRACTED,
        )
        self.assertIs(
            outcomes[alias.id].status,
            DrawingObservationRegionStatus.EXTRACTED,
        )
        self.assertEqual(
            outcomes[alias.id].observation_ids,
            outcomes[primary.id].observation_ids,
        )

    def test_binding_projection_keeps_m2_ids_when_legacy_hints_conflict(
        self,
    ) -> None:
        report = _report_with_thread_facts()
        pdf_evidence = DrawingEvidence(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            text="M11×1",
            kind=DrawingEvidenceKind.PDF_TEXT,
            line=12,
            normalized_bbox=(0.18, 0.32, 0.08, 0.03),
        )
        conflicting = replace(
            report,
            facts=(
                PackageDrawingFact(
                    kind=DrawingFactKind.THREAD,
                    value="M11×1",
                    confidence=0.97,
                    technical_status=DrawingTechnicalStatus.UNCERTAIN,
                    evidence=(pdf_evidence,),
                    subject_hint="内螺纹 A",
                ),
                PackageDrawingFact(
                    kind=DrawingFactKind.THREAD,
                    value="M11x1",
                    confidence=0.96,
                    technical_status=DrawingTechnicalStatus.UNCERTAIN,
                    evidence=(
                        _evidence(
                            "M11x1",
                            (0.181, 0.321, 0.079, 0.029),
                        ),
                    ),
                    subject_hint="内螺纹 B",
                ),
            ),
        )
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        plan = plan_drawing_page(page)
        batch = DrawingObservationExtractor().extract(
            report=conflicting,
            pages=(plan,),
        )

        projected = project_binding_observations(
            observations=batch.observations,
            report=conflicting,
            pages=(plan,),
        )

        self.assertEqual(
            {item.id for item in projected},
            {item.id for item in batch.observations},
        )
        self.assertEqual(len(projected), 1)
        self.assertIsNone(projected[0].subject_ref)
        self.assertIsNone(projected[0].subject_hint)

    def test_pdf_and_vision_aliases_at_same_location_merge_into_one_observation(self) -> None:
        report = _report_with_thread_facts()
        pdf_evidence = DrawingEvidence(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            text="M11×1",
            kind=DrawingEvidenceKind.PDF_TEXT,
            line=12,
            normalized_bbox=(0.18, 0.32, 0.08, 0.03),
        )
        vision_evidence = _evidence("M11x1", (0.181, 0.321, 0.079, 0.029))
        aliases = replace(
            report,
            facts=(
                PackageDrawingFact(
                    kind=DrawingFactKind.THREAD,
                    value="M11×1",
                    confidence=0.97,
                    technical_status=DrawingTechnicalStatus.UNCERTAIN,
                    evidence=(pdf_evidence, vision_evidence),
                ),
            ),
        )
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )

        observations = build_drawing_observations(aliases, (plan_drawing_page(page),))

        self.assertEqual(len(observations), 1)
        self.assertEqual(len(observations[0].evidence_refs), 2)
        self.assertEqual(set(observations[0].sources), {"pdf_text", "vision"})

    def test_pdf_and_vision_aliases_merge_even_when_legacy_facts_are_separate(
        self,
    ) -> None:
        report = _report_with_thread_facts()
        pdf_evidence = DrawingEvidence(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            text="M11×1",
            kind=DrawingEvidenceKind.PDF_TEXT,
            line=12,
            normalized_bbox=(0.18, 0.32, 0.08, 0.03),
        )
        aliases = replace(
            report,
            facts=(
                PackageDrawingFact(
                    kind=DrawingFactKind.THREAD,
                    value="M11×1",
                    confidence=0.97,
                    technical_status=DrawingTechnicalStatus.UNCERTAIN,
                    evidence=(pdf_evidence,),
                ),
                PackageDrawingFact(
                    kind=DrawingFactKind.THREAD,
                    value="M11x1",
                    confidence=0.96,
                    technical_status=DrawingTechnicalStatus.UNCERTAIN,
                    evidence=(_evidence("M11x1", (0.181, 0.321, 0.079, 0.029)),),
                ),
            ),
        )
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )

        observations = build_drawing_observations(
            aliases,
            (plan_drawing_page(page),),
        )

        self.assertEqual(len(observations), 1)
        self.assertEqual(set(observations[0].sources), {"pdf_text", "vision"})

    def test_nearby_same_source_annotations_do_not_merge_on_bbox_alone(self) -> None:
        report = _report_with_thread_facts()
        nearby = replace(
            report,
            facts=(
                PackageDrawingFact(
                    kind=DrawingFactKind.THREAD,
                    value="M11x1",
                    confidence=0.97,
                    technical_status=DrawingTechnicalStatus.UNCERTAIN,
                    evidence=(_evidence("M11x1", (0.18, 0.32, 0.08, 0.03)),),
                ),
                PackageDrawingFact(
                    kind=DrawingFactKind.THREAD,
                    value="M11x1",
                    confidence=0.96,
                    technical_status=DrawingTechnicalStatus.UNCERTAIN,
                    evidence=(_evidence("M11x1", (0.19, 0.33, 0.08, 0.03)),),
                ),
            ),
        )
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )

        observations = build_drawing_observations(
            nearby,
            (plan_drawing_page(page),),
        )

        self.assertEqual(len(observations), 2)

    def test_feature_graph_does_not_merge_same_thread_text_at_two_locations(self) -> None:
        report = _report_with_thread_facts()
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        plan = plan_drawing_page(page)
        observations = build_drawing_observations(report, (plan,))

        graph = build_feature_graph(observations)

        thread_features = tuple(
            item
            for item in graph.features
            if any(
                observation.kind is DrawingFactKind.THREAD
                and observation.id in item.observation_ids
                for observation in observations
            )
        )
        self.assertEqual(len(thread_features), 2)
        thread_bindings = tuple(
            item
            for item in graph.bindings
            if next(
                observation for observation in observations if observation.id == item.observation_id
            ).kind
            is DrawingFactKind.THREAD
        )
        self.assertEqual(len(thread_bindings), 2)
        self.assertTrue(
            all(item.status is DrawingBindingStatus.AMBIGUOUS for item in thread_bindings)
        )
        self.assertTrue(all(item.confidence < 1 for item in thread_bindings))
        self.assertTrue(
            all(item.feature_type is DrawingFeatureType.UNKNOWN_FEATURE for item in thread_features)
        )

    def test_pipeline_round_trip_and_legacy_report_compatibility(self) -> None:
        report = _report_with_thread_facts()
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )

        drawing_ir = DrawingIrPipeline().build(
            report=report,
            pages=(page,),
            mode=DrawingIrMode.SHADOW,
        )
        restored_ir = drawing_ir_from_payload(drawing_ir_payload(drawing_ir))

        self.assertEqual(restored_ir, drawing_ir)
        with self.assertRaisesRegex(
            ValueError,
            "must cover every M1 region",
        ):
            replace(
                drawing_ir,
                observation_outcomes=drawing_ir.observation_outcomes[:-1],
            )
        legacy_without_m2 = replace(
            drawing_ir,
            observation_outcomes=(),
            unassigned_observation_ids=(),
            observation_fingerprint="",
        )
        self.assertFalse(legacy_without_m2.observation_outcomes)
        self.assertEqual(restored_ir.schema_version, "drawing-ir.v1")
        self.assertEqual(restored_ir.mode, DrawingIrMode.SHADOW)
        self.assertEqual(len(restored_ir.observations), 3)
        self.assertEqual(
            len(restored_ir.observation_outcomes),
            len(restored_ir.pages[0].regions),
        )
        self.assertEqual(len(restored_ir.observation_fingerprint), 64)
        self.assertTrue(restored_ir.unassigned_observation_ids)
        self.assertEqual(len(restored_ir.comparison_fingerprint), 64)
        self.assertTrue(restored_ir.views)
        self.assertTrue(
            any(
                relation.relation_type is DrawingRelationType.SHOWN_IN_VIEW
                for relation in restored_ir.relations
            )
        )
        self.assertTrue(restored_ir.uncertainties)
        ambiguous_ids = {
            item.observation_id
            for item in restored_ir.bindings
            if item.status is not DrawingBindingStatus.BOUND
        }
        self.assertTrue(
            all(
                requirement.kind is DrawingRequirementKind.UNKNOWN
                for requirement in restored_ir.requirements
                if requirement.observation_ids[0] in ambiguous_ids
            )
        )
        material_id = next(
            item.id for item in restored_ir.observations if item.kind is DrawingFactKind.MATERIAL
        )
        self.assertFalse(
            any(
                relation.source_id == material_id
                and relation.relation_type is DrawingRelationType.DIMENSION_APPLIES_TO
                for relation in restored_ir.relations
            )
        )
        thread_ids = {
            item.id for item in restored_ir.observations if item.kind is DrawingFactKind.THREAD
        }
        self.assertTrue(
            any(
                relation.source_id in thread_ids
                and relation.relation_type is DrawingRelationType.DIMENSION_APPLIES_TO
                for relation in restored_ir.relations
            )
        )

        report_with_ir = replace(report, drawing_ir=drawing_ir)
        payload = _report_payload(report_with_ir)
        record = DrawingAnalysisReportRecord(
            id=report.report_id,
            task_id=report.task_id,
            package_id=report.package_id,
            package_version=report.package_version,
            fingerprint=report.fingerprint,
            technical_status=report.technical_status.value,
            report_payload=payload,
            created_at=report.completed_at,
        )
        self.assertEqual(_report(record).drawing_ir, drawing_ir)

        del payload["drawing_ir"]
        record.report_payload = payload
        self.assertIsNone(_report(record).drawing_ir)

    def test_comparison_fingerprint_ignores_report_identity_and_mode(self) -> None:
        report = _report_with_thread_facts()
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )

        shadow = DrawingIrPipeline().build(
            report=report,
            pages=(page,),
            mode=DrawingIrMode.SHADOW,
        )
        active = DrawingIrPipeline().build(
            report=replace(report, report_id="different-report"),
            pages=(page,),
            mode=DrawingIrMode.ACTIVE,
        )

        self.assertEqual(
            shadow.comparison_fingerprint,
            active.comparison_fingerprint,
        )

    def test_semantic_graph_links_cross_view_identity_and_explicit_tolerance(
        self,
    ) -> None:
        baseline = _report_with_thread_facts()
        report = replace(
            baseline,
            facts=(
                PackageDrawingFact(
                    kind=DrawingFactKind.GENERAL_TOLERANCE,
                    value="未注尺寸 ±0.2",
                    confidence=0.96,
                    technical_status=DrawingTechnicalStatus.VERIFIED,
                    evidence=(_evidence("未注尺寸 ±0.2", (0.05, 0.06, 0.2, 0.04)),),
                ),
                PackageDrawingFact(
                    kind=DrawingFactKind.DIMENSIONAL_TOLERANCE,
                    value="Ø12.7 0/-0.1",
                    confidence=0.97,
                    technical_status=DrawingTechnicalStatus.VERIFIED,
                    evidence=(_evidence("Ø12.7 0/-0.1", (0.25, 0.35, 0.14, 0.04)),),
                    subject_ref="feature:center-bore",
                ),
                PackageDrawingFact(
                    kind=DrawingFactKind.DIMENSIONAL_TOLERANCE,
                    value="Ø12.7",
                    confidence=0.94,
                    technical_status=DrawingTechnicalStatus.VERIFIED,
                    evidence=(
                        _evidence(
                            "Ø12.7",
                            (0.55, 0.35, 0.1, 0.04),
                            page=2,
                        ),
                    ),
                    subject_ref="feature:center-bore",
                ),
            ),
        )
        pages = (
            RenderedDrawingPage(
                attachment_id="attachment-1",
                attachment_sha256="a" * 64,
                page=1,
                png_bytes=_png(),
                width=1400,
                height=900,
            ),
            RenderedDrawingPage(
                attachment_id="attachment-1",
                attachment_sha256="a" * 64,
                page=2,
                png_bytes=_png(),
                width=1400,
                height=900,
            ),
        )

        drawing_ir = DrawingIrPipeline().build(
            report=report,
            pages=pages,
            mode=DrawingIrMode.SHADOW,
        )

        relation_types = {item.relation_type for item in drawing_ir.relations}
        self.assertIn(
            DrawingRelationType.SAME_FEATURE_ACROSS_VIEWS,
            relation_types,
        )
        self.assertIn(
            DrawingRelationType.EXCEPTION_TO_GENERAL_RULE,
            relation_types,
        )

    def test_worker_processor_writes_shadow_ir_without_changing_legacy_facts(self) -> None:
        baseline = _report_with_thread_facts()
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        processor = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_StaticVision(),
            ir_mode=DrawingIrMode.SHADOW,
        )

        result = processor.process(
            _task(),
            report_id="report-shadow",
            completed_at=NOW,
        )
        legacy_result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_StaticVision(),
            ir_mode=DrawingIrMode.LEGACY,
        ).process(
            _task(),
            report_id="report-shadow",
            completed_at=NOW,
        )

        self.assertIsNotNone(result.drawing_ir)
        assert result.drawing_ir is not None
        self.assertEqual(result.drawing_ir.mode, DrawingIrMode.SHADOW)
        self.assertEqual(result.facts, legacy_result.facts)
        self.assertEqual(result.issues, legacy_result.issues)
        self.assertTrue(
            all(
                observation.subject_hint is None
                and observation.feature_type_hint is None
                and observation.binding_confidence_hint is None
                for observation in result.drawing_ir.observations
            )
        )
        center_feature = next(
            item
            for item in result.drawing_ir.features
            if item.label == "中心内螺纹"
        )
        bound = next(
            item
            for item in result.drawing_ir.bindings
            if item.feature_id == center_feature.id
        )
        self.assertGreater(bound.confidence, 0.6)
        self.assertLess(bound.confidence, 0.86)

    def test_shadow_mode_extracts_planned_regions_without_changing_legacy_facts(
        self,
    ) -> None:
        baseline = _report_with_thread_facts()
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        shadow_vision = _ValidM1EmptyVision()

        shadow = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=shadow_vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-shadow-page",
            completed_at=NOW,
        )
        legacy = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_EmptyVision(),
            ir_mode=DrawingIrMode.LEGACY,
        ).process(
            _task(),
            report_id="report-shadow-page",
            completed_at=NOW,
        )

        self.assertIsNotNone(shadow.drawing_ir)
        self.assertEqual(shadow.facts, legacy.facts)
        self.assertEqual(shadow.issues, legacy.issues)
        self.assertEqual(len(shadow_vision.images), 7)
        self.assertFalse(
            any(
                image.source_region is None
                and image.planned_region is None
                and image.extraction_mode
                in {
                    DrawingVisionExtractionMode.STANDARD,
                    DrawingVisionExtractionMode.QUOTE_SCAN_FALLBACK,
                }
                for image in shadow_vision.images
            )
        )
        self.assertEqual(
            {
                image.planned_region
                for image in shadow_vision.images
                if image.planned_region is not None
            },
            {
                DrawingRegionType.DRAWING_VIEW,
                DrawingRegionType.DIMENSION_CLUSTER,
                DrawingRegionType.TITLE_BLOCK,
                DrawingRegionType.TECHNICAL_REQUIREMENTS,
                DrawingRegionType.GENERAL_TOLERANCE,
            },
        )
        self.assertEqual(
            sum(
                image.source_region is None and image.planned_region is None
                for image in shadow_vision.images
            ),
            1,
        )

    def test_shadow_ir_does_not_run_or_consume_the_legacy_whole_page_scout(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_WholePageScoutOnlyVision(),
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-whole-page-scout",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        observed = {(item.kind, item.value) for item in result.drawing_ir.observations}
        self.assertFalse(
            {
                (DrawingFactKind.DRAWING_NUMBER, "LJ0124"),
                (DrawingFactKind.WEIGHT, "6 g"),
                (DrawingFactKind.DECLARED_UNIT, "mm"),
            }
            & observed
        )

    def test_page_plan_covers_upper_right_drawing_identification_panel(self) -> None:
        image = Image.new("RGB", (1400, 900), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((1220, 55, 1370, 145), outline="black", width=4)
        draw.text((1250, 85), "LJ0124", fill="black")
        draw.rectangle((940, 680, 1370, 880), outline="black", width=4)
        output = BytesIO()
        image.save(output, format="PNG")
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=output.getvalue(),
            width=1400,
            height=900,
        )

        plan = plan_drawing_page(page)

        title_regions = tuple(
            item
            for item in plan.regions
            if item.region_type is DrawingRegionType.TITLE_BLOCK
        )
        self.assertTrue(
            any(
                x <= 0.92 <= x + width and y <= 0.10 <= y + height
                for x, y, width, height in (
                    item.normalized_bbox for item in title_regions
                )
            )
        )

    def test_m2_does_not_run_targeted_omission_retries(self) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _EmptyThenRecoveredTargetVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-empty-target-retry",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        self.assertEqual(vision.target_attempts, 0)
        self.assertFalse(
            any(
                item.value == "unspecified chamfer C0.5"
                for item in result.drawing_ir.observations
            )
        )
        self.assertEqual(
            result.drawing_ir.pages[0].omission_audit_status.value,
            "deferred",
        )

    def test_m2_never_spends_budget_on_m4_omission_targets(self) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _MultipleEmptyThenRecoveredTargetVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-multiple-empty-target-retry",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        self.assertEqual(vision.target_attempts, {})
        recovered = {
            item.value
            for item in result.drawing_ir.observations
            if item.kind is DrawingFactKind.TECHNICAL_NOTE
            and item.value.startswith("recovered omission ")
        }
        self.assertEqual(recovered, set())
        self.assertFalse(
            any(
                crop.failure_code == "visual_analysis_budget_exceeded"
                for crop in result.drawing_ir.pages[0].crops
            )
        )

    def test_shadow_ir_excludes_document_control_and_unclassified_plain_stamps(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_DocumentControlNoiseVision(),
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-document-control-noise",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        values = {item.value for item in result.drawing_ir.observations}
        self.assertNotIn("PRODUCTION RELEASED", values)
        self.assertNotIn("plain unclassified stamp", values)
        self.assertNotIn("unclassified administrative label", values)

    def test_shadow_noise_filter_keeps_the_formal_report_at_deterministic_facts(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        shadow = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_DualLaneDocumentControlVision(),
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-shadow-document-control",
            completed_at=NOW,
        )
        legacy = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_DualLaneDocumentControlVision(),
            ir_mode=DrawingIrMode.LEGACY,
        ).process(
            _task(),
            report_id="report-legacy-document-control",
            completed_at=NOW,
        )

        self.assertEqual(shadow.facts, ())
        self.assertTrue(any(fact.value == "document status marker" for fact in legacy.facts))
        assert shadow.drawing_ir is not None
        self.assertFalse(
            any(item.value == "document status marker" for item in shadow.drawing_ir.observations)
        )

    def test_m2_does_not_call_the_whole_page_audit_provider(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_InvalidAuditCandidateVision(),
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-invalid-audit-candidate",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        self.assertFalse(
            any(
                item.value == "audit must not create this fact"
                for item in result.drawing_ir.observations
            )
        )
        page_plan = result.drawing_ir.pages[0]
        self.assertEqual(page_plan.omission_audit_status.value, "deferred")
        self.assertIsNone(page_plan.omission_audit_failure_code)
        self.assertIn("drawing_m4_omission_audit_pending", page_plan.issue_codes)

    def test_m2_leaves_uncovered_mark_discovery_for_m4(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _TargetedOmissionVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-targeted-omission",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        self.assertFalse(
            any(
                item.kind is DrawingFactKind.SURFACE_TREATMENT
                and item.value == "white nickel 3-10 um"
                for item in result.drawing_ir.observations
            )
        )
        page_plan = result.drawing_ir.pages[0]
        self.assertEqual(page_plan.omission_audit_candidate_count, 0)
        self.assertEqual(page_plan.omission_audit_status.value, "deferred")
        targeted = [
            item
            for item in vision.images
            if item.extraction_mode is DrawingVisionExtractionMode.OMISSION_REGION_EXTRACTION
        ]
        self.assertEqual(targeted, [])

    def test_m2_does_not_create_failed_m4_target_crops(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _FailTargetedOmissionVision()
        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-failed-targeted-omission",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        page_plan = result.drawing_ir.pages[0]
        targeted = [
            image
            for image in vision.images
            if image.extraction_mode
            is DrawingVisionExtractionMode.OMISSION_REGION_EXTRACTION
        ]
        self.assertEqual(targeted, [])
        self.assertEqual(page_plan.omission_audit_status.value, "deferred")

    def test_shadow_ir_overlaps_independent_regional_provider_waits(self) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _ConcurrentRegionalVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-concurrent-regions",
            completed_at=NOW,
        )

        self.assertIsNotNone(result.drawing_ir)
        self.assertEqual(vision.regional_calls, 6)
        self.assertGreaterEqual(vision.max_active_regions, 2)

    def test_parallel_region_budget_is_reserved_in_plan_order(self) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _ConcurrentRegionalVision()
        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
            max_provider_calls_per_task=5,
        ).process(
            _task(),
            report_id="report-deterministic-budget-order",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        crops = {crop.purpose: crop for crop in result.drawing_ir.pages[0].crops}
        title_statuses = sorted(
            crop.processing_status.value
            for crop in result.drawing_ir.pages[0].crops
            if crop.purpose is DrawingRegionType.TITLE_BLOCK
        )
        self.assertEqual(title_statuses, ["deferred", "empty"])
        self.assertEqual(
            crops[DrawingRegionType.TECHNICAL_REQUIREMENTS].processing_status.value,
            "empty",
        )
        self.assertEqual(
            crops[DrawingRegionType.GENERAL_TOLERANCE].processing_status.value,
            "empty",
        )
        self.assertEqual(
            result.drawing_ir.pages[0].omission_audit_status.value,
            "deferred",
        )
        self.assertFalse(
            any(
                crop.failure_code == "visual_analysis_budget_exceeded"
                for crop in result.drawing_ir.pages[0].crops
            )
        )

    def test_shadow_ir_covers_lj0124_quote_facts_without_downstream_side_effects(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _Lj0124CoverageVision()
        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-lj0124-coverage",
            completed_at=NOW,
        )

        self.assertEqual(result.facts, ())
        self.assertEqual(result.issues, ())
        self.assertIsNotNone(result.drawing_ir)
        assert result.drawing_ir is not None
        observed = {(item.kind, item.value) for item in result.drawing_ir.observations}
        self.assertTrue(
            {
                (DrawingFactKind.PART_NAME, "内套"),
                (DrawingFactKind.DRAWING_NUMBER, "LJ0124"),
                (DrawingFactKind.MATERIAL, "HPb59-1"),
                (DrawingFactKind.WEIGHT, "6 g"),
                (DrawingFactKind.DECLARED_UNIT, "mm"),
                (DrawingFactKind.REVISION, "0"),
                (DrawingFactKind.THREAD, "M11×1"),
                (DrawingFactKind.DIMENSIONAL_TOLERANCE, "Ø7 +0.2/0"),
                (DrawingFactKind.DIMENSIONAL_TOLERANCE, "Ø12.7 0/-0.1"),
                (DrawingFactKind.DIMENSIONAL_TOLERANCE, "Ø12.9 0/-0.1"),
                (DrawingFactKind.DIMENSIONAL_TOLERANCE, "10.2±0.1"),
                (DrawingFactKind.DIMENSIONAL_TOLERANCE, "12.2"),
                (DrawingFactKind.DIMENSIONAL_TOLERANCE, "槽宽 2"),
                (DrawingFactKind.GENERAL_TOLERANCE, "未注尺寸公差 ±0.1/±0.2/±0.3/±0.5；角度 ±0.5°"),
                (DrawingFactKind.SURFACE_ROUGHNESS, "Ra3.2"),
                (DrawingFactKind.SURFACE_ROUGHNESS, "Ra1.6"),
                (DrawingFactKind.SURFACE_TREATMENT, "白镍 3μm≤Ni≤10μm"),
                (DrawingFactKind.TECHNICAL_NOTE, "未注倒角 C0.5"),
                (DrawingFactKind.TECHNICAL_NOTE, "螺纹与 AT13 系列接头配合"),
                (DrawingFactKind.TECHNICAL_NOTE, "其余未标尺寸参考 3D"),
            }.issubset(observed)
        )
        self.assertTrue(
            all(
                item.normalized_bbox is not None and item.evidence_ref and item.evidence_text
                for item in result.drawing_ir.observations
            )
        )
        self.assertEqual(vision.audit_known_facts, ())

    def test_shadow_ir_retries_only_the_failed_crop_and_records_processing_status(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _RetryTechnicalRegionOnceVision()
        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-region-retry",
            completed_at=NOW,
        )

        self.assertEqual(
            vision.region_attempts[DrawingRegionType.TECHNICAL_REQUIREMENTS],
            2,
        )
        self.assertTrue(
            all(
                attempts == 1
                for region, attempts in vision.region_attempts.items()
                if region
                not in {
                    None,
                    DrawingRegionType.TECHNICAL_REQUIREMENTS,
                    DrawingRegionType.TITLE_BLOCK,
                }
            )
        )
        self.assertEqual(
            vision.region_attempts[DrawingRegionType.TITLE_BLOCK],
            2,
        )
        self.assertEqual(vision.region_attempts[None], 1)
        self.assertEqual(
            vision.region_attempts.get(DrawingRegionType.UNKNOWN, 0),
            0,
        )
        assert result.drawing_ir is not None
        page_plan = result.drawing_ir.pages[0]
        crop_by_purpose = {item.purpose: item for item in page_plan.crops}
        self.assertEqual(
            crop_by_purpose[DrawingRegionType.TECHNICAL_REQUIREMENTS].processing_status.value,
            "processed",
        )
        self.assertEqual(
            crop_by_purpose[DrawingRegionType.TECHNICAL_REQUIREMENTS].attempt_count,
            2,
        )
        self.assertTrue(
            all(item.processing_status.value == "processed" for item in page_plan.crops)
        )
        self.assertEqual(page_plan.omission_audit_status.value, "deferred")
        self.assertEqual(page_plan.omission_audit_attempt_count, 0)

    def test_shadow_ir_splits_a_dense_dimension_region_into_overlapping_tiles(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_dense_dimension_png(),
            width=3200,
            height=2400,
        )
        vision = _DenseDimensionLayoutVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-dense-dimension-tiles",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        layout_image = next(
            image
            for image in vision.images
            if image.extraction_mode is DrawingVisionExtractionMode.LAYOUT_SCOUT
        )
        self.assertLessEqual(layout_image.width, 1200)
        self.assertLessEqual(layout_image.height, 900)
        crops = tuple(
            crop
            for crop in result.drawing_ir.pages[0].crops
            if crop.purpose is DrawingRegionType.DIMENSION_CLUSTER
        )
        self.assertGreaterEqual(len(crops), 2)
        self.assertEqual(len(vision.dimension_images), len(crops))
        self.assertTrue(
            all(
                crop.processing_method is DrawingCropProcessingMethod.VISION_TILED
                for crop in crops
            )
        )
        self.assertEqual({crop.tile_count for crop in crops}, {len(crops)})
        self.assertEqual(
            {crop.tile_index for crop in crops},
            set(range(1, len(crops) + 1)),
        )
        ordered = sorted(crops, key=lambda crop: crop.tile_index)
        first_x, _, first_width, _ = ordered[0].normalized_bbox
        second_x, _, _, _ = ordered[1].normalized_bbox
        self.assertLess(second_x, first_x + first_width)

    def test_shadow_ir_splits_annotation_dense_jpeg_region_below_pixel_threshold(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        bbox = (0.05, 0.05, 0.28, 0.28)
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_dense_small_dimension_jpeg(),
            width=3408,
            height=2512,
        )
        vision = _DenseDimensionLayoutVision(bbox)

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-dense-jpeg-region",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        crops = tuple(
            crop
            for crop in result.drawing_ir.pages[0].crops
            if crop.purpose is DrawingRegionType.DIMENSION_CLUSTER
        )
        self.assertGreaterEqual(len(crops), 2)
        self.assertTrue(
            all(
                crop.processing_method is DrawingCropProcessingMethod.VISION_TILED
                for crop in crops
            )
        )

    def test_shadow_ir_reads_one_physical_region_once_when_layout_assigns_two_semantics(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _OverlappingViewAndDimensionLayoutVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-overlapping-layout-semantics",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        regional_images = tuple(
            image for image in vision.images if image.planned_region is not None
        )
        self.assertEqual(len(regional_images), 1)
        self.assertEqual(
            regional_images[0].planned_region,
            DrawingRegionType.DRAWING_VIEW,
        )
        page_plan = result.drawing_ir.pages[0]
        self.assertEqual(len(page_plan.crops), 1)
        self.assertEqual(page_plan.layout_evaluation.read_task_count, 1)
        self.assertEqual(
            page_plan.layout_evaluation.suppressed_duplicate_count,
            1,
        )

    def test_shadow_ir_deduplicates_any_two_types_on_one_physical_region(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _OverlappingMixedLayoutVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-overlapping-mixed-layout",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        regional_images = tuple(
            image for image in vision.images if image.planned_region is not None
        )
        self.assertEqual(len(regional_images), 1)
        self.assertEqual(
            regional_images[0].planned_region,
            DrawingRegionType.UNKNOWN,
        )
        page_plan = result.drawing_ir.pages[0]
        crop = page_plan.crops[0]
        self.assertEqual(
            set(crop.source_region_ids),
            {
                region.id
                for region in page_plan.regions
                if region.label in {
                    "part identity block",
                    "technical requirements",
                }
            },
        )
        restored_crop = drawing_ir_from_payload(
            drawing_ir_payload(result.drawing_ir)
        ).pages[0].crops[0]
        self.assertEqual(
            restored_crop.source_region_ids,
            crop.source_region_ids,
        )
        self.assertEqual(page_plan.layout_evaluation.status.value, "passed")
        self.assertEqual(page_plan.layout_evaluation.read_task_count, 1)
        self.assertEqual(
            page_plan.layout_evaluation.suppressed_duplicate_count,
            1,
        )
        self.assertNotIn(
            "layout_duplicate_read_tasks",
            page_plan.layout_evaluation.reason_codes,
        )

    def test_shadow_layout_keeps_document_control_but_recovers_identity_fields(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_SemanticRoleGuardVision(),
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-layout-semantic-guard",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        page_plan = result.drawing_ir.pages[0]
        approval = next(
            region
            for region in page_plan.regions
            if region.label == "approval and release stamp"
        )
        identity = next(
            region
            for region in page_plan.regions
            if region.label == "material and weight"
        )
        machining_view = next(
            region
            for region in page_plan.regions
            if region.label == "quick release machining view"
        )
        self.assertIs(
            approval.semantic_role,
            DrawingLayoutSemanticRole.DOCUMENT_CONTROL,
        )
        self.assertIs(
            identity.semantic_role,
            DrawingLayoutSemanticRole.MANUFACTURING,
        )
        self.assertIs(
            machining_view.semantic_role,
            DrawingLayoutSemanticRole.MANUFACTURING,
        )
        self.assertFalse(
            any(crop.region_id == approval.id for crop in page_plan.crops)
        )
        self.assertTrue(
            any(crop.region_id == identity.id for crop in page_plan.crops)
        )

    def test_shadow_layout_sends_a_mixed_identity_block_to_local_extraction(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _MixedSemanticRoleRepairVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-mixed-layout-role-local-extraction",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        page_plan = result.drawing_ir.pages[0]
        self.assertEqual(page_plan.layout_repair_attempt_count, 0)
        self.assertEqual(
            page_plan.layout_evaluation.status.value,
            "passed",
        )
        self.assertEqual(
            page_plan.layout_evaluation.semantic_role_conflict_count,
            0,
        )
        self.assertNotIn(
            "layout_semantic_role_conflicts",
            page_plan.layout_evaluation.reason_codes,
        )
        self.assertIn("drawing_m1_layout_passed", page_plan.issue_codes)
        self.assertNotIn("drawing_m1_layout_needs_review", page_plan.issue_codes)
        material = next(
            observation
            for observation in result.drawing_ir.observations
            if observation.kind is DrawingFactKind.MATERIAL
        )
        assert material.region_id is not None
        mixed = next(
            region
            for region in page_plan.regions
            if region.id == material.region_id
        )
        self.assertIs(
            mixed.semantic_role,
            DrawingLayoutSemanticRole.MANUFACTURING,
        )
        self.assertIs(
            mixed.initial_semantic_role,
            DrawingLayoutSemanticRole.UNKNOWN,
        )
        self.assertIs(
            mixed.classification_source,
            DrawingRegionClassificationSource.LOCAL_REREAD,
        )
        self.assertIn(material.evidence_ref, mixed.classification_evidence_refs)
        self.assertTrue(
            any(crop.region_id == mixed.id for crop in page_plan.crops)
        )
        self.assertTrue(
            any(
                image.planned_region is DrawingRegionType.UNKNOWN
                for image in vision.images
            )
        )
        self.assertEqual(
            sum(
                image.extraction_mode
                in {
                    DrawingVisionExtractionMode.LAYOUT_SCOUT,
                    DrawingVisionExtractionMode.LAYOUT_REPAIR,
                }
                for image in vision.images
            ),
            1,
        )
        restored = drawing_ir_from_payload(
            drawing_ir_payload(result.drawing_ir)
        )
        restored_region = next(
            region
            for region in restored.pages[0].regions
            if region.id == mixed.id
        )
        self.assertIs(
            restored_region.initial_semantic_role,
            DrawingLayoutSemanticRole.UNKNOWN,
        )

    def test_shadow_local_read_relabels_a_confident_but_wrong_coarse_region(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _MisclassifiedNamedRegionVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-local-reclassification",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        page_plan = result.drawing_ir.pages[0]
        note = next(
            observation
            for observation in result.drawing_ir.observations
            if observation.kind is DrawingFactKind.TECHNICAL_NOTE
        )
        assert note.region_id is not None
        region = next(
            item for item in page_plan.regions if item.id == note.region_id
        )
        self.assertIs(
            region.region_type,
            DrawingRegionType.TECHNICAL_REQUIREMENTS,
        )
        self.assertIs(region.initial_region_type, DrawingRegionType.TITLE_BLOCK)
        self.assertIs(
            region.classification_source,
            DrawingRegionClassificationSource.LOCAL_REREAD,
        )
        self.assertIn(note.evidence_ref, region.classification_evidence_refs)
        self.assertEqual(page_plan.layout_repair_attempt_count, 0)
        self.assertEqual(
            sum(
                image.extraction_mode
                in {
                    DrawingVisionExtractionMode.LAYOUT_SCOUT,
                    DrawingVisionExtractionMode.LAYOUT_REPAIR,
                }
                for image in vision.images
            ),
            1,
        )

    def test_shadow_local_read_does_not_relabel_from_weak_region_evidence(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _MisclassifiedNamedRegionVision(region_confidence=0.60)

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-weak-local-reclassification",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        page_plan = result.drawing_ir.pages[0]
        note = next(
            observation
            for observation in result.drawing_ir.observations
            if observation.kind is DrawingFactKind.TECHNICAL_NOTE
        )
        self.assertIsNotNone(note.region_id)
        self.assertEqual(note.region_id, page_plan.regions[0].id)
        region = page_plan.regions[0]
        self.assertIs(region.region_type, DrawingRegionType.TITLE_BLOCK)
        self.assertIsNone(region.initial_region_type)
        self.assertIs(
            region.classification_source,
            DrawingRegionClassificationSource.INITIAL_LAYOUT,
        )

    def test_shadow_ir_keeps_a_nested_local_dimension_cluster_separate(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _NestedDimensionLayoutVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-nested-dimension-cluster",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        self.assertEqual(
            {
                image.planned_region
                for image in vision.images
                if image.planned_region is not None
            },
            {
                DrawingRegionType.DRAWING_VIEW,
                DrawingRegionType.DIMENSION_CLUSTER,
            },
        )
        self.assertEqual(len(result.drawing_ir.pages[0].crops), 2)

    def test_shadow_ir_keeps_partial_report_when_critical_recheck_budget_is_exhausted(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _BudgetExhaustionDuringCriticalRecheckVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-critical-recheck-budget",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        self.assertGreaterEqual(len(vision.images), 10)
        materials = tuple(
            observation
            for observation in result.drawing_ir.observations
            if observation.kind is DrawingFactKind.MATERIAL
        )
        self.assertTrue(materials)
        self.assertTrue(
            all(material.technical_status != "verified" for material in materials)
        )
        self.assertIn(
            "visual_recheck_failed",
            result.drawing_ir.pages[0].issue_codes,
        )

    def test_m2_reads_every_m1_region_when_the_task_budget_is_sufficient(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _ManyRegionalLayoutVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-primary-region-call-cap",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        self.assertEqual(vision.regional_calls, 14)
        deferred = tuple(
            crop
            for crop in result.drawing_ir.pages[0].crops
            if crop.processing_status.value == "deferred"
        )
        self.assertEqual(deferred, ())
        self.assertNotIn(
            "drawing_primary_extraction_budget_reserved",
            result.drawing_ir.pages[0].issue_codes,
        )
        self.assertEqual(
            result.drawing_ir.pages[0].omission_audit_status.value,
            "deferred",
        )

    def test_shadow_ir_reserves_only_critical_recheck_budget_after_retries(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _RetryingManyRegionalLayoutVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-tail-budget-after-retries",
            completed_at=NOW,
        )

        assert result.drawing_ir is not None
        self.assertEqual(vision.layout_attempts, 3)
        self.assertEqual(vision.regional_calls, 16)
        self.assertEqual(vision.audit_calls, 0)
        self.assertEqual(
            result.drawing_ir.pages[0].omission_audit_status.value,
            "deferred",
        )

    def test_planned_title_crop_prefers_its_scope_but_allows_local_reclassification(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=100,
            height=100,
            planned_region=DrawingRegionType.TITLE_BLOCK,
        )

        payload = _request_payload(
            DrawingVisionConfig(
                api_key="test-key",
                base_url="https://vision.example/v1",
                model_id="vision-v1",
            ),
            page,
        )

        self.assertEqual(payload["max_completion_tokens"], 1_800)
        messages = payload["messages"]
        assert isinstance(messages, list)
        prompt = messages[1]["content"][1]["text"]
        self.assertIn(
            "Primary fields for the proposed crop type: declared_unit, drawing_number, "
            "material, part_name, revision, weight.",
            prompt,
        )
        self.assertIn("The planned crop type is only a coarse-scan hypothesis", prompt)
        self.assertIn(
            "region_confidence is confidence that the local crop belongs to region_type",
            prompt,
        )
        self.assertIn(
            "A candidate outside these primary fields is allowed only when its "
            "explicit region_type identifies the different visible region",
            prompt,
        )
        self.assertIn("unknown_field is invalid", prompt)
        self.assertNotIn("feature_type", prompt)
        self.assertNotIn("binding_confidence", prompt)
        self.assertNotIn("binding_evidence_bbox", prompt)

    def test_unknown_crop_requests_evidence_bounded_region_classification(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=100,
            height=100,
            planned_region=DrawingRegionType.UNKNOWN,
        )

        payload = _request_payload(
            DrawingVisionConfig(
                api_key="test-key",
                base_url="https://vision.example/v1",
                model_id="vision-v1",
            ),
            page,
        )

        self.assertEqual(payload["max_completion_tokens"], 2_400)
        messages = payload["messages"]
        assert isinstance(messages, list)
        prompt = messages[1]["content"][1]["text"]
        self.assertIn("Classify each candidate's region_type", prompt)
        self.assertIn("only when the visible content and layout support", prompt)
        self.assertIn("otherwise keep it unknown", prompt)

    def test_layout_repair_requests_one_complete_map_and_keeps_identity_manufacturing(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=100,
            height=100,
            extraction_mode=DrawingVisionExtractionMode.LAYOUT_REPAIR,
            layout_repair_region_summaries=(
                "drawing_view|manufacturing|main-view|0.02,0.02,0.70,0.70",
            ),
            layout_repair_reason_codes=("layout_coverage_below_threshold",),
        )

        payload = _request_payload(
            DrawingVisionConfig(
                api_key="test-key",
                base_url="https://vision.example/v1",
                model_id="vision-v1",
                api_profile=DrawingVisionApiProfile.KIMI_K2,
            ),
            page,
        )

        self.assertEqual(
            payload["prompt_cache_key"],
            f"drawing-layout-layout_repair:{'a' * 64}",
        )
        messages = payload["messages"]
        assert isinstance(messages, list)
        prompt = messages[1]["content"][1]["text"]
        self.assertIn("single allowed repair pass", prompt)
        self.assertIn("complete replacement page map, not a patch", prompt)
        self.assertIn(
            "drawing number, part name, material, weight and revision are "
            "manufacturing regions",
            prompt,
        )
        self.assertIn("layout_coverage_below_threshold", prompt)

    def test_m1_layout_scout_is_map_only_and_keeps_a_small_output_budget(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=100,
            height=100,
            extraction_mode=DrawingVisionExtractionMode.LAYOUT_SCOUT,
        )

        payload = _request_payload(
            DrawingVisionConfig(
                api_key="test-key",
                base_url="https://vision.example/v1",
                model_id="vision-v1",
                api_profile=DrawingVisionApiProfile.KIMI_K2,
            ),
            page,
        )

        self.assertEqual(payload["max_completion_tokens"], 1_200)
        messages = payload["messages"]
        assert isinstance(messages, list)
        prompt = messages[1]["content"][1]["text"]
        self.assertIn("Build only a coarse page map", prompt)
        self.assertIn("candidates=[]", prompt)
        self.assertIn("Do not read or transcribe dimensions", prompt)
        self.assertNotIn("normal fact contract", prompt)
        self.assertEqual(
            sha256(prompt.encode()).hexdigest(),
            "ab6f9fb679cb21de0c08876235f8ced32d121339ea5748612998b5082eb7bd80",
        )

    def test_shadow_ir_changes_the_image_before_retrying_a_provider_failure(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _RetryWithChangedImageVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-adaptive-region-retry",
            completed_at=NOW,
        )

        self.assertEqual(len(vision.technical_images), 2)
        first, second = vision.technical_images
        self.assertEqual(first.source_region, second.source_region)
        self.assertLess(second.width * second.height, first.width * first.height)
        assert result.drawing_ir is not None
        crop = next(
            item
            for item in result.drawing_ir.pages[0].crops
            if item.purpose is DrawingRegionType.TECHNICAL_REQUIREMENTS
        )
        self.assertEqual(crop.attempt_count, 2)
        self.assertEqual(crop.retry_strategy, "downscaled_after_provider_failure")
        self.assertIsNotNone(crop.elapsed_ms)
        assert crop.elapsed_ms is not None
        self.assertGreaterEqual(crop.elapsed_ms, 0)

    def test_shadow_ir_changes_the_layout_image_before_retrying(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _RetryLayoutWithChangedImageVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-adaptive-layout-retry",
            completed_at=NOW,
        )

        self.assertEqual(len(vision.layout_images), 2)
        first, second = vision.layout_images
        self.assertLess(second.width * second.height, first.width * first.height)
        assert result.drawing_ir is not None
        self.assertEqual(result.drawing_ir.pages[0].layout_attempt_count, 2)

    def test_shadow_ir_visually_verifies_partial_text_regions_but_reuses_complete_table(
        self,
    ) -> None:
        facts = (
            PackageDrawingFact(
                kind=DrawingFactKind.DRAWING_NUMBER,
                value="LJ0124",
                confidence=0.98,
                technical_status=DrawingTechnicalStatus.VERIFIED,
                evidence=(
                    _text_evidence(
                        "Drawing No: LJ0124",
                        (0.72, 0.82, 0.12, 0.03),
                        kind=DrawingEvidenceKind.PDF_TEXT,
                        line=1,
                    ),
                ),
            ),
            PackageDrawingFact(
                kind=DrawingFactKind.MATERIAL,
                value="HPb59-1",
                confidence=0.98,
                technical_status=DrawingTechnicalStatus.VERIFIED,
                evidence=(
                    _text_evidence(
                        "Material: HPb59-1",
                        (0.72, 0.87, 0.12, 0.03),
                        kind=DrawingEvidenceKind.PDF_TEXT,
                        line=2,
                    ),
                ),
            ),
            PackageDrawingFact(
                kind=DrawingFactKind.TECHNICAL_NOTE,
                value="去毛刺",
                confidence=0.92,
                technical_status=DrawingTechnicalStatus.UNCERTAIN,
                evidence=(
                    _text_evidence(
                        "去毛刺",
                        (0.12, 0.83, 0.09, 0.03),
                        kind=DrawingEvidenceKind.OCR_TEXT,
                        line=3,
                    ),
                ),
            ),
            PackageDrawingFact(
                kind=DrawingFactKind.SURFACE_TREATMENT,
                value="白镍 3–10 μm",
                confidence=0.92,
                technical_status=DrawingTechnicalStatus.UNCERTAIN,
                evidence=(
                    _text_evidence(
                        "白镍 3–10 μm",
                        (0.12, 0.88, 0.14, 0.03),
                        kind=DrawingEvidenceKind.OCR_TEXT,
                        line=5,
                    ),
                ),
            ),
            PackageDrawingFact(
                kind=DrawingFactKind.GENERAL_TOLERANCE,
                value="未注尺寸公差 ±0.1",
                confidence=0.98,
                technical_status=DrawingTechnicalStatus.VERIFIED,
                evidence=(
                    _text_evidence(
                        "未注尺寸公差 ±0.1",
                        (0.08, 0.08, 0.15, 0.03),
                        kind=DrawingEvidenceKind.PDF_TEXT,
                        line=4,
                    ),
                ),
            ),
        )
        baseline = replace(_report_with_thread_facts(), facts=facts, issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _RegionRoutingVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-region-routing",
            completed_at=NOW,
        )

        self.assertIn(
            DrawingRegionType.DIMENSION_CLUSTER,
            vision.regional_calls,
        )
        self.assertTrue(
            {
                DrawingRegionType.TITLE_BLOCK,
                DrawingRegionType.TECHNICAL_REQUIREMENTS,
                DrawingRegionType.DIMENSION_CLUSTER,
            }.issubset(vision.regional_calls)
        )
        self.assertNotIn(
            DrawingRegionType.GENERAL_TOLERANCE,
            vision.regional_calls,
        )
        assert result.drawing_ir is not None
        crops = {
            crop.purpose: crop
            for crop in result.drawing_ir.pages[0].crops
        }
        self.assertEqual(
            crops[DrawingRegionType.TITLE_BLOCK].processing_method,
            DrawingCropProcessingMethod.VISION,
        )
        self.assertEqual(
            crops[DrawingRegionType.TECHNICAL_REQUIREMENTS].processing_method,
            DrawingCropProcessingMethod.VISION,
        )
        self.assertEqual(
            crops[DrawingRegionType.GENERAL_TOLERANCE].processing_method,
            DrawingCropProcessingMethod.PDF_TEXT,
        )
        self.assertEqual(
            crops[DrawingRegionType.DIMENSION_CLUSTER].processing_method,
            DrawingCropProcessingMethod.VISION,
        )
        self.assertEqual(
            crops[DrawingRegionType.TITLE_BLOCK].candidate_count,
            0,
        )
        self.assertEqual(
            crops[DrawingRegionType.TECHNICAL_REQUIREMENTS].candidate_count,
            0,
        )

    def test_shadow_ir_escalates_an_incomplete_technical_text_region_to_vision(
        self,
    ) -> None:
        baseline = replace(
            _report_with_thread_facts(),
            facts=(
                PackageDrawingFact(
                    kind=DrawingFactKind.TECHNICAL_NOTE,
                    value="去毛刺",
                    confidence=0.94,
                    technical_status=DrawingTechnicalStatus.UNCERTAIN,
                    evidence=(
                        _text_evidence(
                            "去毛刺",
                            (0.12, 0.83, 0.09, 0.03),
                            kind=DrawingEvidenceKind.OCR_TEXT,
                            line=3,
                        ),
                    ),
                ),
            ),
            issues=(),
        )
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _RegionRoutingVision()

        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-incomplete-local-text",
            completed_at=NOW,
        )

        self.assertIn(
            DrawingRegionType.TECHNICAL_REQUIREMENTS,
            vision.regional_calls,
        )
        assert result.drawing_ir is not None
        technical = next(
            crop
            for crop in result.drawing_ir.pages[0].crops
            if crop.purpose is DrawingRegionType.TECHNICAL_REQUIREMENTS
        )
        self.assertEqual(
            technical.processing_method,
            DrawingCropProcessingMethod.VISION,
        )

    def test_shadow_ir_exposes_a_persistently_failed_crop_and_continues(
        self,
    ) -> None:
        baseline = replace(_report_with_thread_facts(), facts=(), issues=())
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        vision = _FailTechnicalRegionVision()
        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-region-failed",
            completed_at=NOW,
        )

        self.assertEqual(vision.technical_attempts, 2)
        assert result.drawing_ir is not None
        page_plan = result.drawing_ir.pages[0]
        crop_by_purpose = {item.purpose: item for item in page_plan.crops}
        failed = crop_by_purpose[DrawingRegionType.TECHNICAL_REQUIREMENTS]
        self.assertEqual(failed.processing_status.value, "failed")
        self.assertEqual(failed.attempt_count, 2)
        self.assertEqual(failed.candidate_count, 0)
        self.assertTrue(failed.failure_code)
        self.assertEqual(page_plan.omission_audit_status.value, "deferred")
        self.assertTrue(
            any(
                item.kind is DrawingFactKind.PART_NAME
                and item.value == "内套"
                for item in result.drawing_ir.observations
            )
        )
        region_uncertainty = next(
            item
            for item in result.drawing_ir.uncertainties
            if item.code == "region_extraction_failed"
        )
        self.assertEqual(region_uncertainty.region_ids, (failed.region_id,))
        self.assertTrue(region_uncertainty.evidence_refs)
        self.assertTrue(region_uncertainty.retryable)

    def test_unreadable_page_is_blocked_before_the_vision_provider(self) -> None:
        baseline = _report_with_thread_facts()
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(blank=True),
            width=1400,
            height=900,
        )
        vision = _StaticVision()
        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.ACTIVE,
        ).process(
            _task(),
            report_id="report-unreadable",
            completed_at=NOW,
        )

        self.assertEqual(vision.calls, 0)
        self.assertTrue(any(issue.code == "drawing_page_unreadable" for issue in result.issues))
        self.assertIsNotNone(result.drawing_ir)

    def test_shadow_mode_records_unreadable_quality_without_changing_legacy_flow(
        self,
    ) -> None:
        baseline = _report_with_thread_facts()
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(blank=True),
            width=1400,
            height=900,
        )
        vision = _StaticVision()
        result = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=vision,
            ir_mode=DrawingIrMode.SHADOW,
        ).process(
            _task(),
            report_id="report-shadow-unreadable",
            completed_at=NOW,
        )

        self.assertEqual(vision.calls, 0)
        self.assertFalse(any(issue.code == "drawing_page_unreadable" for issue in result.issues))
        assert result.drawing_ir is not None
        self.assertEqual(
            result.drawing_ir.pages[0].quality.status.value,
            "unreadable",
        )
        self.assertTrue(
            all(
                crop.processing_status.value == "unreadable"
                for crop in result.drawing_ir.pages[0].crops
            )
        )
        self.assertEqual(
            result.drawing_ir.pages[0].omission_audit_status.value,
            "unreadable",
        )

    def test_active_mode_fails_closed_while_shadow_mode_keeps_legacy_report(
        self,
    ) -> None:
        baseline = _report_with_thread_facts()
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        shadow = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_StaticVision(),
            ir_mode=DrawingIrMode.SHADOW,
            ir_pipeline=_BrokenIrPipeline(),  # type: ignore[arg-type]
        )
        active = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_StaticVision(),
            ir_mode=DrawingIrMode.ACTIVE,
            ir_pipeline=_BrokenIrPipeline(),  # type: ignore[arg-type]
        )

        self.assertIsNone(
            shadow.process(
                _task(),
                report_id="report-shadow-failure",
                completed_at=NOW,
            ).drawing_ir
        )
        with self.assertRaises(RuntimeError):
            active.process(
                _task(),
                report_id="report-active-failure",
                completed_at=NOW,
            )

    def test_legacy_mode_skips_ir_generation(self) -> None:
        baseline = _report_with_thread_facts()
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1400,
            height=900,
        )
        processor = EvidenceVerifiedDrawingPackageProcessor(
            deterministic=_StaticProcessor(baseline),
            renderer=_StaticRenderer(page),
            vision=_StaticVision(),
            ir_mode=DrawingIrMode.LEGACY,
        )

        result = processor.process(
            _task(),
            report_id="report-legacy",
            completed_at=NOW,
        )

        self.assertIsNone(result.drawing_ir)


if __name__ == "__main__":
    unittest.main()
