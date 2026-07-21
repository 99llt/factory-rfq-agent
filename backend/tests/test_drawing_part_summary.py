from __future__ import annotations

import unittest

from factory_rfq.drawing.part_summary import build_part_summary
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
