from __future__ import annotations

import json
import unittest
from dataclasses import replace
from io import BytesIO

from PIL import Image, ImageDraw

from factory_rfq.drawing.feature_graph import (
    build_feature_graph,
    evaluate_feature_bindings,
)
from factory_rfq.drawing.ir import (
    DrawingBindingEvaluationStatus,
    DrawingBindingStatus,
    DrawingCropProcessingStatus,
    DrawingExtractionHint,
    DrawingFeatureBindingHint,
    DrawingFeatureType,
    DrawingObservation,
    DrawingObservationRegionOutcome,
    DrawingObservationRegionStatus,
    DrawingObservationSource,
    DrawingRegionType,
    DrawingRelationType,
)
from factory_rfq.drawing.model import DrawingFactKind
from factory_rfq.drawing.page_planning import plan_drawing_page
from factory_rfq.drawing.semantic_graph import build_semantic_graph
from factory_rfq.drawing.vision import (
    DrawingM3BindingCompletion,
    DrawingM3BindingRequest,
    DrawingM3ObservationSummary,
    DrawingM3ViewSummary,
    DrawingOmissionRegion,
    DrawingVisionApiProfile,
    DrawingVisionCandidate,
    DrawingVisionCompletion,
    DrawingVisionConfig,
    DrawingVisionExtractionMode,
    DrawingVisionFeatureBinding,
    DrawingVisionProviderError,
    DrawingVisionSemanticRole,
    OpenAICompatibleDrawingVisionModel,
    RenderedDrawingPage,
    VisionHttpRequest,
    VisionHttpResponse,
    _m3_omission_target_contract_invalid,
    _process_m3_page_omission_audit,
    _require_m3_manufacturing_handoff,
    run_m3_feature_binding,
)


