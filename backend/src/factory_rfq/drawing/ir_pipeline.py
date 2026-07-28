"""Deep-module entry point for the M0-M4 Drawing IR shadow pipeline."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .analysis_module import DrawingAnalysisReport
from .feature_graph import build_feature_graph
from .ir import (
    DRAWING_IR_SCHEMA_VERSION,
    DrawingExtractionHint,
    DrawingIR,
    DrawingIrMode,
)
from .observations import build_drawing_observations
from .page_planning import plan_drawing_page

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
    ) -> DrawingIR:
        plans = tuple(plan_drawing_page(page) for page in pages)
        observations = build_drawing_observations(
            report,
            plans,
            extraction_hints=extraction_hints,
        )
        graph = build_feature_graph(observations)
        return DrawingIR(
            schema_version=DRAWING_IR_SCHEMA_VERSION,
            mode=mode,
            report_id=report.report_id,
            pages=plans,
            observations=observations,
            features=graph.features,
            bindings=graph.bindings,
        )
