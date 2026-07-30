"""Deep-module entry point for the M0-M4 Drawing IR shadow pipeline."""

from __future__ import annotations

import json
from dataclasses import replace
from hashlib import sha256
from typing import TYPE_CHECKING

from .analysis_module import DrawingAnalysisReport
from .feature_graph import (
    M3_PART_LEVEL_FACTS,
    build_feature_graph,
    evaluate_feature_bindings,
)
from .ir import (
    DRAWING_IR_SCHEMA_VERSION,
    DrawingExtractionHint,
    DrawingFeatureBindingHint,
    DrawingIR,
    DrawingIrMode,
    DrawingPagePlan,
    drawing_ir_payload,
)
from .observations import (
    DrawingObservationExtractor,
    project_binding_observations,
)
from .page_planning import plan_drawing_page, refine_page_plan
from .semantic_graph import build_semantic_graph

if TYPE_CHECKING:
    from .vision import RenderedDrawingPage


class DrawingIrPipeline:
    """Build a complete inspectable IR without changing quote-facing facts."""

    def build(
        self,
        *,
        report: DrawingAnalysisReport,
        pages: tuple[RenderedDrawingPage, ...],
        mode: DrawingIrMode,
        extraction_hints: tuple[DrawingExtractionHint, ...] = (),
        binding_hints: tuple[DrawingFeatureBindingHint, ...] | None = None,
        binding_issue_codes: tuple[str, ...] = (),
        page_plans: tuple[DrawingPagePlan, ...] | None = None,
    ) -> DrawingIR:
        plans = (
            page_plans
            if page_plans is not None
            else tuple(plan_drawing_page(page) for page in pages)
        )
        plans = tuple(
            refine_page_plan(
                plan,
                tuple(
                    hint
                    for hint in extraction_hints
                    if hint.attachment_id == plan.attachment_id
                    and hint.page == plan.page
                ),
            )
            for plan in plans
        )
        observation_batch = DrawingObservationExtractor().extract(
            report=report,
            pages=plans,
            extraction_hints=extraction_hints,
        )
        observations = observation_batch.observations
        # The frozen M3 graph consumes a separate compatibility projection.
        # M2 observations themselves never carry binding/model feature hints.
        binding_observations = project_binding_observations(
            observations=observations,
            report=report,
            pages=plans,
            extraction_hints=extraction_hints,
        )
        graph_observations = (
            observations if binding_hints is not None else binding_observations
        )
        graph = build_feature_graph(
            graph_observations,
            binding_hints=binding_hints,
            valid_view_regions={
                region.id: (
                    page.attachment_id,
                    page.page,
                    region.normalized_bbox,
                )
                for page in plans
                for region in page.regions
                if region.region_type.value == "drawing_view"
            },
        )
        m3_eligible_observation_ids = tuple(
            observation.id
            for observation in graph_observations
            if observation.kind not in M3_PART_LEVEL_FACTS
        )
        binding_evaluation = (
            evaluate_feature_bindings(
                graph,
                executed=True,
                issue_codes=binding_issue_codes,
                eligible_observation_ids=m3_eligible_observation_ids,
            )
            if binding_hints is not None
            else None
        )
        views, relations, requirements, uncertainties = build_semantic_graph(
            pages=plans,
            observations=graph_observations,
            feature_graph=graph,
            m3_only=binding_hints is not None,
        )
        drawing_ir = DrawingIR(
            schema_version=DRAWING_IR_SCHEMA_VERSION,
            mode=mode,
            report_id=report.report_id,
            pages=plans,
            observations=observations,
            features=graph.features,
            bindings=graph.bindings,
            binding_evaluation=binding_evaluation,
            observation_outcomes=observation_batch.region_outcomes,
            unassigned_observation_ids=(
                observation_batch.unassigned_observation_ids
            ),
            observation_fingerprint=observation_batch.fingerprint,
            views=views,
            relations=relations,
            requirements=requirements,
            uncertainties=uncertainties,
        )
        comparison = drawing_ir_payload(drawing_ir)
        comparison.pop("mode")
        comparison.pop("report_id")
        comparison.pop("comparison_fingerprint")
        fingerprint = sha256(
            json.dumps(
                comparison,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        return replace(drawing_ir, comparison_fingerprint=fingerprint)
