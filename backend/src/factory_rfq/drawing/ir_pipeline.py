"""Deep-module entry point for the M0-M4 Drawing IR shadow pipeline."""

from __future__ import annotations

import json
from dataclasses import replace
from hashlib import sha256
from typing import TYPE_CHECKING

from .analysis_module import DrawingAnalysisReport
from .feature_graph import build_feature_graph
from .ir import (
    DRAWING_IR_SCHEMA_VERSION,
    DrawingExtractionHint,
    DrawingIR,
    DrawingIrMode,
    DrawingPagePlan,
    drawing_ir_payload,
)
from .observations import build_drawing_observations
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
        observations = build_drawing_observations(
            report,
            plans,
            extraction_hints=extraction_hints,
        )
        graph = build_feature_graph(observations)
        views, relations, requirements, uncertainties = build_semantic_graph(
            pages=plans,
            observations=observations,
            feature_graph=graph,
        )
        drawing_ir = DrawingIR(
            schema_version=DRAWING_IR_SCHEMA_VERSION,
            mode=mode,
            report_id=report.report_id,
            pages=plans,
            observations=observations,
            features=graph.features,
            bindings=graph.bindings,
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