def _png() -> bytes:
    output = BytesIO()
    image = Image.new("RGB", (1200, 800), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((40, 40, 1160, 760), outline="black", width=3)
    for x in range(120, 1120, 160):
        draw.line((x, 80, x, 720), fill="black", width=2)
    for y in range(120, 700, 120):
        draw.line((80, y, 1120, y), fill="black", width=2)
    image.save(output, format="PNG")
    return output.getvalue()


def _observation(
    *,
    observation_id: str = "observation-bore",
    value: str = "Ø12.7 0/-0.1",
) -> DrawingObservation:
    return DrawingObservation(
        id=observation_id,
        kind=DrawingFactKind.DIMENSIONAL_TOLERANCE,
        value=value,
        attachment_id="attachment-1",
        page=1,
        evidence_ref=f"drawing:{'a' * 64}:page:1:region:0.3,0.4,0.1,0.04",
        evidence_text=value,
        normalized_bbox=(0.3, 0.4, 0.1, 0.04),
        source=DrawingObservationSource.VISION,
        source_confidence=0.97,
        technical_status="verified",
        region_id="region-dimensions",
        region_type=DrawingRegionType.DIMENSION_CLUSTER,
    )


def _ambiguous_view_plan(page: RenderedDrawingPage):
    plan = plan_drawing_page(page)
    first_view = next(
        region
        for region in plan.regions
        if region.region_type is DrawingRegionType.DRAWING_VIEW
    )
    second_view = replace(
        first_view,
        id="region-overlapping-view",
        label="重叠视图",
        normalized_bbox=(0.1, 0.1, 0.7, 0.7),
    )
    return replace(plan, regions=(*plan.regions, second_view))


def _geometry_hint(observation: DrawingObservation) -> DrawingExtractionHint:
    assert observation.normalized_bbox is not None
    return DrawingExtractionHint(
        attachment_id=observation.attachment_id,
        page=observation.page,
        kind=observation.kind,
        value=observation.value,
        normalized_bbox=observation.normalized_bbox,
        region_id=observation.region_id,
        region_type=observation.region_type,
        feature_type=DrawingFeatureType.BORE,
        feature_label="中心孔",
        feature_bbox=observation.normalized_bbox,
        binding_confidence=0.93,
        binding_basis="extension_lines",
        binding_evidence_bbox=observation.normalized_bbox,
    )


class DrawingM3BindingTests(unittest.TestCase):
    def test_m3_final_omission_audit_uses_low_resolution_page_and_finishes(
        self,
    ) -> None:
        image = Image.new("RGB", (2400, 1600), "white")
        draw = ImageDraw.Draw(image)
        for x in range(120, 2280, 180):
            draw.line((x, 100, x, 1500), fill="black", width=3)
        for y in range(120, 1480, 140):
            draw.line((80, y, 2320, y), fill="black", width=3)
        output = BytesIO()
        image.save(output, format="PNG")
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=output.getvalue(),
            width=2400,
            height=1600,
        )
        model = _EmptyOmissionAuditVision()

        _, _, _, hints, plan = _process_m3_page_omission_audit(
            page=page,
            plan=plan_drawing_page(page),
            vision=model,
            facts=[],
            issues=[],
            agreed_fields=set(),
            heartbeat=None,
        )

        self.assertEqual(hints, ())
        self.assertEqual(
            plan.omission_audit_status,
            DrawingCropProcessingStatus.EMPTY,
        )
        self.assertEqual(len(model.pages), 1)
        self.assertEqual(
            model.pages[0].extraction_mode,
            DrawingVisionExtractionMode.FACT_OMISSION_AUDIT,
        )
        self.assertLessEqual(model.pages[0].width, 1200)
        self.assertLessEqual(model.pages[0].height, 900)

    def test_m3_final_omission_audit_rereads_only_reported_local_region(
        self,
    ) -> None:
        image = Image.new("RGB", (2400, 1600), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((100, 100, 2300, 1500), outline="black", width=4)
        draw.text((1000, 760), "C0.5", fill="black")
        output = BytesIO()
        image.save(output, format="PNG")
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=output.getvalue(),
            width=2400,
            height=1600,
        )
        model = _OneOmissionAuditVision()

        facts, _, _, hints, plan = _process_m3_page_omission_audit(
            page=page,
            plan=plan_drawing_page(page),
            vision=model,
            facts=[],
            issues=[],
            agreed_fields=set(),
            heartbeat=None,
        )

        self.assertEqual(
            [item.extraction_mode for item in model.pages],
            [
                DrawingVisionExtractionMode.FACT_OMISSION_AUDIT,
                DrawingVisionExtractionMode.OMISSION_REGION_EXTRACTION,
            ],
        )
        self.assertEqual(len(facts), 1)
        self.assertEqual(len(hints), 1)
        self.assertEqual(
            plan.omission_audit_status,
            DrawingCropProcessingStatus.PROCESSED,
        )

    def test_m3_final_omission_audit_closes_false_positive_after_empty_reread(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1200,
            height=800,
        )
        model = _EmptyTargetOmissionAuditVision()

        _, _, _, hints, plan = _process_m3_page_omission_audit(
            page=page,
            plan=plan_drawing_page(page),
            vision=model,
            facts=[],
            issues=[],
            agreed_fields=set(),
            heartbeat=None,
        )

        self.assertEqual(hints, ())
        self.assertEqual(
            plan.omission_audit_status,
            DrawingCropProcessingStatus.EMPTY,
        )
        self.assertIsNone(plan.omission_audit_failure_code)
        self.assertEqual(plan.omission_audit_candidate_count, 1)
        self.assertEqual(len(model.pages), 2)

    def test_m3_final_omission_audit_blocks_invalid_local_response(self) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1200,
            height=800,
        )
        model = _RejectedTargetOmissionAuditVision()

        _, _, _, hints, plan = _process_m3_page_omission_audit(
            page=page,
            plan=plan_drawing_page(page),
            vision=model,
            facts=[],
            issues=[],
            agreed_fields=set(),
            heartbeat=None,
        )

        self.assertEqual(hints, ())
        self.assertEqual(
            plan.omission_audit_status,
            DrawingCropProcessingStatus.FAILED,
        )
        self.assertEqual(
            plan.omission_audit_failure_code,
            "m3_omission_target_contract_invalid",
        )
        self.assertEqual(len(model.pages), 2)

    def test_m3_omission_target_contract_rejects_every_unexpected_output(self) -> None:
        valid = DrawingVisionCompletion(model_id="vision-v1", candidates=())
        invalid_completions = (
            replace(valid, rejected_candidate_count=1),
            replace(valid, rejected_instruction_region_count=1),
            replace(valid, rejected_omission_region_count=1),
            replace(valid, omission_regions_overflow=True),
            replace(
                valid,
                omission_regions=(
                    DrawingOmissionRegion(
                        normalized_bbox=(0.1, 0.1, 0.2, 0.2),
                        confidence=0.9,
                        semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                    ),
                ),
            ),
        )

        self.assertFalse(_m3_omission_target_contract_invalid(valid))
        for completion in invalid_completions:
            with self.subTest(completion=completion):
                self.assertTrue(
                    _m3_omission_target_contract_invalid(completion)
                )

    def test_m3_final_omission_audit_rejects_more_than_four_suspicious_regions(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1200,
            height=800,
        )
        model = _TooManyOmissionRegionsVision()

        _, _, _, hints, plan = _process_m3_page_omission_audit(
            page=page,
            plan=plan_drawing_page(page),
            vision=model,
            facts=[],
            issues=[],
            agreed_fields=set(),
            heartbeat=None,
        )

        self.assertEqual(hints, ())
        self.assertEqual(
            plan.omission_audit_status,
            DrawingCropProcessingStatus.FAILED,
        )
        self.assertEqual(
            plan.omission_audit_failure_code,
            "m3_omission_audit_contract_invalid",
        )
        self.assertEqual(len(model.pages), 1)

    def test_m3_final_omission_audit_blocks_when_provider_reports_overflow(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1200,
            height=800,
        )
        model = _OverflowOmissionRegionsVision()

        _, _, _, _, plan = _process_m3_page_omission_audit(
            page=page,
            plan=plan_drawing_page(page),
            vision=model,
            facts=[],
            issues=[],
            agreed_fields=set(),
            heartbeat=None,
        )

        self.assertEqual(
            plan.omission_audit_status,
            DrawingCropProcessingStatus.FAILED,
        )
        self.assertEqual(
            plan.omission_audit_failure_code,
            "m3_omission_audit_contract_invalid",
        )

    def test_m3_final_omission_audit_blocks_rejected_region_contract(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1200,
            height=800,
        )
        model = _RejectedOmissionRegionVision()

        _, _, _, _, plan = _process_m3_page_omission_audit(
            page=page,
            plan=plan_drawing_page(page),
            vision=model,
            facts=[],
            issues=[],
            agreed_fields=set(),
            heartbeat=None,
        )

        self.assertEqual(
            plan.omission_audit_status,
            DrawingCropProcessingStatus.FAILED,
        )
        self.assertEqual(
            plan.omission_audit_failure_code,
            "m3_omission_audit_contract_invalid",
        )

    def test_provider_requires_explicit_overflow_flag_for_omission_audit(
        self,
    ) -> None:
        model = OpenAICompatibleDrawingVisionModel(
            config=DrawingVisionConfig(
                api_key="test-key",
                base_url="https://vision.invalid/v1",
                model_id="vision-v1",
                api_profile=DrawingVisionApiProfile.GENERIC,
            ),
            transport=_StaticTransport(
                {
                    "candidates": [],
                    "omission_regions": [],
                    "instruction_regions": [],
                }
            ),
        )
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=_png(),
            width=1200,
            height=800,
            extraction_mode=DrawingVisionExtractionMode.FACT_OMISSION_AUDIT,
        )

        with self.assertRaisesRegex(
            DrawingVisionProviderError,
            "omitted its overflow flag",
        ):
            model.analyze(page)

    def test_evidence_backed_hint_binds_existing_fact_without_mutating_m2(self) -> None:
        observation = _observation()
        hint = DrawingFeatureBindingHint(
            observation_id=observation.id,
            status=DrawingBindingStatus.BOUND,
            confidence=0.91,
            feature_type=DrawingFeatureType.BORE,
            feature_label="右视图中心孔",
            feature_ref="center-bore",
            feature_bbox=(0.3, 0.35, 0.12, 0.12),
            view_region_id="region-right-view",
            binding_basis="extension_lines",
            evidence_bbox=(0.27, 0.31, 0.24, 0.18),
        )

        graph = build_feature_graph(
            (observation,),
            binding_hints=(hint,),
            valid_view_regions={
                "region-right-view": (
                    "attachment-1",
                    1,
                    (0.2, 0.2, 0.4, 0.5),
                ),
            },
        )

        self.assertEqual(len(graph.features), 1)
        self.assertEqual(graph.features[0].feature_type, DrawingFeatureType.BORE)
        self.assertEqual(graph.features[0].label, "右视图中心孔")
        self.assertEqual(graph.bindings[0].status, DrawingBindingStatus.BOUND)
        self.assertEqual(graph.bindings[0].view_region_id, "region-right-view")
        self.assertEqual(
            graph.bindings[0].binding_evidence_bbox,
            (0.27, 0.31, 0.24, 0.18),
        )
        self.assertIsNone(observation.subject_ref)
        self.assertIsNone(observation.feature_label_hint)

    def test_binding_evaluation_distinguishes_terminal_unbound_from_failed_run(
        self,
    ) -> None:
        observation = _observation()
        explicitly_unbound = DrawingFeatureBindingHint(
            observation_id=observation.id,
            status=DrawingBindingStatus.UNBOUND,
            confidence=0.76,
        )
        graph = build_feature_graph(
            (observation,),
            binding_hints=(explicitly_unbound,),
            valid_view_regions={
                "region-right-view": (
                    "attachment-1",
                    1,
                    (0.2, 0.2, 0.4, 0.5),
                ),
            },
        )

        completed = evaluate_feature_bindings(
            graph,
            executed=True,
            issue_codes=(),
            eligible_observation_ids=(observation.id,),
        )
        failed = evaluate_feature_bindings(
            graph,
            executed=True,
            issue_codes=("m3_visual_provider_failed",),
            eligible_observation_ids=(observation.id,),
        )

        self.assertEqual(completed.status, DrawingBindingEvaluationStatus.COMPLETED)
        self.assertEqual(completed.observation_count, 1)
        self.assertEqual(completed.unbound_count, 1)
        self.assertEqual(completed.bound_count, 0)
        self.assertEqual(len(completed.fingerprint), 64)
        self.assertEqual(failed.status, DrawingBindingEvaluationStatus.FAILED)

    def test_m3_adapter_sends_structured_text_without_drawing_image(
        self,
    ) -> None:
        response_payload = {
            "bindings": [
                {
                    "observation_id": "observation-bore",
                    "status": "bound",
                    "feature_type": "bore",
                    "feature_label": "右视图中心孔",
                    "feature_ref": "center-bore",
                    "feature_bbox": [0.3, 0.35, 0.12, 0.12],
                    "view_region_id": "region-right-view",
                    "confidence": 0.91,
                    "binding_basis": "extension_lines",
                    "evidence_bbox": [0.27, 0.31, 0.24, 0.18],
                }
            ],
            "candidates": [],
            "layout_regions": [],
            "omission_regions": [],
            "instruction_regions": [],
        }
        transport = _StaticTransport(response_payload)
        model = OpenAICompatibleDrawingVisionModel(
            config=DrawingVisionConfig(
                api_key="test-key",
                base_url="https://vision.example/v1",
                model_id="vision-v1",
                api_profile=DrawingVisionApiProfile.GENERIC,
            ),
            transport=transport,
        )
        request_data = DrawingM3BindingRequest(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            observations=(
                DrawingM3ObservationSummary(
                    observation_id="observation-bore",
                    kind=DrawingFactKind.DIMENSIONAL_TOLERANCE,
                    value="Ø12.7 0/-0.1",
                    bbox=(0.3, 0.4, 0.1, 0.04),
                    region_id="region-dimensions",
                    candidate_view_ids=("region-right-view",),
                ),
            ),
            views=(
                DrawingM3ViewSummary(
                    region_id="region-right-view",
                    label="右视图",
                    bbox=(0.2, 0.2, 0.4, 0.5),
                ),
            ),
        )

        completion = model.bind(request_data)

        self.assertEqual(len(completion.bindings), 1)
        self.assertEqual(
            completion.bindings[0].observation_id,
            "observation-bore",
        )
        request = json.loads(transport.requests[0].body)
        prompt = request["messages"][1]["content"]
        self.assertIsInstance(prompt, str)
        self.assertIn("observation-bore", prompt)
        self.assertIn("region-right-view", prompt)
        self.assertIn("must not add, delete or rewrite drawing facts", prompt)
        self.assertIn('"observation_id":"observation-bore"', prompt)
        self.assertNotIn('"{\\"observation_id\\"', prompt)
        self.assertNotIn("image_url", json.dumps(request))
        self.assertEqual(request["max_completion_tokens"], 2_000)

    def test_m3_deepseek_profile_uses_bounded_direct_json_request(self) -> None:
        transport = _StaticTransport(
            {
                "bindings": [
                    {
                        "observation_id": "observation-bore",
                        "status": "unbound",
                        "confidence": 0.64,
                    }
                ],
                "candidates": [],
                "layout_regions": [],
                "omission_regions": [],
                "instruction_regions": [],
            },
            model_id="deepseek-v4-pro",
        )
        model = OpenAICompatibleDrawingVisionModel(
            config=DrawingVisionConfig(
                api_key="test-key",
                base_url="https://api.deepseek.com",
                model_id="deepseek-v4-pro",
                api_profile=DrawingVisionApiProfile.DEEPSEEK,
            ),
            transport=transport,
        )
        request_data = DrawingM3BindingRequest(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            observations=(
                DrawingM3ObservationSummary(
                    observation_id="observation-bore",
                    kind=DrawingFactKind.DIMENSIONAL_TOLERANCE,
                    value="Ø12.7 0/-0.1",
                    bbox=(0.3, 0.4, 0.1, 0.04),
                    region_id="region-dimensions",
                    candidate_view_ids=("region-right-view",),
                ),
            ),
            views=(
                DrawingM3ViewSummary(
                    region_id="region-right-view",
                    label="右视图",
                    bbox=(0.2, 0.2, 0.4, 0.5),
                ),
            ),
        )

        model.bind(request_data)

        outbound = json.loads(transport.requests[0].body)
        self.assertEqual(outbound["model"], "deepseek-v4-pro")
        self.assertEqual(outbound["max_tokens"], 2_000)
        self.assertEqual(outbound["response_format"], {"type": "json_object"})
        self.assertEqual(outbound["thinking"], {"type": "disabled"})
        self.assertNotIn("max_completion_tokens", outbound)
        self.assertNotIn("reasoning_effort", outbound)
        self.assertNotIn("temperature", outbound)
        self.assertNotIn("image_url", json.dumps(outbound))
        self.assertEqual(transport.requests[0].timeout_seconds, 25.0)

    def test_m3_runner_sends_each_spatial_fact_once_and_returns_validated_hints(
        self,
    ) -> None:
        observation = _observation()
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=1200,
            height=800,
        )
        plan = _ambiguous_view_plan(page)
        model = _BindingTextModel()

        run = run_m3_feature_binding(
            plans=(plan,),
            observations=(observation,),
            model=model,
            extraction_hints=(_geometry_hint(observation),),
        )

        self.assertEqual(run.issue_codes, ())
        self.assertEqual(len(run.hints), 1)
        self.assertEqual(run.hints[0].observation_id, observation.id)
        self.assertEqual(run.hints[0].status, DrawingBindingStatus.BOUND)
        self.assertNotEqual(
            run.hints[0].feature_ref,
            "model-ref-is-not-authoritative",
        )
        self.assertEqual(len(run.hints[0].feature_ref or ""), 20)
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(
            model.requests[0].observations[0].observation_id,
            observation.id,
        )

    def test_semantic_view_relation_uses_m3_evidence_not_annotation_containment(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=1200,
            height=800,
        )
        plan = plan_drawing_page(page)
        view_region = next(
            region
            for region in plan.regions
            if region.region_type is DrawingRegionType.DRAWING_VIEW
        )
        observation = replace(
            _observation(),
            normalized_bbox=(0.01, 0.01, 0.02, 0.02),
        )
        hint = DrawingFeatureBindingHint(
            observation_id=observation.id,
            status=DrawingBindingStatus.BOUND,
            confidence=0.91,
            feature_type=DrawingFeatureType.BORE,
            feature_label="中心孔",
            feature_ref="center-bore",
            feature_bbox=view_region.normalized_bbox,
            view_region_id=view_region.id,
            binding_basis="extension_lines",
            evidence_bbox=(0.0, 0.0, 1.0, 1.0),
        )
        graph = build_feature_graph(
            (observation,),
            binding_hints=(hint,),
            valid_view_regions={
                view_region.id: (
                    "attachment-1",
                    1,
                    view_region.normalized_bbox,
                ),
            },
        )

        views, relations, _, _ = build_semantic_graph(
            pages=(plan,),
            observations=(observation,),
            feature_graph=graph,
        )

        expected_view = next(view for view in views if view.region_id == view_region.id)
        shown = next(
            relation
            for relation in relations
            if relation.relation_type is DrawingRelationType.SHOWN_IN_VIEW
        )
        self.assertEqual(shown.target_id, expected_view.id)
        self.assertIn("m3_visual_view_binding", shown.reason_codes)

    def test_bound_hint_requires_evidence_covering_annotation_and_owning_view(
        self,
    ) -> None:
        observation = _observation()
        hint = DrawingFeatureBindingHint(
            observation_id=observation.id,
            status=DrawingBindingStatus.BOUND,
            confidence=0.95,
            feature_type=DrawingFeatureType.BORE,
            feature_label="中心孔",
            feature_ref="feature-1",
            feature_bbox=(0.3, 0.3, 0.1, 0.1),
            view_region_id="region-right-view",
            binding_basis="extension_lines",
            evidence_bbox=(0.7, 0.7, 0.1, 0.1),
        )

        graph = build_feature_graph(
            (observation,),
            binding_hints=(hint,),
            valid_view_regions={
                "region-right-view": (
                    "attachment-1",
                    1,
                    (0.2, 0.2, 0.4, 0.5),
                ),
            },
        )

        self.assertEqual(graph.bindings[0].status, DrawingBindingStatus.UNBOUND)
        self.assertIn("independent_binding_evidence_missing", graph.bindings[0].reason_codes)

    def test_feature_identity_is_independent_from_display_label(self) -> None:
        left = _observation(observation_id="observation-1", value="Ø12.7")
        right = _observation(observation_id="observation-2", value="Ø12.9")
        hints = (
            DrawingFeatureBindingHint(
                observation_id=left.id,
                status=DrawingBindingStatus.BOUND,
                confidence=0.93,
                feature_type=DrawingFeatureType.OUTER_CYLINDER,
                feature_label="外圆",
                feature_ref="batch-one-outer",
                feature_bbox=(0.25, 0.25, 0.2, 0.2),
                view_region_id="region-right-view",
                binding_basis="extension_lines",
                evidence_bbox=(0.2, 0.2, 0.4, 0.5),
            ),
            DrawingFeatureBindingHint(
                observation_id=right.id,
                status=DrawingBindingStatus.BOUND,
                confidence=0.92,
                feature_type=DrawingFeatureType.OUTER_CYLINDER,
                feature_label="主体外圆",
                feature_ref="batch-two-outer",
                feature_bbox=(0.25, 0.25, 0.2, 0.2),
                view_region_id="region-right-view",
                binding_basis="extension_lines",
                evidence_bbox=(0.2, 0.2, 0.4, 0.5),
            ),
        )

        graph = build_feature_graph(
            (left, right),
            binding_hints=hints,
            valid_view_regions={
                "region-right-view": (
                    "attachment-1",
                    1,
                    (0.2, 0.2, 0.4, 0.5),
                ),
            },
        )

        self.assertEqual(len(graph.features), 1)
        self.assertEqual(graph.features[0].observation_ids, (left.id, right.id))

    def test_distinct_same_label_features_do_not_merge_by_model_ref(self) -> None:
        left = _observation(observation_id="observation-left", value="Ø5")
        right = replace(
            _observation(observation_id="observation-right", value="Ø5"),
            normalized_bbox=(0.5, 0.4, 0.1, 0.04),
        )
        hints = tuple(
            DrawingFeatureBindingHint(
                observation_id=observation.id,
                status=DrawingBindingStatus.BOUND,
                confidence=0.93,
                feature_type=DrawingFeatureType.BORE,
                feature_label="安装孔",
                feature_ref="hole",
                feature_bbox=feature_bbox,
                view_region_id="region-right-view",
                binding_basis="extension_lines",
                evidence_bbox=evidence_bbox,
            )
            for observation, feature_bbox, evidence_bbox in (
                (
                    left,
                    (0.28, 0.34, 0.12, 0.14),
                    (0.25, 0.3, 0.18, 0.2),
                ),
                (
                    right,
                    (0.48, 0.34, 0.12, 0.14),
                    (0.45, 0.3, 0.18, 0.2),
                ),
            )
        )

        graph = build_feature_graph(
            (left, right),
            binding_hints=hints,
            valid_view_regions={
                "region-right-view": (
                    "attachment-1",
                    1,
                    (0.2, 0.2, 0.5, 0.5),
                ),
            },
        )

        self.assertEqual(len(graph.features), 2)

    def test_m3_caps_ambiguous_text_binding_at_six_calls_per_page(
        self,
    ) -> None:
        observations = tuple(
            _observation(
                observation_id=f"observation-{index:03d}",
                value=f"Ø{index}",
            )
            for index in range(121)
        )
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=1200,
            height=800,
        )
        model = _BindingTextModel()

        run = run_m3_feature_binding(
            plans=(_ambiguous_view_plan(page),),
            observations=observations,
            model=model,
        )

        submitted = [
            item.observation_id
            for request in model.requests
            for item in request.observations
        ]
        self.assertEqual(len(model.requests), 6)
        self.assertEqual(len(submitted), 120)
        self.assertEqual(len(set(submitted)), 120)
        self.assertFalse(any(hasattr(request, "png_bytes") for request in model.requests))
        self.assertEqual(len(run.hints), 121)
        self.assertIn("m3_text_call_budget_exhausted", run.issue_codes)
        self.assertEqual(run.attempt_count, 6)
        self.assertEqual(run.failure_count, 0)
        self.assertEqual(run.deferred_observation_count, 1)

    def test_m3_marks_single_view_without_geometry_ambiguous_without_provider(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=1200,
            height=800,
        )
        observation = replace(
            _observation(),
            feature_type_hint=DrawingFeatureType.BORE,
            feature_label_hint="中心孔",
            binding_confidence_hint=0.93,
            binding_basis_hint="extension_lines",
            binding_evidence_bbox=(0.2, 0.2, 0.4, 0.5),
        )
        model = _BindingTextModel()

        run = run_m3_feature_binding(
            plans=(plan_drawing_page(page),),
            observations=(observation,),
            model=model,
        )

        self.assertEqual(model.requests, [])
        self.assertEqual(run.hints[0].status, DrawingBindingStatus.AMBIGUOUS)
        self.assertIsNone(run.hints[0].feature_type)
        self.assertIsNone(run.hints[0].feature_label)
        self.assertIsNone(run.hints[0].binding_basis)

    def test_m3_binds_clear_geometry_sidecar_without_provider_call(self) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=1200,
            height=800,
        )
        observation = _observation()
        model = _BindingTextModel()

        run = run_m3_feature_binding(
            plans=(plan_drawing_page(page),),
            observations=(observation,),
            model=model,
            extraction_hints=(_geometry_hint(observation),),
        )

        self.assertEqual(model.requests, [])
        self.assertEqual(run.hints[0].status, DrawingBindingStatus.BOUND)
        self.assertEqual(run.hints[0].feature_type, DrawingFeatureType.BORE)
        self.assertIsNotNone(run.hints[0].feature_ref)

    def test_m3_does_not_call_provider_for_single_view_geometry_mismatch(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=1200,
            height=800,
        )
        plan = plan_drawing_page(page)
        view = next(
            region
            for region in plan.regions
            if region.region_type is DrawingRegionType.DRAWING_VIEW
        )
        observation_bbox = (
            view.normalized_bbox[0] + view.normalized_bbox[2] * 0.45,
            view.normalized_bbox[1] + view.normalized_bbox[3] * 0.45,
            min(0.02, view.normalized_bbox[2] * 0.1),
            min(0.02, view.normalized_bbox[3] * 0.1),
        )
        observation = replace(
            _observation(),
            normalized_bbox=observation_bbox,
        )
        feature_bbox = (0.96, 0.96, 0.02, 0.02)
        evidence_bbox = (
            min(observation_bbox[0], feature_bbox[0]),
            min(observation_bbox[1], feature_bbox[1]),
            max(
                observation_bbox[0] + observation_bbox[2],
                feature_bbox[0] + feature_bbox[2],
            )
            - min(observation_bbox[0], feature_bbox[0]),
            max(
                observation_bbox[1] + observation_bbox[3],
                feature_bbox[1] + feature_bbox[3],
            )
            - min(observation_bbox[1], feature_bbox[1]),
        )
        hint = DrawingExtractionHint(
            attachment_id=observation.attachment_id,
            page=observation.page,
            kind=observation.kind,
            value=observation.value,
            normalized_bbox=observation_bbox,
            feature_type=DrawingFeatureType.BORE,
            feature_label="mismatched bore",
            feature_bbox=feature_bbox,
            binding_confidence=0.93,
            binding_basis="extension_lines",
            binding_evidence_bbox=evidence_bbox,
        )
        model = _BindingTextModel()

        run = run_m3_feature_binding(
            plans=(plan,),
            observations=(observation,),
            model=model,
            extraction_hints=(hint,),
        )

        self.assertEqual(model.requests, [])
        self.assertEqual(run.hints[0].status, DrawingBindingStatus.AMBIGUOUS)
        self.assertEqual(run.hints[0].view_region_id, view.id)

    def test_m3_rejects_model_fabricated_geometry_without_m2_sidecar(self) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=1200,
            height=800,
        )
        observation = _observation()

        run = run_m3_feature_binding(
            plans=(_ambiguous_view_plan(page),),
            observations=(observation,),
            model=_FabricatingBindingTextModel(),
        )

        self.assertNotEqual(run.hints[0].status, DrawingBindingStatus.BOUND)
        self.assertIn("m3_binding_evidence_mismatch", run.issue_codes)

    def test_m3_schema_failures_open_the_same_circuit_as_provider_failures(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=1200,
            height=800,
        )
        observations = tuple(
            _observation(
                observation_id=f"observation-schema-{index:03d}",
                value=f"dimension-{index}",
            )
            for index in range(60)
        )
        model = _FabricatingBindingTextModel()

        run = run_m3_feature_binding(
            plans=(_ambiguous_view_plan(page),),
            observations=observations,
            model=model,
        )

        self.assertEqual(len(model.requests), 2)
        self.assertEqual(run.attempt_count, 2)
        self.assertEqual(run.failure_count, 2)
        self.assertEqual(run.deferred_observation_count, 20)
        self.assertIn("m3_text_circuit_open", run.issue_codes)

    def test_m3_ambiguous_result_cannot_replace_observation_evidence_bbox(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=1200,
            height=800,
        )
        observation = _observation()

        run = run_m3_feature_binding(
            plans=(_ambiguous_view_plan(page),),
            observations=(observation,),
            model=_FabricatingAmbiguousBindingTextModel(),
        )

        self.assertEqual(run.hints[0].status, DrawingBindingStatus.AMBIGUOUS)
        self.assertEqual(
            run.hints[0].evidence_bbox,
            observation.normalized_bbox,
        )

    def test_manufacturing_handoff_requires_completed_m3_evaluation(self) -> None:
        incomplete = type(
            "IncompleteDrawingIr",
            (),
            {
                "binding_evaluation": type(
                    "IncompleteEvaluation",
                    (),
                    {"status": DrawingBindingEvaluationStatus.FAILED},
                )()
            },
        )()

        with self.assertRaisesRegex(
            RuntimeError,
            "manufacturing handoff is blocked",
        ):
            _require_m3_manufacturing_handoff(incomplete)  # type: ignore[arg-type]

    def test_geometry_sidecar_can_locate_view_when_annotation_is_outside_view(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=1200,
            height=800,
        )
        plan = plan_drawing_page(page)
        view = next(
            region
            for region in plan.regions
            if region.region_type is DrawingRegionType.DRAWING_VIEW
        )
        observation = replace(
            _observation(),
            normalized_bbox=(0.95, 0.95, 0.03, 0.02),
            region_id=None,
        )
        feature_bbox = view.normalized_bbox
        evidence_bbox = (
            min(feature_bbox[0], observation.normalized_bbox[0]),
            min(feature_bbox[1], observation.normalized_bbox[1]),
            max(
                feature_bbox[0] + feature_bbox[2],
                observation.normalized_bbox[0] + observation.normalized_bbox[2],
            )
            - min(feature_bbox[0], observation.normalized_bbox[0]),
            max(
                feature_bbox[1] + feature_bbox[3],
                observation.normalized_bbox[1] + observation.normalized_bbox[3],
            )
            - min(feature_bbox[1], observation.normalized_bbox[1]),
        )
        hint = DrawingExtractionHint(
            attachment_id=observation.attachment_id,
            page=observation.page,
            kind=observation.kind,
            value=observation.value,
            normalized_bbox=observation.normalized_bbox,
            feature_type=DrawingFeatureType.BORE,
            feature_label="中心孔",
            feature_bbox=feature_bbox,
            binding_confidence=0.93,
            binding_basis="leader",
            binding_evidence_bbox=evidence_bbox,
        )

        run = run_m3_feature_binding(
            plans=(plan,),
            observations=(observation,),
            model=_BindingTextModel(),
            extraction_hints=(hint,),
        )

        self.assertEqual(run.hints[0].status, DrawingBindingStatus.BOUND)
        self.assertEqual(run.hints[0].view_region_id, view.id)

    def test_m3_final_gate_fails_when_fact_or_omission_audit_is_incomplete(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=1200,
            height=800,
        )
        plan = replace(
            plan_drawing_page(page),
            omission_audit_status=DrawingCropProcessingStatus.FAILED,
            omission_audit_failure_code="provider_failed",
        )
        region = plan.regions[0]
        outcome = DrawingObservationRegionOutcome(
            region_id=region.id,
            attachment_id=region.attachment_id,
            page=region.page,
            status=DrawingObservationRegionStatus.NEEDS_REVIEW,
            issue_codes=("crop_failed",),
        )
        observation = _observation()

        run = run_m3_feature_binding(
            plans=(plan,),
            observations=(observation,),
            model=_BindingTextModel(),
            region_outcomes=(outcome,),
            unassigned_observation_ids=(observation.id,),
        )

        self.assertIn("m3_omission_audit_incomplete", run.issue_codes)
        self.assertIn("m3_region_fact_audit_incomplete", run.issue_codes)
        self.assertIn("m3_unassigned_observations", run.issue_codes)

    def test_m3_does_not_drop_low_confidence_m2_facts_from_binding_pass(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=1200,
            height=800,
        )
        high_confidence = _observation(observation_id="observation-high")
        low_confidence = replace(
            _observation(observation_id="observation-low"),
            source_confidence=0.55,
            technical_status="uncertain",
        )
        model = _BindingTextModel()

        run = run_m3_feature_binding(
            plans=(_ambiguous_view_plan(page),),
            observations=(high_confidence, low_confidence),
            model=model,
        )

        submitted = [
            summary.observation_id
            for request in model.requests
            for summary in request.observations
        ]
        self.assertEqual(set(submitted), {high_confidence.id, low_confidence.id})
        self.assertEqual(len(run.hints), 2)

    def test_m3_opens_circuit_after_two_consecutive_provider_failures(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=1200,
            height=800,
        )
        observations = tuple(
            _observation(
                observation_id=f"observation-{index}",
                value=f"脴{index}",
            )
            for index in range(60)
        )
        model = _AlwaysFailBindingTextModel()

        run = run_m3_feature_binding(
            plans=(_ambiguous_view_plan(page),),
            observations=observations,
            model=model,
        )

        self.assertEqual(len(model.requests), 2)
        self.assertEqual(len(run.hints), 60)
        self.assertIn("m3_text_circuit_open", run.issue_codes)
        self.assertEqual(run.attempt_count, 2)
        self.assertEqual(run.failure_count, 2)
        self.assertEqual(run.deferred_observation_count, 20)

    def test_m3_latches_circuit_across_concurrent_wave_boundary(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=1200,
            height=800,
        )
        observations = tuple(
            _observation(
                observation_id=f"observation-sequence-{index:03d}",
                value=f"dimension-{index}",
            )
            for index in range(100)
        )
        model = _SequencedBindingTextModel(
            failing_first_ids={
                "observation-sequence-020",
                "observation-sequence-040",
            }
        )

        run = run_m3_feature_binding(
            plans=(_ambiguous_view_plan(page),),
            observations=observations,
            model=model,
        )

        submitted_first_ids = {
            request.observations[0].observation_id
            for request in model.requests
        }
        self.assertEqual(
            submitted_first_ids,
            {
                "observation-sequence-000",
                "observation-sequence-020",
                "observation-sequence-040",
                "observation-sequence-060",
            },
        )
        self.assertEqual(run.attempt_count, 4)
        self.assertEqual(run.failure_count, 2)
        self.assertEqual(run.deferred_observation_count, 20)
        self.assertIn("m3_text_circuit_open", run.issue_codes)

    def test_m3_deadline_marks_pending_facts_unbound_without_calling_provider(
        self,
    ) -> None:
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=1200,
            height=800,
        )
        observations = tuple(
            _observation(
                observation_id=f"observation-deadline-{index}",
                value=f"dimension-{index}",
            )
            for index in range(30)
        )
        model = _BindingTextModel()
        times = iter((0.0, 60.0, 60.0))

        run = run_m3_feature_binding(
            plans=(_ambiguous_view_plan(page),),
            observations=observations,
            model=model,
            monotonic_clock=lambda: next(times),
        )

        self.assertEqual(model.requests, [])
        self.assertEqual(len(run.hints), 30)
        self.assertTrue(
            all(item.status is DrawingBindingStatus.UNBOUND for item in run.hints)
        )
        self.assertIn("m3_text_deadline_exceeded", run.issue_codes)
        self.assertEqual(run.attempt_count, 0)
        self.assertEqual(run.deferred_observation_count, 30)
        self.assertEqual(run.elapsed_ms, 60_000)


