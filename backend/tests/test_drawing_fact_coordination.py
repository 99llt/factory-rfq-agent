from __future__ import annotations

import unittest

from factory_rfq.drawing.fact_coordination import (
    FACT_COORDINATION_POLICY_VERSION,
    FactAnchor,
    FactCoordinationContractError,
    FactDisposition,
    FactObservation,
    FactRelation,
    coordinate_facts,
    stable_observation_id,
)
from factory_rfq.drawing.model import DrawingFactKind


class DrawingFactCoordinationTests(unittest.TestCase):
    def test_duplicate_ra_2_5_is_merged_without_owner_review(self) -> None:
        result = coordinate_facts(
            (
                _observation("roughness-ocr", DrawingFactKind.SURFACE_ROUGHNESS, "Ra 2.5"),
                _observation("roughness-vision", DrawingFactKind.SURFACE_ROUGHNESS, "Ra2,5"),
            )
        )

        self.assertEqual(result.relationships[0].relation, FactRelation.SAME)
        self.assertEqual(result.issues, ())
        self.assertEqual(
            result.outcome_for("roughness-ocr").same_observation_ids,
            ("roughness-vision",),
        )

    def test_different_unscoped_roughness_values_are_not_forced_into_a_conflict(self) -> None:
        result = coordinate_facts(
            (
                _observation("roughness-a", DrawingFactKind.SURFACE_ROUGHNESS, "Ra 1.6"),
                _observation("roughness-b", DrawingFactKind.SURFACE_ROUGHNESS, "Ra 3.2"),
            )
        )

        self.assertEqual(result.relationships[0].relation, FactRelation.SCOPE_UNCERTAIN)
        self.assertEqual(result.issues[0].code, "drawing_fact_scope_uncertain")

    def test_policy_v2_keeps_equal_unscoped_occurrences_distinct(self) -> None:
        result = coordinate_facts(
            (
                _observation(
                    "thread-left",
                    DrawingFactKind.THREAD,
                    "M6x1-6H",
                    normalized_bbox=(0.05, 0.10, 0.15, 0.05),
                ),
                _observation(
                    "thread-right",
                    DrawingFactKind.THREAD,
                    "M6×1-6h",
                    normalized_bbox=(0.75, 0.80, 0.15, 0.05),
                ),
            )
        )

        self.assertEqual(
            result.relationships[0].relation,
            FactRelation.SCOPE_UNCERTAIN,
        )
        self.assertEqual(
            result.relationships[0].reason_code,
            "canonical_value_scope_not_proven",
        )
        self.assertEqual(result.issues[0].code, "drawing_fact_scope_uncertain")
        self.assertEqual(
            result.issues[0].candidate_values,
            ("M6x1-6H", "M6×1-6h"),
        )
        self.assertEqual(len(result.issues[0].candidates), 2)
        self.assertEqual(
            {candidate.observation_ids for candidate in result.issues[0].candidates},
            {("thread-left",), ("thread-right",)},
        )
        self.assertEqual(
            len({candidate.id for candidate in result.issues[0].candidates}),
            2,
        )
        self.assertEqual(
            FACT_COORDINATION_POLICY_VERSION,
            "machining-fact-coordination-v2",
        )

    def test_equal_readable_hints_do_not_confirm_the_same_subject(self) -> None:
        result = coordinate_facts(
            (
                _observation(
                    "thread-left",
                    DrawingFactKind.THREAD,
                    "M6x1-6H",
                    normalized_bbox=(0.05, 0.10, 0.15, 0.05),
                    subject_hint="侧孔",
                ),
                _observation(
                    "thread-right",
                    DrawingFactKind.THREAD,
                    "M6x1-6H",
                    normalized_bbox=(0.75, 0.80, 0.15, 0.05),
                    subject_hint="侧孔",
                ),
            )
        )

        self.assertEqual(
            result.relationships[0].relation,
            FactRelation.SCOPE_UNCERTAIN,
        )
        self.assertEqual(len(result.issues[0].candidates), 2)

    def test_equivalent_thread_spellings_are_same(self) -> None:
        result = coordinate_facts(
            (
                _observation(
                    "pdf",
                    DrawingFactKind.THREAD,
                    "M42×4(P1)-6g",
                    subject_ref="feature:main-thread",
                ),
                _observation(
                    "vision",
                    DrawingFactKind.THREAD,
                    "M42x4(P1)-6G",
                    subject_ref="feature:main-thread",
                ),
            )
        )

        self.assertEqual(result.relationships[0].relation, FactRelation.SAME)
        self.assertEqual(result.facts[0].canonical_value, result.facts[1].canonical_value)
        self.assertEqual(result.issues, ())

    def test_different_threads_without_a_proven_subject_are_scope_uncertain(self) -> None:
        result = coordinate_facts(
            (
                _observation("thread-m42", DrawingFactKind.THREAD, "M42×4(P1)-6g"),
                _observation("thread-m25", DrawingFactKind.THREAD, "2×M2,5-6H"),
            )
        )

        relationship = result.relationships[0]
        self.assertEqual(relationship.relation, FactRelation.SCOPE_UNCERTAIN)
        self.assertEqual(result.issues[0].code, "drawing_fact_scope_uncertain")
        self.assertNotEqual(result.issues[0].code, "drawing_fact_conflict")

    def test_explicitly_different_thread_subjects_are_not_a_conflict(self) -> None:
        result = coordinate_facts(
            (
                _observation(
                    "thread-a",
                    DrawingFactKind.THREAD,
                    "M42×4(P1)-6g",
                    subject_ref="feature:outer-thread",
                ),
                _observation(
                    "thread-b",
                    DrawingFactKind.THREAD,
                    "M2.5-6H",
                    subject_ref="feature:cover-holes",
                ),
            )
        )

        self.assertEqual(
            result.relationships[0].relation,
            FactRelation.DIFFERENT_SUBJECT,
        )
        self.assertEqual(result.issues, ())

    def test_same_thread_subject_with_incompatible_values_is_a_true_conflict(self) -> None:
        result = coordinate_facts(
            (
                _observation(
                    "thread-a",
                    DrawingFactKind.THREAD,
                    "M6×1-6H",
                    subject_ref="feature:hole-7",
                ),
                _observation(
                    "thread-b",
                    DrawingFactKind.THREAD,
                    "M8×1.25-6H",
                    subject_ref="feature:hole-7",
                ),
            )
        )

        self.assertEqual(result.relationships[0].relation, FactRelation.TRUE_CONFLICT)
        self.assertEqual(result.issues[0].code, "drawing_fact_conflict")

    def test_same_thread_subject_with_subset_annotation_is_not_a_true_conflict(
        self,
    ) -> None:
        result = coordinate_facts(
            (
                _observation(
                    "thread-short",
                    DrawingFactKind.THREAD,
                    "M2.5-6H",
                    subject_ref="feature:cover-holes",
                ),
                _observation(
                    "thread-detail",
                    DrawingFactKind.THREAD,
                    "2xM2.5-6H / 0.25x45deg",
                    subject_ref="feature:cover-holes",
                ),
            )
        )

        self.assertEqual(
            result.relationships[0].relation,
            FactRelation.SCOPE_UNCERTAIN,
        )
        self.assertEqual(
            result.relationships[0].reason_code,
            "thread_values_overlap_without_equivalence",
        )
        self.assertEqual(result.issues[0].code, "drawing_fact_scope_uncertain")

    def test_approved_surface_process_pair_is_complementary(self) -> None:
        result = coordinate_facts(
            (
                _observation(
                    "sandblast",
                    DrawingFactKind.SURFACE_TREATMENT,
                    "Sandblast, Sand type #120",
                ),
                _observation(
                    "anodize",
                    DrawingFactKind.SURFACE_TREATMENT,
                    "Hard anodized, black",
                ),
            )
        )

        self.assertEqual(result.relationships[0].relation, FactRelation.COMPLEMENTARY)
        self.assertEqual(result.issues, ())

    def test_common_surface_treatment_spellings_are_canonical_same(self) -> None:
        equivalent_pairs = (
            ("sand blast #120", "sandblast #120"),
            ("hard anodized black", "hard coat anodize black"),
            ("喷砂（砂型：#120）", "喷砂 #120"),
        )

        for index, (left, right) in enumerate(equivalent_pairs):
            with self.subTest(left=left, right=right):
                result = coordinate_facts(
                    (
                        _observation(
                            f"surface-left-{index}",
                            DrawingFactKind.SURFACE_TREATMENT,
                            left,
                            subject_ref="surface:all",
                        ),
                        _observation(
                            f"surface-right-{index}",
                            DrawingFactKind.SURFACE_TREATMENT,
                            right,
                            subject_ref="surface:all",
                        ),
                    )
                )

                self.assertEqual(result.relationships[0].relation, FactRelation.SAME)
                self.assertEqual(
                    result.facts[0].canonical_value,
                    result.facts[1].canonical_value,
                )
                self.assertEqual(result.issues, ())

    def test_global_material_values_on_one_document_are_a_true_conflict(self) -> None:
        result = coordinate_facts(
            (
                _observation("material-a", DrawingFactKind.MATERIAL, "6061-T6"),
                _observation("material-b", DrawingFactKind.MATERIAL, "7075 T6"),
            )
        )

        self.assertEqual(result.relationships[0].relation, FactRelation.TRUE_CONFLICT)
        issue = result.issues[0]
        self.assertEqual(issue.affected_field, DrawingFactKind.MATERIAL)
        self.assertEqual(set(issue.candidate_values), {"6061-T6", "7075 T6"})
        self.assertEqual(
            set(issue.evidence_refs),
            {"drawing:material-a:1", "drawing:material-b:1"},
        )

    def test_distinct_chinese_material_names_do_not_collapse_to_an_empty_key(self) -> None:
        result = coordinate_facts(
            (
                _observation("material-a", DrawingFactKind.MATERIAL, "铝合金"),
                _observation("material-b", DrawingFactKind.MATERIAL, "不锈钢"),
            )
        )

        self.assertEqual(result.relationships[0].relation, FactRelation.TRUE_CONFLICT)

    def test_general_tolerance_is_not_treated_as_a_naive_single_value(self) -> None:
        result = coordinate_facts(
            (
                _observation(
                    "tol-a",
                    DrawingFactKind.GENERAL_TOLERANCE,
                    "H12; h12; IT12/2",
                ),
                _observation(
                    "tol-b",
                    DrawingFactKind.GENERAL_TOLERANCE,
                    "ISO 2768-mK",
                ),
            )
        )

        self.assertEqual(
            result.relationships[0].relation,
            FactRelation.SCOPE_UNCERTAIN,
        )

    def test_equal_general_tolerance_observations_merge_as_supporting_evidence(
        self,
    ) -> None:
        result = coordinate_facts(
            (
                _observation(
                    "tol-ocr",
                    DrawingFactKind.GENERAL_TOLERANCE,
                    "H12; h12; IT12/2",
                ),
                _observation(
                    "tol-vision",
                    DrawingFactKind.GENERAL_TOLERANCE,
                    "H12；h12；IT12/2",
                ),
            )
        )

        self.assertEqual(result.relationships[0].relation, FactRelation.SAME)
        self.assertEqual(result.issues, ())
        self.assertEqual(
            result.outcome_for("tol-ocr").same_observation_ids,
            ("tol-vision",),
        )

    def test_input_order_does_not_change_replayable_output(self) -> None:
        observations = (
            _observation("z", DrawingFactKind.MATERIAL, "7075-T6"),
            _observation("a", DrawingFactKind.MATERIAL, "6061-T6"),
            _observation("note", DrawingFactKind.TECHNICAL_NOTE, "Deburr edges"),
        )

        self.assertEqual(
            coordinate_facts(observations),
            coordinate_facts(tuple(reversed(observations))),
        )

    def test_many_unscoped_annotations_are_aggregated_instead_of_pairwise_exploded(
        self,
    ) -> None:
        observations = tuple(
            _observation(
                f"thread-{index:03}",
                DrawingFactKind.THREAD,
                f"M{index + 1}×1-6H",
            )
            for index in range(100)
        )

        result = coordinate_facts(observations)

        self.assertLessEqual(len(result.relationships), 64)
        self.assertTrue(
            all(
                item.relation is FactRelation.SCOPE_UNCERTAIN
                for item in result.relationships
            )
        )
        self.assertFalse(result.relationship_trace_complete)
        self.assertEqual(len(result.issues), 1)
        self.assertEqual(len(result.issues[0].observation_ids), 100)
        self.assertTrue(
            all(
                result.outcome_for(item.id).disposition
                is FactDisposition.SCOPE_UNCERTAIN
                for item in observations
            )
        )

    def test_large_bucket_still_exposes_exact_canonical_matches(self) -> None:
        observations = tuple(
            _observation(
                f"thread-{index:03}",
                DrawingFactKind.THREAD,
                f"M{index + 1}×1-6H",
                subject_ref="feature:42" if index == 41 else None,
            )
            for index in range(80)
        ) + (
            _observation(
                "vision-match",
                DrawingFactKind.THREAD,
                "M42x1-6h",
                subject_ref="feature:42",
            ),
        )

        result = coordinate_facts(observations)

        self.assertEqual(
            result.outcome_for("vision-match").same_observation_ids,
            ("thread-041",),
        )
        self.assertEqual(len(result.issues), 1)

    def test_truncated_relationship_trace_does_not_truncate_exact_outcomes(self) -> None:
        observations = tuple(
            _observation(
                f"thread-{index:03}",
                DrawingFactKind.THREAD,
                "M6x1-6H" if index < 3 else f"M{index + 101}x1-6H",
                attachment_id=f"drawing-{index % 3}",
                subject_ref="feature:shared" if index < 3 else None,
            )
            for index in range(100)
        )

        result = coordinate_facts(observations)

        self.assertFalse(result.relationship_trace_complete)
        self.assertLessEqual(len(result.relationships), 64)
        self.assertEqual(
            result.outcome_for("thread-000").same_observation_ids,
            ("thread-001", "thread-002"),
        )
        self.assertEqual(
            result.outcome_for("thread-099").disposition,
            FactDisposition.SCOPE_UNCERTAIN,
        )
        self.assertEqual(result, coordinate_facts(tuple(reversed(observations))))

    def test_three_global_values_keep_pair_trace_and_one_grouped_issue(self) -> None:
        result = coordinate_facts(
            tuple(
                _observation(f"material-{index}", DrawingFactKind.MATERIAL, value)
                for index, value in enumerate(("6061-T6", "7075-T6", "2024-T3"))
            )
        )

        self.assertEqual(len(result.relationships), 3)
        self.assertTrue(
            all(
                item.relation is FactRelation.TRUE_CONFLICT
                for item in result.relationships
            )
        )
        self.assertEqual(len(result.issues), 1)
        self.assertEqual(set(result.issues[0].candidate_values), {"6061-T6", "7075-T6", "2024-T3"})

    def test_duplicate_observation_ids_are_rejected(self) -> None:
        duplicate = _observation("same", DrawingFactKind.MATERIAL, "6061-T6")

        with self.assertRaises(FactCoordinationContractError):
            coordinate_facts((duplicate, duplicate))

    def test_unit_aliases_ignore_trailing_punctuation(self) -> None:
        result = coordinate_facts(
            (
                _observation("unit-long", DrawingFactKind.DECLARED_UNIT, "INCHES"),
                _observation("unit-short", DrawingFactKind.DECLARED_UNIT, "in."),
            )
        )

        self.assertEqual(result.relationships[0].relation, FactRelation.SAME)

    def test_same_relation_never_bridges_explicitly_distinct_subjects(self) -> None:
        result = coordinate_facts(
            (
                _observation(
                    "feature-a",
                    DrawingFactKind.THREAD,
                    "M6x1-6H",
                    subject_ref="feature:a",
                ),
                _observation(
                    "feature-b",
                    DrawingFactKind.THREAD,
                    "M6x1-6H",
                    subject_ref="feature:b",
                ),
                _observation("unscoped", DrawingFactKind.THREAD, "M6x1-6H"),
            )
        )

        same_groups = (
            set(item.observation_ids)
            for item in result.relationships
            if item.relation is FactRelation.SAME
        )
        self.assertTrue(
            all(not {"feature-a", "feature-b"}.issubset(group) for group in same_groups)
        )

    def test_pair_budget_does_not_turn_distinct_subjects_into_a_conflict(self) -> None:
        observations = tuple(
            _observation(
                f"material-{index:02}",
                DrawingFactKind.MATERIAL,
                f"material-{index:02}",
                subject_ref=f"part:{index:02}",
            )
            for index in range(12)
        )

        result = coordinate_facts(observations)

        self.assertNotIn(
            FactRelation.TRUE_CONFLICT,
            {item.relation for item in result.relationships},
        )

    def test_cross_attachment_values_are_not_silently_ignored(self) -> None:
        result = coordinate_facts(
            (
                _observation(
                    "main-material",
                    DrawingFactKind.MATERIAL,
                    "6061-T6",
                    attachment_id="main-drawing",
                ),
                _observation(
                    "supplement-material",
                    DrawingFactKind.MATERIAL,
                    "7075-T6",
                    attachment_id="supplement",
                ),
            )
        )

        self.assertEqual(len(result.issues), 1)
        self.assertEqual(result.issues[0].relation, FactRelation.SCOPE_UNCERTAIN)

    def test_same_value_does_not_override_an_existing_conflict(self) -> None:
        result = coordinate_facts(
            (
                _observation("material-a", DrawingFactKind.MATERIAL, "6061-T6"),
                _observation("material-b", DrawingFactKind.MATERIAL, "7075-T6"),
                _observation("incoming", DrawingFactKind.MATERIAL, "6061 T6"),
            )
        )

        incoming = result.outcome_for("incoming")
        self.assertEqual(incoming.disposition, FactDisposition.CONFLICT)
        self.assertIn("material-a", incoming.same_observation_ids)

    def test_issue_candidates_deduplicate_canonical_aliases_but_keep_all_evidence(
        self,
    ) -> None:
        result = coordinate_facts(
            (
                _observation(
                    "thread-pdf",
                    DrawingFactKind.THREAD,
                    "M6x1-6H",
                    subject_ref="feature:7",
                ),
                _observation(
                    "thread-vision-alias",
                    DrawingFactKind.THREAD,
                    "M6×1-6h",
                    subject_ref="feature:7",
                ),
                _observation(
                    "thread-conflict",
                    DrawingFactKind.THREAD,
                    "M8x1.25-6H",
                    subject_ref="feature:7",
                ),
            )
        )

        issue = result.issues[0]
        self.assertEqual(len(issue.candidate_values), 2)
        self.assertEqual(
            set(issue.evidence_refs),
            {
                "drawing:thread-pdf:1",
                "drawing:thread-vision-alias:1",
                "drawing:thread-conflict:1",
            },
        )

    def test_stable_observation_id_is_content_based_and_order_independent(self) -> None:
        anchors = (
            FactAnchor("attachment-001", 2, "drawing:b", line=4),
            FactAnchor("attachment-001", 1, "drawing:a", line=3),
        )

        left = stable_observation_id(
            kind=DrawingFactKind.THREAD,
            value="M6x1-6H",
            anchors=anchors,
            subject_ref="feature:7",
        )
        reordered = stable_observation_id(
            kind=DrawingFactKind.THREAD,
            value="M6×1-6h",
            anchors=tuple(reversed(anchors)),
            subject_ref="feature:7",
        )
        changed = stable_observation_id(
            kind=DrawingFactKind.THREAD,
            value="M8x1.25-6H",
            anchors=anchors,
            subject_ref="feature:7",
        )

        self.assertEqual(left, reordered)
        self.assertNotEqual(left, changed)

    def test_separated_bboxes_do_not_claim_different_subjects(self) -> None:
        result = coordinate_facts(
            (
                _observation(
                    "thread-left",
                    DrawingFactKind.THREAD,
                    "M6x1-6H",
                    normalized_bbox=(0.05, 0.1, 0.15, 0.05),
                ),
                _observation(
                    "thread-right",
                    DrawingFactKind.THREAD,
                    "M8x1.25-6H",
                    normalized_bbox=(0.75, 0.8, 0.15, 0.05),
                ),
            )
        )

        self.assertEqual(result.relationships[0].relation, FactRelation.SCOPE_UNCERTAIN)

    def test_strongly_overlapping_bboxes_are_only_a_subject_hint(self) -> None:
        result = coordinate_facts(
            (
                _observation(
                    "thread-pdf",
                    DrawingFactKind.THREAD,
                    "M6x1-6H",
                    normalized_bbox=(0.10, 0.10, 0.20, 0.08),
                ),
                _observation(
                    "thread-vision",
                    DrawingFactKind.THREAD,
                    "M8x1.25-6H",
                    normalized_bbox=(0.11, 0.11, 0.18, 0.07),
                ),
            )
        )

        self.assertEqual(
            result.relationships[0].relation,
            FactRelation.SCOPE_UNCERTAIN,
        )
        self.assertIsNone(result.relationships[0].subject_ref)

    def test_large_bbox_containing_small_bbox_does_not_prove_same_subject(self) -> None:
        result = coordinate_facts(
            (
                _observation(
                    "drawing-view",
                    DrawingFactKind.THREAD,
                    "M6x1-6H",
                    normalized_bbox=(0.05, 0.05, 0.80, 0.80),
                ),
                _observation(
                    "small-callout",
                    DrawingFactKind.THREAD,
                    "M8x1.25-6H",
                    normalized_bbox=(0.10, 0.10, 0.05, 0.04),
                ),
            )
        )

        self.assertEqual(result.relationships[0].relation, FactRelation.SCOPE_UNCERTAIN)

    def test_more_than_legacy_budget_degrades_conservatively_instead_of_failing(self) -> None:
        observations = tuple(
            _observation(
                f"thread-{index:03}",
                DrawingFactKind.THREAD,
                f"M{index + 1}x1-6H",
                attachment_id=f"attachment-{index % 4}",
            )
            for index in range(600)
        )

        result = coordinate_facts(observations)

        self.assertFalse(result.relationship_trace_complete)
        self.assertEqual(len(result.issues), 1)
        self.assertEqual(
            result.issues[0].reason_code,
            "coordination_budget_conservative_scope",
        )
        self.assertEqual(len(result.issues[0].observation_ids), 600)
        self.assertTrue(
            all(
                result.outcome_for(item.id).disposition
                is FactDisposition.SCOPE_UNCERTAIN
                for item in observations
            )
        )

    def test_eleven_and_twelve_item_paths_keep_the_same_scope_semantics(self) -> None:
        def relation_for(size: int) -> FactRelation:
            result = coordinate_facts(
                tuple(
                    _observation(
                        f"thread-{index:02}",
                        DrawingFactKind.THREAD,
                        f"M{index + 1}x1-6H",
                    )
                    for index in range(size)
                )
            )
            return result.relationships[0].relation

        self.assertEqual(relation_for(11), FactRelation.SCOPE_UNCERTAIN)
        self.assertEqual(relation_for(12), FactRelation.SCOPE_UNCERTAIN)

    def test_complementary_pairs_are_not_merged_as_a_transitive_group(self) -> None:
        result = coordinate_facts(
            (
                _observation(
                    "sandblast",
                    DrawingFactKind.SURFACE_TREATMENT,
                    "sandblast #120",
                ),
                _observation(
                    "hard-anodize",
                    DrawingFactKind.SURFACE_TREATMENT,
                    "hard anodized black",
                ),
                _observation(
                    "anodize",
                    DrawingFactKind.SURFACE_TREATMENT,
                    "clear anodize",
                ),
            )
        )

        complementary = {
            frozenset(item.observation_ids)
            for item in result.relationships
            if item.relation is FactRelation.COMPLEMENTARY
        }
        self.assertEqual(
            complementary,
            {
                frozenset({"sandblast", "hard-anodize"}),
                frozenset({"sandblast", "anodize"}),
            },
        )


def _observation(
    observation_id: str,
    kind: DrawingFactKind,
    value: str,
    *,
    subject_ref: str | None = None,
    subject_hint: str | None = None,
    attachment_id: str = "attachment-001",
    normalized_bbox: tuple[float, float, float, float] | None = None,
) -> FactObservation:
    return FactObservation(
        id=observation_id,
        kind=kind,
        value=value,
        confidence=0.95,
        anchors=(
            FactAnchor(
                attachment_id=attachment_id,
                page=1,
                reference=f"drawing:{observation_id}:1",
                line=1,
                normalized_bbox=normalized_bbox,
            ),
        ),
        subject_ref=subject_ref,
        subject_hint=subject_hint,
    )


if __name__ == "__main__":
    unittest.main()
