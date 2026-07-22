from __future__ import annotations

import unittest

from factory_rfq.drawing.part_summary import (
    PartSummaryCandidate,
    build_part_summary,
    build_quote_part_summary,
)
from factory_rfq.drawing.part_summary_ai import DeepSeekPartSummaryComposer
from factory_rfq.trial.contracts import DrawingFactSnapshot


def _fact(
    kind: str,
    value: str,
    *,
    confidence: float = 0.95,
    confirmation_required: bool = False,
    evidence_ref: str = "drawing:test:page:1:line:1",
) -> DrawingFactSnapshot:
    return DrawingFactSnapshot(
        kind=kind,
        value=value,
        confidence=confidence,
        evidence_ref=evidence_ref,
        requires_owner_confirmation=confirmation_required,
    )


class DrawingPartSummaryTests(unittest.TestCase):
    def test_quote_summary_compresses_raw_review_candidates_into_pricing_facts(self) -> None:
        candidates = (
            PartSummaryCandidate(
                "unresolved_annotation",
                "dimension text cluster | nominal 46.8 | sign - | deviation 0.1",
                0.52,
                "drawing:test:size:1",
            ),
            PartSummaryCandidate(
                "unresolved_annotation",
                "dimension text cluster | nominal 46.5 | sign - | deviation 0.1",
                0.52,
                "drawing:test:size:2",
            ),
            PartSummaryCandidate(
                "unresolved_annotation",
                "dimension text cluster | nominal 44 h9 | sign - | deviation 0.062",
                0.52,
                "drawing:test:fit:1",
            ),
            PartSummaryCandidate(
                "unresolved_annotation",
                "dimension text cluster | nominal 45.5 | adjacent 0.05",
                0.46,
                "drawing:test:tolerance:1",
            ),
            PartSummaryCandidate(
                "unresolved_annotation",
                "possible control-frame text cluster | value 0.05 | datum-like C",
                0.35,
                "drawing:test:gdt:1",
            ),
            PartSummaryCandidate(
                "unresolved_annotation",
                "possible control-frame text cluster | value 0.1 | datum-like C",
                0.35,
                "drawing:test:gdt:2",
            ),
            PartSummaryCandidate(
                "unresolved_annotation",
                "weight: 36.429",
                0.7,
                "drawing:test:weight:1",
            ),
            PartSummaryCandidate("thread", "M42×4(P1)-6g", 0.8, "drawing:test:thread:1"),
            PartSummaryCandidate("thread", "M43×0.5-6H/0.4×45°", 0.8, "drawing:test:thread:2"),
            PartSummaryCandidate("thread", "2×M2.5-6H/0.25×45°", 0.8, "drawing:test:thread:3"),
            PartSummaryCandidate(
                "surface_treatment",
                "Visible surfaces A, sandblast (Sand type: #120).",
                0.8,
                "drawing:test:surface:1",
            ),
            PartSummaryCandidate(
                "surface_treatment",
                "Coating: hard anodized, black. On surfaces A contact spots are not allowed.",
                0.8,
                "drawing:test:surface:2",
            ),
            PartSummaryCandidate(
                "technical_note",
                "2. The sharp edges should be blunted.",
                0.8,
                "drawing:test:note:1",
            ),
            PartSummaryCandidate(
                "technical_note",
                "Cover all M2,5 threads before coating.",
                0.8,
                "drawing:test:note:2",
            ),
            PartSummaryCandidate(
                "technical_note",
                "The not indicated sizes to make accordingly volumetric model.",
                0.8,
                "drawing:test:note:3",
            ),
        )

        card = build_quote_part_summary(
            (
                _fact("part_name", "Ocular Lens Casing"),
                _fact("drawing_number", "PTV.073.320.501"),
                _fact("material", "6061 Alloy"),
                _fact("surface_roughness", "Ra 2.5"),
            ),
            candidates,
        )

        overall_size = card.section("overall_size")
        weight = card.section("weight")
        threads = card.section("threads")
        tolerances = card.section("tolerances")
        surfaces = card.section("surface_requirements")
        special = card.section("special_requirements")
        assert all(
            section is not None
            for section in (overall_size, weight, threads, tolerances, surfaces, special)
        )
        assert overall_size is not None
        assert weight is not None
        assert threads is not None
        assert tolerances is not None
        assert surfaces is not None
        assert special is not None
        self.assertEqual(
            overall_size.lines,
            ("约 46.8 × 46.5 mm（图纸尺寸候选，待确认）",),
        )
        self.assertEqual(weight.lines, ("36.429（单位待确认）",))
        self.assertEqual(
            threads.lines,
            ("2×M2.5-6H（待确认）", "M42×4(P1)-6g（待确认）", "M43×0.5-6H（待确认）"),
        )
        self.assertTrue(any("44 h9" in line for line in tolerances.lines))
        self.assertTrue(any("0.05 mm 级" in line for line in tolerances.lines))
        self.assertTrue(any("基准 C" in line for line in tolerances.lines))
        self.assertIn("#120 喷砂（待确认）", surfaces.lines)
        self.assertIn("黑色硬质阳极氧化（待确认）", surfaces.lines)
        self.assertIn("A 面不允许夹具接触痕（待确认）", surfaces.lines)
        self.assertEqual(
            special.lines,
            (
                "锐边倒钝（待确认）",
                "M2.5螺纹氧化前遮蔽（待确认）",
                "未标注尺寸按3D模型制作（待确认）",
            ),
        )

    def test_summary_deduplicates_equivalent_facts_and_keeps_evidence(self) -> None:
        card = build_part_summary(
            (
                _fact("part_name", "目镜外壳"),
                _fact("material", "6061-T6", evidence_ref="drawing:test:material:1"),
                _fact("material", "6061 T6", evidence_ref="drawing:test:material:2"),
                _fact("thread", "M42×4-6g", evidence_ref="drawing:test:thread:1"),
                _fact("thread", "M42x4-6g", evidence_ref="drawing:test:thread:2"),
                _fact(
                    "geometric_tolerance",
                    "同轴度 0.05 mm",
                    confirmation_required=True,
                    evidence_ref="drawing:test:gdt:1",
                ),
            )
        )

        self.assertEqual(card.part_name, "目镜外壳")
        material = card.section("material")
        threads = card.section("threads")
        tolerances = card.section("tolerances")
        assert material is not None and threads is not None and tolerances is not None
        self.assertEqual(material.lines, ("6061-T6",))
        self.assertEqual(threads.lines, ("M42×4-6g",))
        self.assertEqual(
            material.evidence_refs,
            ("drawing:test:material:1", "drawing:test:material:2"),
        )
        self.assertEqual(tolerances.lines, ("同轴度 0.05 mm（待确认）",))

    def test_unconfigured_ai_composer_fails_closed_without_a_model_call(self) -> None:
        composer = DeepSeekPartSummaryComposer(api_key="")

        suggestions = composer.compose(facts=(_fact("material", "6061-T6"),))

        self.assertIsNone(suggestions)


if __name__ == "__main__":
    unittest.main()