class _StaticTransport:
    def __init__(
        self,
        payload: dict[str, object],
        *,
        model_id: str = "vision-v1",
    ) -> None:
        self._payload = payload
        self._model_id = model_id
        self.requests: list[VisionHttpRequest] = []

    def post(self, request: VisionHttpRequest) -> VisionHttpResponse:
        self.requests.append(request)
        return VisionHttpResponse(
            status_code=200,
            body=json.dumps(
                {
                    "id": "response-1",
                    "model": self._model_id,
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "content": json.dumps(self._payload),
                            },
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 10,
                        "completion_tokens": 10,
                        "total_tokens": 20,
                    },
                }
            ),
        )


class _EmptyOmissionAuditVision:
    def __init__(self) -> None:
        self.pages: list[RenderedDrawingPage] = []

    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.pages.append(image)
        return DrawingVisionCompletion(
            model_id="vision-v1",
            candidates=(),
            omission_regions=(),
        )


class _OneOmissionAuditVision(_EmptyOmissionAuditVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.pages.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.FACT_OMISSION_AUDIT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                omission_regions=(
                    DrawingOmissionRegion(
                        normalized_bbox=(0.4, 0.4, 0.2, 0.2),
                        confidence=0.95,
                        semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                    ),
                ),
            )
        return DrawingVisionCompletion(
            model_id="vision-v1",
            candidates=(
                DrawingVisionCandidate(
                    kind=DrawingFactKind.TECHNICAL_NOTE,
                    value="未注倒角 C0.5",
                    visible_text="C0.5",
                    page=1,
                    normalized_bbox=(0.2, 0.2, 0.5, 0.3),
                    confidence=0.97,
                    region_type=DrawingRegionType.UNKNOWN,
                    semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                ),
            ),
        )


