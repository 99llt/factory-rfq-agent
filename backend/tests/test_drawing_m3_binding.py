from __future__ import annotations

import json
import unittest
from dataclasses import replace

from factory_rfq.drawing.feature_graph import (
    build_feature_graph,
    evaluate_feature_bindings,
)
from factory_rfq.drawing.ir import (
    DrawingBindingEvaluationStatus,
    DrawingBindingStatus,
    DrawingFeatureBindingHint,
    DrawingFeatureType,
    DrawingObservation,
    DrawingObservationSource,
    DrawingRegionType,
    DrawingRelationType,
)
from factory_rfq.drawing.model import DrawingFactKind
from factory_rfq.drawing.page_planning import plan_drawing_page
from factory_rfq.drawing.semantic_graph import build_semantic_graph
from factory_rfq.drawing.vision import (
    DrawingM3ObservationSummary,
    DrawingM3ViewSummary,
    DrawingVisionApiProfile,
    DrawingVisionCompletion,
    DrawingVisionConfig,
    DrawingVisionExtractionMode,
    DrawingVisionFeatureBinding,
    OpenAICompatibleDrawingVisionModel,
    RenderedDrawingPage,
    VisionHttpRequest,
    VisionHttpResponse,
    run_m3_feature_binding,
)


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


class DrawingM3BindingTests(unittest.TestCase):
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

    def test_visual_adapter_requests_only_binding_for_existing_observation_ids(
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
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=1200,
            height=800,
            extraction_mode=DrawingVisionExtractionMode.FEATURE_BINDING,
            m3_observation_summaries=(
                DrawingM3ObservationSummary(
                    observation_id="observation-bore",
                    kind=DrawingFactKind.DIMENSIONAL_TOLERANCE,
                    value="Ø12.7 0/-0.1",
                    bbox=(0.3, 0.4, 0.1, 0.04),
                    region_id="region-dimensions",
                ),
            ),
            m3_view_summaries=(
                DrawingM3ViewSummary(
                    region_id="region-right-view",
                    label="右视图",
                    bbox=(0.2, 0.2, 0.4, 0.5),
                ),
            ),
        )

        completion = model.analyze(page)

        self.assertEqual(completion.candidates, ())
        self.assertEqual(len(completion.bindings), 1)
        self.assertEqual(
            completion.bindings[0].observation_id,
            "observation-bore",
        )
        request = json.loads(transport.requests[0].body)
        prompt = request["messages"][1]["content"][1]["text"]
        self.assertIn("observation-bore", prompt)
        self.assertIn("region-right-view", prompt)
        self.assertIn("must not add, delete or rewrite drawing facts", prompt)
        self.assertIn('"observation_id":"observation-bore"', prompt)
        self.assertNotIn('"{\\"observation_id\\"', prompt)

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
        plan = plan_drawing_page(page)
        vision = _BindingVision()

        run = run_m3_feature_binding(
            pages=(page,),
            plans=(plan,),
            observations=(observation,),
            vision=vision,
        )

        self.assertEqual(run.issue_codes, ())
        self.assertEqual(len(run.hints), 1)
        self.assertEqual(run.hints[0].observation_id, observation.id)
        self.assertEqual(run.hints[0].status, DrawingBindingStatus.BOUND)
        self.assertEqual(len(vision.pages), 1)
        self.assertEqual(
            vision.pages[0].extraction_mode,
            DrawingVisionExtractionMode.FEATURE_BINDING,
        )
        self.assertEqual(
            vision.pages[0].m3_observation_summaries[0].observation_id,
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

    def test_m3_batches_dense_pages_without_repeating_observation_ids(self) -> None:
        observations = tuple(
            _observation(
                observation_id=f"observation-{index:03d}",
                value=f"Ø{index}",
            )
            for index in range(81)
        )
        page = RenderedDrawingPage(
            attachment_id="attachment-1",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"synthetic-png",
            width=1200,
            height=800,
        )
        vision = _BindingVision()

        run = run_m3_feature_binding(
            pages=(page,),
            plans=(plan_drawing_page(page),),
            observations=observations,
            vision=vision,
        )

        submitted = [
            summary.observation_id
            for submitted_page in vision.pages
            for summary in submitted_page.m3_observation_summaries
        ]
        self.assertEqual(len(vision.pages), 3)
        self.assertEqual(len(submitted), 81)
        self.assertEqual(len(set(submitted)), 81)
        self.assertEqual(len(run.hints), 81)


class _StaticTransport:
    def __init__(self, payload: dict[str, object]) -> None:
        self._payload = payload
        self.requests: list[VisionHttpRequest] = []

    def post(self, request: VisionHttpRequest) -> VisionHttpResponse:
        self.requests.append(request)
        return VisionHttpResponse(
            status_code=200,
            body=json.dumps(
                {
                    "id": "response-1",
                    "model": "vision-v1",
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


class _BindingVision:
    def __init__(self) -> None:
        self.pages: list[RenderedDrawingPage] = []

    def analyze(self, page: RenderedDrawingPage) -> DrawingVisionCompletion:
        self.pages.append(page)
        return DrawingVisionCompletion(
            model_id="vision-v1",
            candidates=(),
            bindings=tuple(
                DrawingVisionFeatureBinding(
                    observation_id=observation.observation_id,
                    status=DrawingBindingStatus.BOUND,
                    confidence=0.91,
                    feature_type=DrawingFeatureType.BORE,
                    feature_label="中心孔",
                    feature_ref="feature-1",
                    feature_bbox=(0.2, 0.2, 0.4, 0.5),
                    view_region_id=page.m3_view_summaries[0].region_id,
                    binding_basis="extension_lines",
                    evidence_bbox=(0.2, 0.2, 0.4, 0.5),
                )
                for observation in page.m3_observation_summaries
            ),
        )


if __name__ == "__main__":
    unittest.main()
