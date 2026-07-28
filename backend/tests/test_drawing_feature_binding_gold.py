from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import Any

from factory_rfq.drawing.feature_graph import build_feature_graph
from factory_rfq.drawing.ir import (
    DrawingBindingStatus,
    DrawingFeatureType,
    DrawingObservation,
    DrawingObservationSource,
    DrawingRegionType,
)
from factory_rfq.drawing.model import DrawingFactKind

ROOT = Path(__file__).resolve().parents[2]
CASES = (
    ROOT
    / "data"
    / "drawing-evaluation"
    / "feature-binding"
    / "v1"
    / "cases.jsonl"
)


def _observation(value: dict[str, Any]) -> DrawingObservation:
    bbox = tuple(float(item) for item in value["bbox"])
    assert len(bbox) == 4
    return DrawingObservation(
        id=f"observation-{value['id']}",
        kind=DrawingFactKind(str(value["kind"])),
        value=str(value["value"]),
        attachment_id="attachment-gold",
        page=1,
        evidence_ref=f"drawing:{'a' * 64}:page:1:region:{value['id']}",
        evidence_text=str(value["value"]),
        normalized_bbox=(bbox[0], bbox[1], bbox[2], bbox[3]),
        source=DrawingObservationSource.VISION,
        source_confidence=float(value["source_confidence"]),
        technical_status="uncertain",
        region_id="region-gold",
        region_type=DrawingRegionType.DIMENSION_CLUSTER,
        subject_ref=(
            str(value["subject_ref"]) if value.get("subject_ref") is not None else None
        ),
        subject_hint=(
            str(value["subject_hint"]) if value.get("subject_hint") is not None else None
        ),
        feature_type_hint=(
            DrawingFeatureType(str(value["feature_type_hint"]))
            if value.get("feature_type_hint") is not None
            else None
        ),
        feature_label_hint=(
            str(value["feature_label_hint"])
            if value.get("feature_label_hint") is not None
            else None
        ),
        binding_confidence_hint=(
            float(value["binding_confidence_hint"])
            if value.get("binding_confidence_hint") is not None
            else None
        ),
    )


class DrawingFeatureBindingGoldTests(unittest.TestCase):
    def test_versioned_gold_cases(self) -> None:
        cases = tuple(
            json.loads(line)
            for line in CASES.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )

        for case in cases:
            with self.subTest(case_id=case["case_id"]):
                observations = tuple(
                    _observation(value) for value in case["observations"]
                )
                graph = build_feature_graph(observations)
                self.assertEqual(len(graph.features), case["expected_feature_count"])
                self.assertEqual(
                    [item.status.value for item in graph.bindings],
                    case["expected_statuses"],
                )
                if "expected_feature_types" in case:
                    self.assertEqual(
                        [item.feature_type.value for item in graph.features],
                        case["expected_feature_types"],
                    )
                if "expected_binding_confidences" in case:
                    self.assertEqual(
                        [item.confidence for item in graph.bindings],
                        case["expected_binding_confidences"],
                    )
                self.assertTrue(
                    all(
                        isinstance(item.status, DrawingBindingStatus)
                        for item in graph.bindings
                    )
                )


if __name__ == "__main__":
    unittest.main()