class _EmptyTargetOmissionAuditVision(_EmptyOmissionAuditVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.pages.append(image)
        if image.extraction_mode is DrawingVisionExtractionMode.FACT_OMISSION_AUDIT:
            return DrawingVisionCompletion(
                model_id="vision-v1",
                candidates=(),
                omission_regions=(
                    DrawingOmissionRegion(
                        normalized_bbox=(0.4, 0.4, 0.2, 0.2),
                        confidence=0.95,
                        semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                    ),
                ),
            )
        return DrawingVisionCompletion(
            model_id="vision-v1",
            candidates=(),
        )


class _RejectedTargetOmissionAuditVision(_EmptyTargetOmissionAuditVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        if image.extraction_mode is DrawingVisionExtractionMode.FACT_OMISSION_AUDIT:
            return super().analyze(image)
        self.pages.append(image)
        return DrawingVisionCompletion(
            model_id="vision-v1",
            candidates=(),
            rejected_candidate_count=1,
            rejected_candidate_reasons=("technical_note:invalid_candidate_contract",),
        )


class _TooManyOmissionRegionsVision(_EmptyOmissionAuditVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.pages.append(image)
        return DrawingVisionCompletion(
            model_id="vision-v1",
            candidates=(),
            omission_regions=tuple(
                DrawingOmissionRegion(
                    normalized_bbox=(0.05 + index * 0.18, 0.4, 0.08, 0.08),
                    confidence=0.95,
                    semantic_role=DrawingVisionSemanticRole.MANUFACTURING_FACT,
                )
                for index in range(5)
            ),
        )


class _OverflowOmissionRegionsVision(_EmptyOmissionAuditVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.pages.append(image)
        return DrawingVisionCompletion(
            model_id="vision-v1",
            candidates=(),
            omission_regions_overflow=True,
        )


class _RejectedOmissionRegionVision(_EmptyOmissionAuditVision):
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.pages.append(image)
        return DrawingVisionCompletion(
            model_id="vision-v1",
            candidates=(),
            rejected_omission_region_count=1,
        )


class _BindingTextModel:
    def __init__(self) -> None:
        self.requests: list[DrawingM3BindingRequest] = []

    def bind(self, request: DrawingM3BindingRequest) -> DrawingM3BindingCompletion:
        self.requests.append(request)
        def binding_for(
            observation: DrawingM3ObservationSummary,
        ) -> DrawingVisionFeatureBinding:
            view_region_id = (
                observation.candidate_view_ids[0]
                if observation.candidate_view_ids
                else None
            )
            if observation.geometry_evidence and view_region_id is not None:
                evidence = observation.geometry_evidence[0]
                return DrawingVisionFeatureBinding(
                    observation_id=observation.observation_id,
                    status=DrawingBindingStatus.BOUND,
                    confidence=0.91,
                    feature_type=evidence.feature_type,
                    feature_label=evidence.feature_label,
                    feature_ref="model-ref-is-not-authoritative",
                    feature_bbox=evidence.feature_bbox,
                    view_region_id=view_region_id,
                    binding_basis=evidence.binding_basis,
                    evidence_bbox=evidence.evidence_bbox,
                )
            return DrawingVisionFeatureBinding(
                observation_id=observation.observation_id,
                status=(
                    DrawingBindingStatus.AMBIGUOUS
                    if view_region_id is not None
                    else DrawingBindingStatus.UNBOUND
                ),
                confidence=0.72,
                view_region_id=view_region_id,
                evidence_bbox=observation.bbox,
            )

        return DrawingM3BindingCompletion(
            model_id="vision-v1",
            bindings=tuple(binding_for(observation) for observation in request.observations),
        )


class _FabricatingBindingTextModel(_BindingTextModel):
    def bind(self, request: DrawingM3BindingRequest) -> DrawingM3BindingCompletion:
        self.requests.append(request)
        return DrawingM3BindingCompletion(
            model_id="vision-v1",
            bindings=tuple(
                DrawingVisionFeatureBinding(
                    observation_id=observation.observation_id,
                    status=DrawingBindingStatus.BOUND,
                    confidence=0.99,
                    feature_type=DrawingFeatureType.BORE,
                    feature_label="模型猜测的孔",
                    feature_ref="fabricated-hole",
                    feature_bbox=(0.2, 0.2, 0.4, 0.5),
                    view_region_id=(
                        observation.candidate_view_ids[0]
                        if observation.candidate_view_ids
                        else None
                    ),
                    binding_basis="extension_lines",
                    evidence_bbox=(0.2, 0.2, 0.4, 0.5),
                )
                for observation in request.observations
            ),
        )


class _FabricatingAmbiguousBindingTextModel(_BindingTextModel):
    def bind(self, request: DrawingM3BindingRequest) -> DrawingM3BindingCompletion:
        self.requests.append(request)
        return DrawingM3BindingCompletion(
            model_id="vision-v1",
            bindings=tuple(
                DrawingVisionFeatureBinding(
                    observation_id=observation.observation_id,
                    status=DrawingBindingStatus.AMBIGUOUS,
                    confidence=0.88,
                    view_region_id=(
                        observation.candidate_view_ids[0]
                        if observation.candidate_view_ids
                        else None
                    ),
                    evidence_bbox=(0.0, 0.0, 1.0, 1.0),
                )
                for observation in request.observations
            ),
        )


class _AlwaysFailBindingTextModel(_BindingTextModel):
    def bind(self, request: DrawingM3BindingRequest) -> DrawingM3BindingCompletion:
        self.requests.append(request)
        raise DrawingVisionProviderError(
            "The M3 provider failed.",
            failure_code="m3_text_provider_failed",
        )


class _SequencedBindingTextModel(_BindingTextModel):
    def __init__(self, *, failing_first_ids: set[str]) -> None:
        super().__init__()
        self._failing_first_ids = failing_first_ids

    def bind(self, request: DrawingM3BindingRequest) -> DrawingM3BindingCompletion:
        first_id = request.observations[0].observation_id
        if first_id in self._failing_first_ids:
            self.requests.append(request)
            raise DrawingVisionProviderError(
                "The M3 provider failed.",
                failure_code="m3_text_provider_failed",
            )
        return super().bind(request)


if __name__ == "__main__":
    unittest.main()
