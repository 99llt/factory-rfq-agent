from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime

from factory_rfq.domain.model import ArchivedAttachmentRef
from factory_rfq.trial.application import TrialCommandService
from factory_rfq.trial.contracts import (
    AcceptedDrawingReviewCandidate,
    AgentResponse,
    CandidateRequirement,
    ConversationStatus,
    ConversationView,
    CustomerMessage,
    DrawingAnalysisSnapshot,
    DrawingCustomerConfirmation,
    DrawingFactSnapshot,
    DrawingQuoteSnapshot,
    DrawingReviewCandidateSnapshot,
    DrawingReviewDecision,
    DrawingReviewDecisionAction,
    DrawingReviewDecisionInput,
    DrawingReviewItemSnapshot,
    DrawingReviewType,
    ReceiveCustomerMessage,
    TrialAgentAction,
)
from factory_rfq.trial.drawing_review_policy import (
    DrawingQuoteGate,
    DrawingReviewCarryForwardDisposition,
    DrawingReviewState,
    contextual_unit_confirmations,
    drawing_field_affects_quote,
    drawing_review_accepts_candidates,
    drawing_review_items,
    drawing_review_resolution_mode,
    effective_drawing_facts,
    evaluate_drawing_quote_snapshot,
    plan_drawing_review_carry_forward,
    resolve_drawing_reviews,
)
from factory_rfq.trial.flow import (
    InboundMessagePolicy,
    TrialFlowError,
    _conflicting_confirmed_drawing_requirements,
    _resolved_drawing_requirement_values,
    drawing_manual_quote_blockers,
    drawing_quote_blockers,
    effective_drawing_reviews_for_conversation,
)
from factory_rfq.trial.memory import InMemoryTrialEventStore
from factory_rfq.trial.workspace import TrialWorkspace

NOW = datetime(2026, 7, 19, 17, 0, tzinfo=UTC)
SHA = "e" * 64


class _RecordingOwnerOperations:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def submit_manual_quote(self, **kwargs: object) -> None:
        self.calls.append(kwargs)


