from __future__ import annotations

import json
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from io import BytesIO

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
    DrawingFeatureType,
    DrawingIrMode,
    DrawingRegionType,
    drawing_ir_from_payload,
    drawing_ir_payload,
)
from factory_rfq.drawing.ir_pipeline import DrawingIrPipeline
from factory_rfq.drawing.model import (
    DrawingEvidence,
    DrawingEvidenceKind,
    DrawingFactKind,
)
from factory_rfq.drawing.observations import build_drawing_observations
from factory_rfq.drawing.page_planning import plan_drawing_page
from factory_rfq.drawing.vision import (
    DrawingVisionCandidate,
    DrawingVisionCompletion,
    EvidenceVerifiedDrawingPackageProcessor,
    RenderedDrawingPage,
    _completion,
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
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        del image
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
                ),
            ),
        )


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
                                            "feature_type": "thread",
                                            "feature_label": "中心内螺纹",
                                            "binding_confidence": 0.84,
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
        self.assertEqual(candidate.feature_type, DrawingFeatureType.THREAD)
        self.assertEqual(candidate.feature_label, "中心内螺纹")
        self.assertEqual(candidate.binding_confidence, 0.84)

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
            item for item in graph.features if item.feature_type is DrawingFeatureType.THREAD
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
        self.assertEqual(restored_ir.schema_version, "drawing-ir.v1")
        self.assertEqual(restored_ir.mode, DrawingIrMode.SHADOW)
        self.assertEqual(len(restored_ir.observations), 3)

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
        bound = next(
            item
            for item in result.drawing_ir.bindings
            if next(
                observation
                for observation in result.drawing_ir.observations
                if observation.id == item.observation_id
            ).subject_hint
            == "中心内螺纹"
        )
        self.assertEqual(bound.confidence, 0.86)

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
