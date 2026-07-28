from __future__ import annotations

import json
import unittest
from hashlib import sha256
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
M0_CASES = ROOT / "data" / "drawing-evaluation" / "m0-known-failures-v1.json"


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
        binding_basis_hint=(
            str(value["binding_basis_hint"])
            if value.get("binding_basis_hint") is not None
            else None
        ),
        binding_evidence_bbox=(
            (
                float(value["binding_evidence_bbox"][0]),
                float(value["binding_evidence_bbox"][1]),
                float(value["binding_evidence_bbox"][2]),
                float(value["binding_evidence_bbox"][3]),
            )
            if value.get("binding_evidence_bbox") is not None
            else None
        ),
    )


class DrawingFeatureBindingGoldTests(unittest.TestCase):
    def test_m0_regression_manifest_pins_versions_and_drawing_hashes(self) -> None:
        manifest = json.loads(M0_CASES.read_text(encoding="utf-8"))

        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(
            manifest["baseline"]["git_fixed_point"],
            "1da6dc78a73e74328c1d730995b68edbccf80424",
        )
        for field in ("analysis_version", "prompt_version", "model_version"):
            self.assertTrue(manifest["baseline"][field])
        self.assertGreaterEqual(len(manifest["cases"]), 6)
        for case in manifest["cases"]:
            attachment_sha256 = case["attachment_sha256"]
            self.assertTrue(
                attachment_sha256 is None
                or (
                    len(attachment_sha256) == 64
                    and set(attachment_sha256) <= set("0123456789abcdef")
                )
            )

    def test_versioned_gold_cases(self) -> None:
        cases = tuple(
            json.loads(line)
            for line in CASES.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )

        for case in cases:
            with self.subTest(case_id=case["case_id"]):
                canonical = json.dumps(
                    case["observations"],
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
                self.assertEqual(sha256(canonical).hexdigest(), case["input_sha256"])
                self.assertEqual(case["license_source"], "synthetic test fixture; CC0-1.0")
                self.assertEqual(case["owner_decision"], "accept")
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