class TrialDrawingReviewPolicyTests(unittest.TestCase):
    def test_legacy_bare_affirmation_recovers_both_units_from_the_previous_reply(
        self,
    ) -> None:
        question = AgentResponse(
            id="response-unit-question",
            run_id="run-unit-question",
            message_id="message-drawing",
            conversation_id="conversation-customer-unit",
            action=TrialAgentAction.REQUEST_INFORMATION,
            redacted_text=(
                "图纸上重量为 36.429，按常规机加工零件判断单位应为 g（克），"
                "请确认；若为 kg 请指正。图纸未明确标注尺寸单位，"
                "按国内机加工惯例单位应为 mm，请确认；若为 inch 请指正。"
            ),
            requested_fields=("weight_unit", "drawing_unit"),
            guided_fields=(),
            created_at=NOW,
            customer_intent=None,
        )
        answer = CustomerMessage(
            id="message-unit-answer",
            conversation_id="conversation-customer-unit",
            source_message_id="source-unit-answer",
            redacted_text="是的",
            received_at=NOW.replace(second=1),
            accepted_for_processing=True,
        )

        confirmations = contextual_unit_confirmations(
            messages=(answer,),
            responses=(question,),
        )

        self.assertEqual(
            {(item.field, item.value) for item in confirmations},
            {("weight_unit", "g"), ("drawing_unit", "mm")},
        )
        self.assertTrue(
            all(item.source_message_id == answer.id for item in confirmations)
        )
        self.assertTrue(
            all(item.response_id == question.id for item in confirmations)
        )

    def test_customer_confirmation_closes_only_customer_answerable_review(self) -> None:
        unit_review = DrawingReviewItemSnapshot(
            id="review-customer-unit",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_unit_not_declared",
            severity="high",
            affected_field="declared_unit",
        )
        snapshot = DrawingQuoteSnapshot(
            conversation_id="conversation-customer-unit",
            workspace_revision=4,
            active_message_id="message-customer-unit",
            active_analysis_revision_id="revision-customer-unit",
            attachment_sha256s=(SHA,),
            analyses=(
                DrawingAnalysisSnapshot(
                    attachment_id="attachment-customer-unit",
                    attachment_sha256=SHA,
                    disposition="review_required",
                    facts=(),
                    blocker_codes=("drawing_unit_not_declared",),
                    parser_version="fixture-v3",
                    review_items=(unit_review,),
                ),
            ),
            decisions=(),
            customer_confirmations=(
                DrawingCustomerConfirmation(
                    field="drawing_unit",
                    value="mm",
                    source_message_id="message-customer-answer",
                    response_id="response-customer-answer",
                ),
            ),
        )

        gate = evaluate_drawing_quote_snapshot(snapshot)

        self.assertEqual(gate.strict_blocker_ids, ())
        self.assertEqual(gate.manual_blocker_ids, ())
        self.assertEqual(
            gate.effective_reviews[0].customer_confirmation,
            snapshot.customer_confirmations[0],
        )

    def test_unclassified_warning_stays_in_trace_instead_of_blocking_quote(self) -> None:
        self.assertFalse(
            drawing_field_affects_quote("unresolved_annotation", severity="warning")
        )
        self.assertFalse(
            drawing_field_affects_quote("unresolved_annotation", severity="blocker")
        )

    def test_customer_and_system_resolvable_drawing_codes_do_not_become_owner_clicks(
        self,
    ) -> None:
        codes = (
            "drawing_annotation_requires_visual_review",
            "drawing_instruction_text_detected",
            "drawing_requires_3d_model",
            "drawing_unit_not_declared",
            "possible_geometric_tolerance_graphics_require_visual_review",
        )
        analysis = DrawingAnalysisSnapshot(
            attachment_id="attachment-routed-reviews",
            attachment_sha256=SHA,
            disposition="review_required",
            facts=(),
            blocker_codes=codes,
            parser_version="fixture-v3",
            review_items=tuple(
                DrawingReviewItemSnapshot(
                    id=f"review-routed-{index}",
                    review_type=DrawingReviewType.UNSUPPORTED,
                    code=code,
                    severity="blocker",
                    affected_field=None,
                )
                for index, code in enumerate(codes)
            ),
        )

        reviews = resolve_drawing_reviews((("message-routed", analysis),), ())

        self.assertTrue(all(not review.affects_quote for review in reviews))
        self.assertTrue(all(not review.blocks_quote for review in reviews))

    def test_high_confidence_nonconflicting_thread_candidates_auto_resolve(
        self,
    ) -> None:
        review = DrawingReviewItemSnapshot(
            id="review-thread-auto",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_scope_uncertain",
            severity="warning",
            affected_field="thread",
            candidates=(
                DrawingReviewCandidateSnapshot("candidate-m25", "2×M2.5-6H", 0.98),
                DrawingReviewCandidateSnapshot("candidate-m42", "M42×4(P1)-6g", 0.98),
                DrawingReviewCandidateSnapshot("candidate-m43", "M43×0.5-6H", 0.98),
            ),
            relation="scope_uncertain",
            resolution_mode="accept_candidates",
        )
        analysis = DrawingAnalysisSnapshot(
            attachment_id="attachment-thread-auto",
            attachment_sha256=SHA,
            disposition="review_required",
            facts=(),
            blocker_codes=("drawing_fact_scope_uncertain:thread",),
            parser_version="fixture-v3",
            review_items=(review,),
        )

        effective = resolve_drawing_reviews((("message-thread-auto", analysis),), ())
        facts = effective_drawing_facts(
            analysis,
            message_id="message-thread-auto",
            decisions=(),
        )

        self.assertEqual(effective[0].state, DrawingReviewState.RESOLVED)
        self.assertFalse(effective[0].blocks_quote)
        self.assertEqual(
            {fact.value for fact in facts if fact.kind == "thread"},
            {"2×M2.5-6H", "M42×4(P1)-6g", "M43×0.5-6H"},
        )
        self.assertTrue(all(not fact.requires_owner_confirmation for fact in facts))

    def test_invalid_projection_label_is_removed_from_general_tolerance_candidates(
        self,
    ) -> None:
        review = DrawingReviewItemSnapshot(
            id="review-general-tolerance-auto",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_scope_uncertain",
            severity="warning",
            affected_field="general_tolerance",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    "candidate-general-tolerance",
                    "H12; h12; IT12/2",
                    0.98,
                ),
                DrawingReviewCandidateSnapshot(
                    "candidate-projection-label",
                    "First angle projection",
                    0.98,
                ),
            ),
            relation="scope_uncertain",
            resolution_mode="choose_one",
        )
        analysis = DrawingAnalysisSnapshot(
            attachment_id="attachment-general-tolerance-auto",
            attachment_sha256=SHA,
            disposition="review_required",
            facts=(),
            blocker_codes=("drawing_fact_scope_uncertain:general_tolerance",),
            parser_version="fixture-v3",
            review_items=(review,),
        )

        normalized = drawing_review_items(analysis)
        effective = resolve_drawing_reviews(
            (("message-general-tolerance-auto", analysis),),
            (),
        )
        facts = effective_drawing_facts(
            analysis,
            message_id="message-general-tolerance-auto",
            decisions=(),
        )

        self.assertEqual(
            [candidate.value for candidate in normalized[0].candidates],
            ["H12; h12; IT12/2"],
        )
        self.assertEqual(effective[0].state, DrawingReviewState.RESOLVED)
        self.assertFalse(effective[0].blocks_quote)
        self.assertEqual(
            [fact.value for fact in facts if fact.kind == "general_tolerance"],
            ["H12; h12; IT12/2"],
        )

    def test_bulk_accept_uses_an_explicit_multi_instance_field_allowlist(self) -> None:
        base = DrawingReviewItemSnapshot(
            id="review-multiple",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_scope_uncertain",
            severity="warning",
            affected_field="thread",
            candidates=(
                DrawingReviewCandidateSnapshot("candidate-a", "A", 0.8),
                DrawingReviewCandidateSnapshot("candidate-b", "B", 0.8),
            ),
            relation="scope_uncertain",
        )
        for field in (
            "thread",
            "dimensional_tolerance",
            "geometric_tolerance",
            "surface_treatment",
        ):
            item = replace(base, affected_field=field)
            self.assertTrue(drawing_review_accepts_candidates(item), field)
            self.assertEqual(drawing_review_resolution_mode(item), "accept_candidates")
        for field in ("general_tolerance", "material", "surface_roughness"):
            item = replace(base, affected_field=field)
            self.assertFalse(drawing_review_accepts_candidates(item), field)
            self.assertEqual(drawing_review_resolution_mode(item), "choose_one")

    def test_bulk_carry_forward_requires_exact_ids_values_and_allowed_target(
        self,
    ) -> None:
        target = DrawingReviewItemSnapshot(
            id="review-thread-multiple",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_scope_uncertain",
            severity="warning",
            affected_field="thread",
            candidates=(
                DrawingReviewCandidateSnapshot("candidate-m6", "M6×1-6H", 0.8),
                DrawingReviewCandidateSnapshot("candidate-m8", "M8×1,25-6H", 0.8),
            ),
            relation="scope_uncertain",
            resolution_mode="accept_candidates",
        )
        source = DrawingReviewDecision(
            id="decision-bulk",
            command_id="command-bulk",
            message_id="message-001",
            review_item_id=target.id,
            action=DrawingReviewDecisionAction.ACCEPT_CANDIDATES,
            decided_by="owner-001",
            decided_at=NOW,
            accepted_candidates=(
                AcceptedDrawingReviewCandidate(
                    "candidate-m6",
                    "feature:left",
                    candidate_value="M6x1-6H",
                ),
                AcceptedDrawingReviewCandidate(
                    "candidate-m8",
                    "feature:right",
                    candidate_value="M8x1.25-6H",
                ),
            ),
        )

        exact = plan_drawing_review_carry_forward((source,), (target,))[0]
        changed_value = plan_drawing_review_carry_forward(
            (source,),
            (
                replace(
                    target,
                    candidates=(
                        target.candidates[0],
                        replace(target.candidates[1], value="M10x1.5-6H"),
                    ),
                ),
            ),
        )[0]
        changed_id = plan_drawing_review_carry_forward(
            (source,),
            (
                replace(
                    target,
                    candidates=(
                        replace(target.candidates[0], id="candidate-m6-new"),
                        target.candidates[1],
                    ),
                ),
            ),
        )[0]
        forbidden = plan_drawing_review_carry_forward(
            (source,),
            (replace(target, affected_field="general_tolerance"),),
        )[0]
        legacy_without_values = plan_drawing_review_carry_forward(
            (
                replace(
                    source,
                    accepted_candidates=tuple(
                        replace(item, candidate_value=None)
                        for item in source.accepted_candidates
                    ),
                ),
            ),
            (target,),
        )[0]

        self.assertEqual(exact.disposition, DrawingReviewCarryForwardDisposition.INHERIT)
        for plan in (changed_value, changed_id, forbidden, legacy_without_values):
            self.assertEqual(
                plan.disposition,
                DrawingReviewCarryForwardDisposition.INVALIDATE,
            )

    def test_verified_fact_digest_keeps_each_confirmed_subject_identity(self) -> None:
        def gate(
            *,
            right_subject_ref: str | None,
            right_subject_label: str,
            include_right: bool = True,
        ) -> DrawingQuoteGate:
            facts = (
                DrawingFactSnapshot(
                    kind="thread",
                    value="M6x1-6H",
                    confidence=0.98,
                    evidence_ref=f"drawing:{SHA}:page:1:line:10",
                    requires_owner_confirmation=False,
                    subject_ref="feature:left-hole",
                    subject_label="left hole",
                ),
                DrawingFactSnapshot(
                    kind="thread",
                    value="M6x1-6H",
                    confidence=0.97,
                    evidence_ref=f"drawing:{SHA}:page:1:line:20",
                    requires_owner_confirmation=False,
                    subject_ref=right_subject_ref,
                    subject_label=right_subject_label,
                ),
            )
            analysis = DrawingAnalysisSnapshot(
                attachment_id="attachment-001",
                attachment_sha256=SHA,
                disposition="analyzed",
                facts=facts if include_right else facts[:1],
                blocker_codes=(),
                parser_version="fixture-v1",
            )
            return evaluate_drawing_quote_snapshot(
                DrawingQuoteSnapshot(
                    conversation_id="conversation-001",
                    workspace_revision=1,
                    active_message_id="message-001",
                    active_analysis_revision_id="revision-001",
                    attachment_sha256s=(SHA,),
                    analyses=(analysis,),
                    decisions=(),
                )
            )

        baseline = gate(
            right_subject_ref="feature:right-hole",
            right_subject_label="right hole",
        )
        changed_subject = gate(
            right_subject_ref="feature:bottom-hole",
            right_subject_label="right hole",
        )
        hint_only = gate(
            right_subject_ref=None,
            right_subject_label="right hole",
        )
        changed_hint = gate(
            right_subject_ref=None,
            right_subject_label="bottom hole",
        )

        self.assertNotEqual(baseline.fact_digest, changed_subject.fact_digest)
        self.assertNotEqual(baseline.fact_digest, gate(
            right_subject_ref="feature:right-hole",
            right_subject_label="right hole",
            include_right=False,
        ).fact_digest)
        self.assertEqual(hint_only.fact_digest, changed_hint.fact_digest)

    def test_quote_fact_digest_covers_every_accepted_candidate_subject(self) -> None:
        review = DrawingReviewItemSnapshot(
            id="review-thread-multiple",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_scope_uncertain",
            severity="blocker",
            affected_field="thread",
            candidates=(
                DrawingReviewCandidateSnapshot("candidate-m6", "M6×1-6H", 0.8),
                DrawingReviewCandidateSnapshot("candidate-m8", "M8×1.25-6H", 0.8),
            ),
            relation="scope_uncertain",
            resolution_mode="accept_candidates",
        )
        analysis = self._analysis(review)
        first = DrawingReviewDecision(
            id="decision-accept-candidates",
            command_id="command-accept-candidates",
            message_id="message-001",
            review_item_id=review.id,
            action=DrawingReviewDecisionAction.ACCEPT_CANDIDATES,
            decided_by="owner-001",
            decided_at=NOW,
            accepted_candidates=(
                AcceptedDrawingReviewCandidate("candidate-m6", "feature:left"),
                AcceptedDrawingReviewCandidate("candidate-m8", "feature:right"),
            ),
            analysis_revision_id="revision-001",
        )
        changed_subject = DrawingReviewDecision(
            id=first.id,
            command_id=first.command_id,
            message_id=first.message_id,
            review_item_id=first.review_item_id,
            action=first.action,
            decided_by=first.decided_by,
            decided_at=first.decided_at,
            accepted_candidates=(
                AcceptedDrawingReviewCandidate("candidate-m6", "feature:left"),
                AcceptedDrawingReviewCandidate("candidate-m8", "feature:bottom"),
            ),
            analysis_revision_id=first.analysis_revision_id,
        )

        def gate(decision: DrawingReviewDecision) -> DrawingQuoteGate:
            return evaluate_drawing_quote_snapshot(
                DrawingQuoteSnapshot(
                    conversation_id="conversation-001",
                    workspace_revision=1,
                    active_message_id="message-001",
                    active_analysis_revision_id="revision-001",
                    attachment_sha256s=(SHA,),
                    analyses=(analysis,),
                    decisions=(decision,),
                )
            )

        first_gate = gate(first)
        changed_gate = gate(changed_subject)
        self.assertEqual(first_gate.manual_blocker_ids, ())
        self.assertNotEqual(first_gate.fact_digest, changed_gate.fact_digest)

    def test_carry_forward_policy_requires_the_exact_candidate_identity_and_value(
        self,
    ) -> None:
        target = DrawingReviewItemSnapshot(
            id="review-material",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_low_confidence",
            severity="warning",
            affected_field="material",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="candidate-6061",
                    value="6061-T6",
                    confidence=0.91,
                ),
            ),
        )
        cases = (
            (
                "choose exact",
                DrawingReviewDecisionAction.CHOOSE,
                "candidate-6061",
                "  6061-t6 ",
                DrawingReviewCarryForwardDisposition.INHERIT,
                "exact_review_item_candidate_and_value",
            ),
            (
                "assign exact",
                DrawingReviewDecisionAction.ASSIGN_SCOPE,
                "candidate-6061",
                "6061-T6",
                DrawingReviewCarryForwardDisposition.INHERIT,
                "exact_review_item_candidate_and_value",
            ),
            (
                "candidate identity changed",
                DrawingReviewDecisionAction.CHOOSE,
                "candidate-old",
                "6061-T6",
                DrawingReviewCarryForwardDisposition.INVALIDATE,
                "candidate_changed",
            ),
            (
                "candidate value changed",
                DrawingReviewDecisionAction.CHOOSE,
                "candidate-6061",
                "6063-T6",
                DrawingReviewCarryForwardDisposition.INVALIDATE,
                "candidate_changed",
            ),
            (
                "manual values require confirmation",
                DrawingReviewDecisionAction.MANUAL_VALUE,
                None,
                "6061-T6",
                DrawingReviewCarryForwardDisposition.INVALIDATE,
                "action_requires_reconfirmation",
            ),
            (
                "ignore requires confirmation",
                DrawingReviewDecisionAction.IGNORE,
                None,
                None,
                DrawingReviewCarryForwardDisposition.INVALIDATE,
                "action_requires_reconfirmation",
            ),
            (
                "unable requires confirmation",
                DrawingReviewDecisionAction.UNABLE_TO_DETERMINE,
                None,
                None,
                DrawingReviewCarryForwardDisposition.INVALIDATE,
                "action_requires_reconfirmation",
            ),
        )

        for (
            label,
            action,
            candidate_id,
            resolved_value,
            expected_disposition,
            expected_reason,
        ) in cases:
            with self.subTest(label=label):
                decision = DrawingReviewDecision(
                    id=f"decision-{label}",
                    command_id=f"command-{label}",
                    message_id="message-001",
                    review_item_id=target.id,
                    action=action,
                    decided_by="owner-001",
                    decided_at=NOW,
                    candidate_id=candidate_id,
                    resolved_value=resolved_value,
                    subject_ref=(
                        "feature:body"
                        if action is DrawingReviewDecisionAction.ASSIGN_SCOPE
                        else None
                    ),
                )

                plan = plan_drawing_review_carry_forward((decision,), (target,))[0]

                self.assertEqual(plan.disposition, expected_disposition)
                self.assertEqual(plan.reason_code, expected_reason)
                if expected_disposition is DrawingReviewCarryForwardDisposition.INHERIT:
                    self.assertEqual(plan.target_review_item, target)
                    self.assertEqual(plan.candidate_id, "candidate-6061")
                    self.assertEqual(plan.resolved_value, "6061-T6")

    def test_carry_forward_policy_invalidates_a_missing_review_item(self) -> None:
        decision = DrawingReviewDecision(
            id="decision-missing-review",
            command_id="command-missing-review",
            message_id="message-001",
            review_item_id="review-old",
            action=DrawingReviewDecisionAction.CHOOSE,
            decided_by="owner-001",
            decided_at=NOW,
            candidate_id="candidate-6061",
            resolved_value="6061-T6",
        )

        plan = plan_drawing_review_carry_forward((decision,), ())[0]

        self.assertEqual(
            plan.disposition,
            DrawingReviewCarryForwardDisposition.INVALIDATE,
        )
        self.assertEqual(plan.reason_code, "review_item_changed")
        self.assertIsNone(plan.target_review_item)

    def test_legacy_confirmation_fact_becomes_a_resolvable_quote_review(self) -> None:
        analysis = DrawingAnalysisSnapshot(
            attachment_id="attachment-001",
            attachment_sha256=SHA,
            disposition="review_required",
            facts=(
                DrawingFactSnapshot(
                    kind="material",
                    value="6061-T6",
                    confidence=0.72,
                    evidence_ref=f"drawing:{SHA}:page:1:line:8",
                    requires_owner_confirmation=True,
                ),
            ),
            blocker_codes=(),
            parser_version="legacy-v2",
            review_items=(),
            schema_version=2,
        )

        reviews = drawing_review_items(analysis)
        effective = resolve_drawing_reviews((("message-001", analysis),), ())

        self.assertEqual(len(reviews), 1)
        self.assertEqual(reviews[0].code, "legacy_fact_requires_owner_confirmation")
        self.assertEqual(reviews[0].candidates[0].value, "6061-T6")
        self.assertTrue(effective[0].blocks_quote)

        workspace = TrialWorkspace(event_store=InMemoryTrialEventStore())
        receipt = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="legacy-source-001",
                customer_ref="customer-001",
                redacted_text="请按旧图纸快照报价",
                received_at=NOW,
                attachments=(
                    ArchivedAttachmentRef(
                        id="attachment-001",
                        filename="drawing.pdf",
                        media_type="application/pdf",
                        size_bytes=100,
                        sha256=SHA,
                        storage_key="accepted/attachment-001",
                    ),
                ),
                drawing_analyses=(analysis,),
            )
        )
        decision = workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="resolve-legacy-material",
                message_id=receipt.message_id,
                review_item_id=reviews[0].id,
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id=reviews[0].candidates[0].id,
                decided_by="owner-001",
                decided_at=NOW,
            )
        )

        resolved = resolve_drawing_reviews(
            ((receipt.message_id, analysis),),
            (decision,),
        )
        self.assertFalse(resolved[0].blocks_quote)

    def test_no_facts_blocker_is_suppressed_when_review_candidates_exist(self) -> None:
        analysis = DrawingAnalysisSnapshot(
            attachment_id="attachment-001",
            attachment_sha256=SHA,
            disposition="review_required",
            facts=(
                DrawingFactSnapshot(
                    kind="thread",
                    value="M5×0.8-6H",
                    confidence=0.61,
                    evidence_ref=f"drawing:{SHA}:page:1:line:10",
                    requires_owner_confirmation=True,
                    subject_ref="part:plate",
                    subject_label="安装板",
                ),
            ),
            blocker_codes=("no_machining_facts_detected",),
            parser_version="vision-v4",
            review_items=(),
            schema_version=2,
        )

        reviews = drawing_review_items(analysis)

        self.assertFalse(
            any(item.code == "no_machining_facts_detected" for item in reviews)
        )
        self.assertTrue(any(item.candidates for item in reviews))

    def test_no_facts_blocker_stays_when_nothing_was_detected(self) -> None:
        analysis = DrawingAnalysisSnapshot(
            attachment_id="attachment-001",
            attachment_sha256=SHA,
            disposition="review_required",
            facts=(),
            blocker_codes=("no_machining_facts_detected",),
            parser_version="vision-v4",
            review_items=(),
            schema_version=2,
        )

        reviews = drawing_review_items(analysis)

        blocker = next(
            item for item in reviews if item.code == "no_machining_facts_detected"
        )
        self.assertEqual(blocker.severity, "blocker")

    def test_uncertain_facts_merge_into_one_part_review_item(self) -> None:
        analysis = DrawingAnalysisSnapshot(
            attachment_id="attachment-001",
            attachment_sha256=SHA,
            disposition="review_required",
            facts=(
                DrawingFactSnapshot(
                    kind="thread",
                    value="M5×0.8-6H",
                    confidence=0.61,
                    evidence_ref=f"drawing:{SHA}:page:1:line:10",
                    requires_owner_confirmation=True,
                    subject_ref="part:plate",
                    subject_label="安装板",
                ),
                DrawingFactSnapshot(
                    kind="thread",
                    value="M3×0.5-6H",
                    confidence=0.58,
                    evidence_ref=f"drawing:{SHA}:page:1:line:11",
                    requires_owner_confirmation=True,
                    subject_ref="part:plate",
                    subject_label="安装板",
                ),
                DrawingFactSnapshot(
                    kind="dimensional_tolerance",
                    value="5±0.02 mm",
                    confidence=0.55,
                    evidence_ref=f"drawing:{SHA}:page:1:line:12",
                    requires_owner_confirmation=True,
                    subject_ref="part:plate",
                    subject_label="安装板",
                ),
            ),
            blocker_codes=(),
            parser_version="vision-v4",
            review_items=(),
            schema_version=2,
        )

        reviews = drawing_review_items(analysis)

        self.assertEqual(len(reviews), 2)
        thread_review = next(
            item for item in reviews if item.affected_field == "thread"
        )
        self.assertEqual(thread_review.resolution_mode, "accept_candidates")
        self.assertTrue(drawing_review_accepts_candidates(thread_review))
        self.assertEqual(len(thread_review.candidates), 2)
        self.assertEqual(
            {candidate.subject_label for candidate in thread_review.candidates},
            {"安装板"},
        )
        effective = resolve_drawing_reviews((("message-001", analysis),), ())
        self.assertTrue(all(item.blocks_quote for item in effective))

    def test_thread_reviews_collapse_ocr_spellings_and_reject_a_malformed_duplicate(
        self,
    ) -> None:
        def candidate(identifier: str, value: str) -> DrawingReviewCandidateSnapshot:
            return DrawingReviewCandidateSnapshot(
                id=identifier,
                value=value,
                confidence=0.8,
            )

        analysis = DrawingAnalysisSnapshot(
            attachment_id="attachment-thread-spellings",
            attachment_sha256=SHA,
            disposition="review_required",
            facts=(),
            blocker_codes=(),
            parser_version="fixture-v3",
            review_items=(
                DrawingReviewItemSnapshot(
                    id="review-thread-m43",
                    review_type=DrawingReviewType.UNCERTAIN,
                    code="drawing_fact_scope_uncertain",
                    severity="warning",
                    affected_field="thread",
                    candidates=(
                        candidate("candidate-m43-text", "M43×0.5-6H/0.4×45°"),
                        candidate("candidate-m43-vision", "M43x0.5-6H/0.4x45°"),
                    ),
                    relation="scope_uncertain",
                    resolution_mode="accept_candidates",
                ),
                DrawingReviewItemSnapshot(
                    id="review-thread-all",
                    review_type=DrawingReviewType.UNCERTAIN,
                    code="drawing_fact_scope_uncertain",
                    severity="warning",
                    affected_field="thread",
                    candidates=(
                        candidate("candidate-m25-text", "2×M2,5-6H/0,25×45°*"),
                        candidate("candidate-m42-bad-ocr", "M42x4P11-6g"),
                        candidate("candidate-m43-text-again", "M43×0.5-6H/0.4×45°"),
                        candidate("candidate-m42-valid", "M42×4(P1)-6g"),
                        candidate("candidate-m25-vision", "2xM2.5-6H/0.25x45°"),
                        candidate("candidate-m43-vision-again", "M43x0.5-6H/0.4x45°"),
                    ),
                    relation="scope_uncertain",
                    resolution_mode="accept_candidates",
                ),
            ),
        )

        reviews = tuple(
            item
            for item in drawing_review_items(analysis)
            if item.affected_field == "thread"
        )

        self.assertEqual(
            tuple(candidate.value for candidate in reviews[0].candidates),
            ("M43×0.5-6H/0.4×45°",),
        )
        self.assertEqual(
            {candidate.value for candidate in reviews[1].candidates},
            {
                "M42×4(P1)-6g",
                "M43×0.5-6H/0.4×45°",
                "2×M2.5-6H/0.25×45°",
            },
        )
        self.assertNotIn(
            "M42x4P11-6g",
            {
                candidate.value
                for review in reviews
                for candidate in review.candidates
            },
        )

    def test_facts_from_different_parts_keep_separate_review_items(self) -> None:
        analysis = DrawingAnalysisSnapshot(
            attachment_id="attachment-001",
            attachment_sha256=SHA,
            disposition="review_required",
            facts=(
                DrawingFactSnapshot(
                    kind="thread",
                    value="M5×0.8-6H",
                    confidence=0.61,
                    evidence_ref=f"drawing:{SHA}:page:1:line:10",
                    requires_owner_confirmation=True,
                    subject_ref="part:plate",
                    subject_label="安装板",
                ),
                DrawingFactSnapshot(
                    kind="thread",
                    value="M3×0.5-6H",
                    confidence=0.58,
                    evidence_ref=f"drawing:{SHA}:page:1:line:11",
                    requires_owner_confirmation=True,
                    subject_ref="part:shaft",
                    subject_label="传动轴",
                ),
            ),
            blocker_codes=(),
            parser_version="vision-v4",
            review_items=(),
            schema_version=2,
        )

        reviews = drawing_review_items(analysis)

        self.assertEqual(len(reviews), 2)
        self.assertTrue(
            all(
                drawing_review_resolution_mode(item) == "confirm_candidate"
                for item in reviews
            )
        )

    def test_analysis_failure_without_facts_cannot_bypass_quote_gate(self) -> None:
        analysis = DrawingAnalysisSnapshot(
            attachment_id="attachment-001",
            attachment_sha256=SHA,
            disposition="failed",
            facts=(),
            blocker_codes=("drawing_analysis_failed",),
            parser_version="vision-v4",
            review_items=(),
        )

        reviews = drawing_review_items(analysis)
        effective = resolve_drawing_reviews((("message-001", analysis),), ())

        self.assertEqual(len(reviews), 1)
        self.assertEqual(reviews[0].code, "drawing_analysis_failed")
        self.assertEqual(reviews[0].severity, "blocker")
        self.assertEqual(reviews[0].candidates, ())
        self.assertTrue(effective[0].blocks_quote)

    def test_scoped_decision_does_not_become_a_global_requirement(self) -> None:
        review = DrawingReviewItemSnapshot(
            id="review-scoped-material",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_scope_uncertain",
            severity="blocker",
            affected_field="material",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="candidate-scoped-material",
                    value="6061-T6",
                    confidence=0.8,
                ),
            ),
        )
        decision = DrawingReviewDecision(
            id="decision-scoped-material",
            command_id="command-scoped-material",
            message_id="message-001",
            review_item_id=review.id,
            action=DrawingReviewDecisionAction.ASSIGN_SCOPE,
            decided_by="owner-001",
            decided_at=NOW,
            candidate_id="candidate-scoped-material",
            resolved_value="6061-T6",
            subject_ref="feature:insert",
        )
        effective = resolve_drawing_reviews(
            (("message-001", self._analysis(review)),),
            (decision,),
        )

        self.assertEqual(_resolved_drawing_requirement_values(effective), {})

    def test_drawing_value_cannot_silently_replace_confirmed_customer_value(self) -> None:
        conversation = ConversationView(
            id="conversation-001",
            inquiry_id="inquiry-001",
            customer_ref="customer-001",
            status=ConversationStatus.OPEN,
            closure_reason=None,
            reopened_from_conversation_id=None,
            messages=(),
            responses=(),
            requirements=(
                CandidateRequirement(
                    field="material",
                    current_value="7075-T6",
                    current_value_confirmed=True,
                    has_conflict=False,
                    history=(),
                ),
            ),
            evaluations=(),
            guided_fields=(),
            owner_tasks=(),
        )

        self.assertEqual(
            _conflicting_confirmed_drawing_requirements(
                conversation,
                {"material": "6061-T6"},
            ),
            ("material",),
        )

    def test_latest_drawing_package_supersedes_old_review_gate(self) -> None:
        workspace = TrialWorkspace(event_store=InMemoryTrialEventStore())
        old_review = self._item(
            item_id="old-material-review",
            field="material",
            severity="blocker",
        )
        old_attachment = ArchivedAttachmentRef(
            id="attachment-001",
            filename="rev-a.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256=SHA,
            storage_key="accepted/rev-a",
        )
        workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-rev-a",
                customer_ref="customer-001",
                redacted_text="这是 A 版图纸",
                received_at=NOW,
                attachments=(old_attachment,),
                drawing_analyses=(self._analysis(old_review),),
            )
        )
        new_sha = "f" * 64
        new_attachment = ArchivedAttachmentRef(
            id="attachment-002",
            filename="rev-b.pdf",
            media_type="application/pdf",
            size_bytes=120,
            sha256=new_sha,
            storage_key="accepted/rev-b",
        )
        latest = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-rev-b",
                customer_ref="customer-001",
                redacted_text="请改用 B 版图纸",
                received_at=NOW,
                attachments=(new_attachment,),
                drawing_analyses=(
                    DrawingAnalysisSnapshot(
                        attachment_id=new_attachment.id,
                        attachment_sha256=new_sha,
                        disposition="analyzed",
                        facts=(),
                        blocker_codes=(),
                        parser_version="fixture-v3",
                    ),
                ),
            )
        )
        conversation = workspace.view_conversation(latest.conversation_id)

        self.assertEqual(
            effective_drawing_reviews_for_conversation(workspace, conversation),
            (),
        )
        self.assertEqual(drawing_quote_blockers(workspace, conversation), ())

    def test_latest_pending_drawing_package_blocks_quote(self) -> None:
        workspace = TrialWorkspace(event_store=InMemoryTrialEventStore())
        attachment = ArchivedAttachmentRef(
            id="attachment-pending",
            filename="latest.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256=SHA,
            storage_key="accepted/latest",
        )
        receipt = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-pending",
                customer_ref="customer-001",
                redacted_text="这是最新图纸",
                received_at=NOW,
                attachments=(attachment,),
                pending_drawing_analysis_task_id="drawing-task-001",
            )
        )
        conversation = workspace.view_conversation(receipt.conversation_id)

        self.assertEqual(
            drawing_quote_blockers(workspace, conversation),
            (f"drawing_analysis_pending:{receipt.message_id}",),
        )
        self.assertEqual(
            drawing_manual_quote_blockers(workspace, conversation),
            (f"drawing_analysis_pending:{receipt.message_id}",),
        )

    def test_only_quote_affecting_open_items_block_quote(self) -> None:
        material = self._item(
            item_id="review-material",
            field="material",
            severity="warning",
        )
        note = self._item(
            item_id="review-note",
            field="technical_note",
            severity="warning",
        )

        resolved = resolve_drawing_reviews(
            (("message-001", self._analysis(material, note)),),
            (),
        )

        by_id = {item.review_item_id: item for item in resolved}
        self.assertTrue(by_id[material.id].affects_quote)
        self.assertTrue(by_id[material.id].blocks_quote)
        self.assertFalse(by_id[note.id].affects_quote)
        self.assertFalse(by_id[note.id].blocks_quote)

    def test_nonquote_review_does_not_create_a_synthetic_quote_blocker(self) -> None:
        note = self._item(
            item_id="review-note-only",
            field="technical_note",
            severity="warning",
        )

        resolved = resolve_drawing_reviews(
            (("message-001", self._analysis(note)),),
            (),
        )

        self.assertEqual(tuple(item.review_item_id for item in resolved), (note.id,))
        self.assertFalse(resolved[0].affects_quote)
        self.assertFalse(resolved[0].blocks_quote)

    def test_latest_append_only_decision_defines_effective_state(self) -> None:
        material = self._item(
            item_id="review-material",
            field="material",
            severity="blocker",
        )
        unable = self._decision(
            decision_id="decision-001",
            item_id=material.id,
            action=DrawingReviewDecisionAction.UNABLE_TO_DETERMINE,
        )
        manual = self._decision(
            decision_id="decision-002",
            item_id=material.id,
            action=DrawingReviewDecisionAction.MANUAL_VALUE,
            resolved_value="6061-T6",
            supersedes=unable.id,
        )

        still_open = resolve_drawing_reviews(
            (("message-001", self._analysis(material)),),
            (unable,),
        )[0]
        resolved = resolve_drawing_reviews(
            (("message-001", self._analysis(material)),),
            (unable, manual),
        )[0]

        self.assertEqual(still_open.state, DrawingReviewState.UNABLE_TO_DETERMINE)
        self.assertTrue(still_open.blocks_quote)
        self.assertEqual(resolved.state, DrawingReviewState.RESOLVED)
        self.assertFalse(resolved.blocks_quote)
        self.assertEqual(resolved.current_decision, manual)

    def test_command_service_blocks_quote_until_owner_resolves_impacting_review(self) -> None:
        material = self._item(
            item_id="review-material",
            field="material",
            severity="blocker",
        )
        workspace = TrialWorkspace(
            event_store=InMemoryTrialEventStore(),
            id_factory=iter(f"id-{index:03d}" for index in range(1, 20)).__next__,
        )
        attachment = ArchivedAttachmentRef(
            id="attachment-001",
            filename="drawing.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256=SHA,
            storage_key="accepted/attachment-001",
        )
        receipt = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-001",
                customer_ref="customer-001",
                redacted_text="请按图报价",
                received_at=NOW,
                attachments=(attachment,),
                drawing_analyses=(self._analysis(material),),
            )
        )
        workspace.link_inquiry(receipt.conversation_id, "inquiry-001")
        operations = _RecordingOwnerOperations()
        service = TrialCommandService(
            workspace=workspace,
            inbound_policy=InboundMessagePolicy(),
            clock=lambda: NOW,
            owner_operations=operations,  # type: ignore[arg-type]
        )

        with self.assertRaisesRegex(TrialFlowError, "drawing review"):
            service.submit_manual_quote(
                inquiry_id="inquiry-001",
                amount="1288.00",
                currency="CNY",
                valid_days=7,
                note="",
                expected_version=1,
                command_id="quote-before-review",
            )
        self.assertEqual(operations.calls, [])

        workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="resolve-material",
                message_id=receipt.message_id,
                review_item_id=material.id,
                action=DrawingReviewDecisionAction.MANUAL_VALUE,
                manual_value="6061-T6",
                decided_by="owner-001",
                decided_at=NOW,
            )
        )
        service.submit_manual_quote(
            inquiry_id="inquiry-001",
            amount="1288.00",
            currency="CNY",
            valid_days=7,
            note="",
            expected_version=1,
            command_id="quote-after-review",
        )
        self.assertEqual(len(operations.calls), 1)

    def test_unable_stays_an_auto_quote_blocker_but_allows_owner_manual_quote(
        self,
    ) -> None:
        material = self._item(
            item_id="review-unable-material",
            field="material",
            severity="blocker",
        )
        workspace = TrialWorkspace(
            event_store=InMemoryTrialEventStore(),
            id_factory=iter(f"id-{index:03d}" for index in range(1, 20)).__next__,
        )
        attachment = ArchivedAttachmentRef(
            id="attachment-001",
            filename="drawing.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256=SHA,
            storage_key="accepted/attachment-001",
        )
        receipt = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-unable-001",
                customer_ref="customer-001",
                redacted_text="请按图报价",
                received_at=NOW,
                attachments=(attachment,),
                drawing_analyses=(self._analysis(material),),
            )
        )
        workspace.link_inquiry(receipt.conversation_id, "inquiry-001")
        workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="unable-material",
                message_id=receipt.message_id,
                review_item_id=material.id,
                action=DrawingReviewDecisionAction.UNABLE_TO_DETERMINE,
                decided_by="owner-001",
                decided_at=NOW,
            )
        )
        conversation = workspace.view_conversation(receipt.conversation_id)

        self.assertEqual(drawing_quote_blockers(workspace, conversation), (material.id,))
        self.assertEqual(drawing_manual_quote_blockers(workspace, conversation), ())

        operations = _RecordingOwnerOperations()
        service = TrialCommandService(
            workspace=workspace,
            inbound_policy=InboundMessagePolicy(),
            clock=lambda: NOW,
            owner_operations=operations,  # type: ignore[arg-type]
        )
        service.submit_manual_quote(
            inquiry_id="inquiry-001",
            amount="1288.00",
            currency="CNY",
            valid_days=7,
            note="老板依据线下经验报价",
            expected_version=1,
            command_id="manual-quote-after-unable",
        )

        self.assertEqual(len(operations.calls), 1)

    @staticmethod
    def _item(
        *,
        item_id: str,
        field: str | None,
        severity: str,
    ) -> DrawingReviewItemSnapshot:
        return DrawingReviewItemSnapshot(
            id=item_id,
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_requires_review",
            severity=severity,
            affected_field=field,
        )

    @staticmethod
    def _analysis(*items: DrawingReviewItemSnapshot) -> DrawingAnalysisSnapshot:
        return DrawingAnalysisSnapshot(
            attachment_id="attachment-001",
            attachment_sha256=SHA,
            disposition="review_required",
            facts=(),
            blocker_codes=(),
            parser_version="fixture-v3",
            review_items=items,
        )

    @staticmethod
    def _decision(
        *,
        decision_id: str,
        item_id: str,
        action: DrawingReviewDecisionAction,
        resolved_value: str | None = None,
        supersedes: str | None = None,
    ) -> DrawingReviewDecision:
        return DrawingReviewDecision(
            id=decision_id,
            command_id=f"command-{decision_id}",
            message_id="message-001",
            review_item_id=item_id,
            action=action,
            decided_by="owner-001",
            decided_at=NOW,
            resolved_value=resolved_value,
            supersedes_decision_id=supersedes,
        )


if __name__ == "__main__":
    unittest.main()
