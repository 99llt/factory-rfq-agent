from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import count

from factory_rfq.api.trial_presenter import TrialPresenter
from factory_rfq.domain.model import (
    ArchivedAttachmentRef,
    InquiryStatus,
    InquiryView,
    OperatingMode,
    RequirementSet,
)
from factory_rfq.manufacturing import ManufacturingAnalysisModule
from factory_rfq.trial.contracts import (
    DrawingAnalysisRevisionVersions,
    DrawingAnalysisSnapshot,
    DrawingEvidenceSnapshot,
    DrawingFactSnapshot,
    DrawingReviewCandidateSnapshot,
    DrawingReviewDecisionAction,
    DrawingReviewDecisionInput,
    DrawingReviewItemSnapshot,
    DrawingReviewType,
    ReceiveCustomerMessage,
    SettleDrawingReanalysis,
)
from factory_rfq.trial.inquiry_case import (
    authoritative_inquiry_input_fingerprint,
    build_inquiry_case_snapshot,
)
from factory_rfq.trial.memory import InMemoryTrialEventStore
from factory_rfq.trial.workspace import TrialWorkspace

NOW = datetime(2026, 7, 19, 12, 0, tzinfo=UTC)
SHA = "c" * 64


class NoInquiries:
    def get(self, inquiry_id: str):  # type: ignore[no-untyped-def]
        raise AssertionError(f"unexpected inquiry lookup: {inquiry_id}")


class FixedInquiries:
    def __init__(self, inquiry: InquiryView) -> None:
        self._inquiry = inquiry

    def get(self, inquiry_id: str) -> InquiryView:
        if inquiry_id != self._inquiry.id:
            raise AssertionError(f"unexpected inquiry lookup: {inquiry_id}")
        return self._inquiry


class ExplodingPartSummaryComposer:
    def compose(self, *, facts):  # type: ignore[no-untyped-def]
        raise AssertionError("GET presenter must not call a model-backed composer")


class TrialPresenterDrawingReviewTests(unittest.TestCase):
    def test_scan_thread_review_candidate_reaches_presented_part_summary(self) -> None:
        workspace = TrialWorkspace(
            event_store=InMemoryTrialEventStore(),
            id_factory=lambda: "generated-id",
        )
        attachment = ArchivedAttachmentRef(
            id="attachment-scan-thread",
            filename="scan.png",
            media_type="image/png",
            size_bytes=100,
            sha256=SHA,
            storage_key="accepted/attachment-scan-thread",
        )
        evidence_ref = f"drawing:{SHA}:page:1:bbox:1000,1000,2000,1000"
        evidence = DrawingEvidenceSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            ref=evidence_ref,
            page=1,
            kind="vision",
            excerpt="M5x0.8",
            normalized_bbox=(0.1, 0.1, 0.2, 0.1),
        )
        thread_review = DrawingReviewItemSnapshot(
            id="drawing-review-item:scan-thread",
            review_type=DrawingReviewType.UNCERTAIN,
            code="unverified_visual_candidate",
            severity="warning",
            affected_field="thread",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="drawing-review-candidate:scan-thread",
                    value="scan thread | M5x0.8",
                    confidence=0.90,
                    evidence=(evidence,),
                ),
            ),
            evidence_refs=(evidence_ref,),
        )
        workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-scan-thread",
                customer_ref="customer-001",
                redacted_text="请按扫描图报价",
                received_at=NOW,
                attachments=(attachment,),
                drawing_analyses=(
                    DrawingAnalysisSnapshot(
                        attachment_id=attachment.id,
                        attachment_sha256=attachment.sha256,
                        disposition="review_required",
                        facts=(),
                        blocker_codes=(),
                        parser_version="vision:kimi-k2.6",
                        review_items=(thread_review,),
                    ),
                ),
            )
        )

        payload = TrialPresenter(
            workspace=workspace,
            inquiries=NoInquiries(),
            clock=lambda: NOW,
        ).snapshot()

        inquiry = payload["inquiry"]
        assert isinstance(inquiry, dict)
        part_summary = inquiry["drawing_analyses"][0]["part_summary"]
        threads = next(
            section for section in part_summary["sections"] if section["key"] == "threads"
        )
        self.assertEqual(threads["lines"], ["M5×0.8（待确认）"])

    def test_owner_snapshot_exposes_the_persisted_manufacturing_analysis(self) -> None:
        ids = count(1)
        workspace = TrialWorkspace(
            event_store=InMemoryTrialEventStore(),
            id_factory=lambda: f"generated-{next(ids):03d}",
        )
        receipt = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-manufacturing-presenter",
                customer_ref="customer-001",
                redacted_text="请报价100件。",
                received_at=NOW,
            )
        )
        case = build_inquiry_case_snapshot(
            conversation=workspace.view_conversation(receipt.conversation_id),
            drawing_package=None,
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v1",
            captured_at=NOW,
        )
        analysis = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)
        workspace.record_manufacturing_analysis(analysis)

        presenter = TrialPresenter(
            workspace=workspace,
            inquiries=NoInquiries(),
            clock=lambda: NOW,
        )
        payload = presenter.snapshot()
        refreshed = presenter.snapshot()

        inquiry = payload["inquiry"]
        assert isinstance(inquiry, dict)
        presented = inquiry["manufacturing_analysis"]
        assert isinstance(presented, dict)
        self.assertEqual(presented["id"], analysis.id)
        self.assertEqual(presented["quote_status"], "formal_blocked")
        self.assertEqual(len(presented["cost_drivers"]), 3)
        self.assertIn("recommended_reply", presented)
        self.assertEqual(presented["manual_work_items"][0]["work_type"], "quote_blocker")
        self.assertEqual(presented["owner_action_count"], 0)
        self.assertEqual(
            refreshed["inquiry"]["manufacturing_analysis"]["id"],
            analysis.id,
        )
        quote_workspace = refreshed["inquiry"]["owner_quote_workspace"]
        self.assertEqual(quote_workspace["analysis_id"], analysis.id)
        self.assertEqual(quote_workspace["freshness"], "fresh")
        self.assertIsNone(quote_workspace["suggested_unit_price"])
        self.assertEqual(
            len(quote_workspace["cost_drivers"]),
            len(analysis.cost_drivers),
        )
        self.assertEqual(len(workspace.manufacturing_analysis_history(receipt.conversation_id)), 1)

        newer_receipt = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-manufacturing-presenter-newer",
                customer_ref="customer-001",
                redacted_text="数量改成 200 件。",
                received_at=NOW,
            )
        )
        self.assertEqual(newer_receipt.conversation_id, receipt.conversation_id)
        recomputing = presenter.snapshot(
            conversation_id=receipt.conversation_id
        )["inquiry"]["owner_quote_workspace"]
        self.assertEqual(recomputing["freshness"], "recomputing")
        self.assertFalse(recomputing["can_send_recommended_reply"])

    def test_drawing_presenter_exposes_a_blocked_quote_estimate_without_prices(self) -> None:
        workspace = TrialWorkspace(
            event_store=InMemoryTrialEventStore(),
            id_factory=lambda: "generated-id",
        )
        attachment = ArchivedAttachmentRef(
            id="attachment-quote-estimate",
            filename="drawing.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256=SHA,
            storage_key="accepted/attachment-quote-estimate",
        )
        receipt = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-quote-estimate",
                customer_ref="customer-001",
                redacted_text="Please quote 100 pieces.",
                received_at=NOW,
                attachments=(attachment,),
                drawing_analyses=(
                    DrawingAnalysisSnapshot(
                        attachment_id=attachment.id,
                        attachment_sha256=attachment.sha256,
                        disposition="analyzed",
                        facts=(
                            DrawingFactSnapshot(
                                kind="material",
                                value="6061-T6",
                                confidence=0.99,
                                evidence_ref=f"drawing:{SHA}:page:1:line:1",
                                requires_owner_confirmation=False,
                            ),
                        ),
                        blocker_codes=(),
                        parser_version="fixture-v3",
                    ),
                ),
            )
        )
        workspace.link_inquiry(receipt.conversation_id, "inquiry-quote-estimate")
        inquiry = InquiryView(
            id="inquiry-quote-estimate",
            customer_ref="customer-001",
            source_ref="trial",
            initial_message="Please quote 100 pieces.",
            status=InquiryStatus.RECEIVED,
            version=1,
            created_at=NOW,
            updated_at=NOW,
            attachments=(attachment,),
            requirements=RequirementSet(
                material="6061-T6",
                quantity=100,
                process="CNC 车削",
                tolerance="±0.05 mm",
                surface_treatment="阳极氧化",
            ),
            missing_fields=(),
            risk_assessment=None,
            quote_draft=None,
            quote_history=(),
            formal_quote=None,
            formal_quote_version=None,
            sent_quote_version=None,
            sent_quote_delivery_ref=None,
            customer_acceptance=None,
            production_release=None,
            production_release_revocations=(),
            reviews=(),
            audit_events=(),
            operating_mode=OperatingMode.SIMULATION,
        )
        case = build_inquiry_case_snapshot(
            conversation=workspace.view_conversation(receipt.conversation_id),
            drawing_package=workspace.active_drawing_package_snapshot(
                receipt.conversation_id
            ),
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v1",
            captured_at=NOW,
            inquiry_version=inquiry.version,
            inquiry_input_fingerprint=(
                authoritative_inquiry_input_fingerprint(inquiry)
            ),
        )
        workspace.record_manufacturing_analysis(
            ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)
        )

        payload = TrialPresenter(
            workspace=workspace,
            inquiries=FixedInquiries(inquiry),
            clock=lambda: NOW,
            part_summary_composer=ExplodingPartSummaryComposer(),
        ).snapshot()

        presented_inquiry = payload["inquiry"]
        assert isinstance(presented_inquiry, dict)
        estimate = presented_inquiry["drawing_analyses"][0]["quote_estimate"]
        self.assertEqual(
            set(estimate),
            {
                "currency",
                "quantity",
                "lines",
                "suggested_min_cny",
                "suggested_max_cny",
                "margin_note",
                "missing_inputs",
                "status",
            },
        )
        self.assertEqual(estimate["currency"], "CNY")
        self.assertEqual(estimate["quantity"], 100)
        self.assertEqual(estimate["status"], "blocked")
        self.assertIsNone(estimate["suggested_min_cny"])
        self.assertIsNone(estimate["suggested_max_cny"])
        self.assertIsNone(estimate["margin_note"])
        self.assertEqual(
            [line["key"] for line in estimate["lines"]],
            [
                "material",
                "machine_turning",
                "setup",
                "surface_treatment",
                "inspection",
            ],
        )
        self.assertTrue(
            all(
                line["source"] == "missing"
                and line["amount_per_piece_cny"] is None
                and line["amount_total_cny"] is None
                and set(line)
                == {
                    "key",
                    "label",
                    "amount_per_piece_cny",
                    "amount_total_cny",
                    "source",
                    "note",
                }
                for line in estimate["lines"]
            )
        )
        self.assertEqual(
            presented_inquiry["owner_quote_workspace"]["freshness"],
            "fresh",
        )

        workflow_only_payload = TrialPresenter(
            workspace=workspace,
            inquiries=FixedInquiries(replace(inquiry, version=2)),
            clock=lambda: NOW,
        ).snapshot(conversation_id=receipt.conversation_id)
        self.assertEqual(
            workflow_only_payload["inquiry"]["owner_quote_workspace"]["freshness"],
            "fresh",
        )

        assert inquiry.requirements is not None
        changed_inquiry = replace(
            inquiry,
            version=2,
            requirements=replace(inquiry.requirements, quantity=200),
        )
        stale_payload = TrialPresenter(
            workspace=workspace,
            inquiries=FixedInquiries(changed_inquiry),
            clock=lambda: NOW,
        ).snapshot(conversation_id=receipt.conversation_id)
        self.assertEqual(
            stale_payload["inquiry"]["owner_quote_workspace"]["freshness"],
            "recomputing",
        )
        self.assertFalse(
            stale_payload["inquiry"]["owner_quote_workspace"][
                "can_send_recommended_reply"
            ]
        )
        self.assertEqual(
            estimate["missing_inputs"],
            [
                "毛坯重量",
                "材料审核单价",
                "机时费率确认",
                "预计加工工时",
                "调机费规则",
                "氧化外发价",
                "检验费规则",
                "毛利率与税费口径",
            ],
        )

    def test_unable_quote_review_presents_the_existing_manual_quote_entry(self) -> None:
        ids = count(1)
        workspace = TrialWorkspace(
            event_store=InMemoryTrialEventStore(),
            id_factory=lambda: f"generated-{next(ids):04d}",
        )
        attachment = ArchivedAttachmentRef(
            id="attachment-unable-manual-quote",
            filename="drawing.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256=SHA,
            storage_key="accepted/attachment-unable-manual-quote",
        )
        review = DrawingReviewItemSnapshot(
            id="drawing-review-item:unable-material",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_requires_review",
            severity="warning",
            affected_field="material",
        )
        receipt = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-unable-manual-quote",
                customer_ref="customer-001",
                redacted_text="Please quote this drawing.",
                received_at=NOW,
                attachments=(attachment,),
                drawing_analyses=(
                    DrawingAnalysisSnapshot(
                        attachment_id=attachment.id,
                        attachment_sha256=attachment.sha256,
                        disposition="review_required",
                        facts=(),
                        blocker_codes=(),
                        parser_version="fixture-v3",
                        review_items=(review,),
                    ),
                ),
            )
        )
        workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="decision-unable-manual-quote",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.UNABLE_TO_DETERMINE,
                decided_by="owner-001",
                decided_at=NOW,
            )
        )

        payload = TrialPresenter(
            workspace=workspace,
            inquiries=NoInquiries(),
            clock=lambda: NOW,
        ).snapshot()

        tasks = payload["owner_tasks"]
        assert isinstance(tasks, list)
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["kind"], "manual_quote")
        self.assertEqual(tasks[0]["title"], "录入人工报价")
        self.assertEqual(
            tasks[0]["reason"],
            "图纸关键项无法确定，需老板人工报价。",
        )
        self.assertIn("图纸复核裁决", tasks[0]["evidence_summary"])

    def test_nonquote_review_stays_visible_without_alerting_the_owner(self) -> None:
        workspace = TrialWorkspace(
            event_store=InMemoryTrialEventStore(),
            id_factory=lambda: "generated-id",
        )
        attachment = ArchivedAttachmentRef(
            id="attachment-note-only",
            filename="drawing.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256=SHA,
            storage_key="accepted/attachment-note-only",
        )
        note = DrawingReviewItemSnapshot(
            id="drawing-review-item:note-only",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_requires_review",
            severity="warning",
            affected_field="technical_note",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="drawing-review-candidate:note-only",
                    value="Deburr all sharp edges",
                    confidence=0.77,
                ),
            ),
        )
        workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-note-only",
                customer_ref="customer-001",
                redacted_text="Please quote this drawing.",
                received_at=NOW,
                attachments=(attachment,),
                drawing_analyses=(
                    DrawingAnalysisSnapshot(
                        attachment_id=attachment.id,
                        attachment_sha256=attachment.sha256,
                        disposition="review_required",
                        facts=(),
                        blocker_codes=(),
                        parser_version="fixture-v3",
                        review_items=(note,),
                    ),
                ),
            )
        )

        payload = TrialPresenter(
            workspace=workspace,
            inquiries=NoInquiries(),
            clock=lambda: NOW,
        ).snapshot()

        inquiry = payload["inquiry"]
        assert isinstance(inquiry, dict)
        stored = inquiry["drawing_analyses"][0]
        self.assertEqual(stored["review_items"][0]["id"], note.id)
        self.assertFalse(stored["review_items"][0]["affects_quote"])
        self.assertFalse(stored["review_items"][0]["blocks_quote"])
        self.assertFalse(stored["requires_owner_review"])
        self.assertFalse(payload["inquiries"][0]["has_drawing_review"])

    def test_owner_snapshot_exposes_active_revision_and_compact_history(self) -> None:
        ids = count(1)
        workspace = TrialWorkspace(
            event_store=InMemoryTrialEventStore(),
            id_factory=lambda: f"generated-{next(ids):04d}",
        )
        attachment = ArchivedAttachmentRef(
            id="attachment-revision-001",
            filename="drawing.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256=SHA,
            storage_key="accepted/attachment-revision-001",
        )
        review = DrawingReviewItemSnapshot(
            id="drawing-review-item:material",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_requires_review",
            severity="warning",
            affected_field="material",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="drawing-review-candidate:material-6061",
                    value="6061-T6",
                    confidence=0.81,
                    evidence=(),
                ),
            ),
            evidence_refs=(),
        )
        analysis = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="review_required",
            facts=(),
            blocker_codes=(),
            parser_version="fixture-v3",
            review_items=(review,),
        )
        receipt = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-revision-001",
                customer_ref="customer-001",
                redacted_text="请按图报价",
                received_at=NOW,
                attachments=(attachment,),
                drawing_analyses=(analysis,),
            )
        )
        first_revision = workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="decision-revision-001",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id=review.candidates[0].id,
                decided_by="owner-001",
                decided_at=NOW,
                expected_analysis_revision_id=first_revision.id,
            )
        )
        new_thread_review = DrawingReviewItemSnapshot(
            id="drawing-review-item:thread-m6",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_requires_review",
            severity="warning",
            affected_field="thread",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="drawing-review-candidate:thread-m6",
                    value="M6x1-6H",
                    confidence=0.79,
                    evidence=(),
                ),
            ),
            evidence_refs=(),
        )
        new_nonquote_note = DrawingReviewItemSnapshot(
            id="drawing-review-item:technical-note",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_requires_review",
            severity="warning",
            affected_field="technical_note",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="drawing-review-candidate:technical-note",
                    value="Deburr all sharp edges",
                    confidence=0.77,
                    evidence=(),
                ),
            ),
            evidence_refs=(),
        )
        second_analysis = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="review_required",
            facts=(),
            blocker_codes=(),
            parser_version="fixture-v3",
            review_items=(review, new_thread_review, new_nonquote_note),
        )
        workspace.settle_drawing_reanalysis(
            SettleDrawingReanalysis(
                command_id="settle-revision-002",
                message_id=receipt.message_id,
                source_task_id="drawing-task-002",
                source_report_id="drawing-report-002",
                expected_active_revision_id=first_revision.id,
                analyses=(second_analysis,),
                versions=DrawingAnalysisRevisionVersions(
                    analyzer="analyzer-v2",
                    model="vision-v2",
                    prompt="prompt-v2",
                    verifier="verifier-v2",
                    policy="policy-v2",
                ),
                recorded_at=NOW + timedelta(minutes=1),
            )
        )

        presenter = TrialPresenter(
            workspace=workspace,
            inquiries=NoInquiries(),
            clock=lambda: NOW + timedelta(minutes=1),
        )
        payload = presenter.snapshot()

        inquiry = payload["inquiry"]
        assert isinstance(inquiry, dict)
        active = inquiry["active_drawing_analysis_revision"]
        history = inquiry["drawing_analysis_revision_history"]
        self.assertEqual(active["version"], 2)
        self.assertEqual(active["message_id"], receipt.message_id)
        self.assertEqual(active["source_report_id"], "drawing-report-002")
        self.assertEqual(active["provenance"]["model"], "vision-v2")
        self.assertEqual(active["inherited_count"], 1)
        self.assertEqual(active["invalidated_count"], 0)
        self.assertEqual(active["open_review_count"], 1)
        self.assertEqual([item["version"] for item in history], [1, 2])
        self.assertTrue(history[-1]["is_active"])
        self.assertNotIn("analyses", history[-1])
        self.assertNotIn("facts", history[-1])
        self.assertNotIn("review_items", history[-1])
        self.assertEqual(len(inquiry["drawing_analyses"]), 1)
        historical = presenter.drawing_revision(
            message_id=receipt.message_id,
            revision_id=first_revision.id,
        )
        self.assertIsNone(historical["analyses"][0]["quote_estimate"])

    def test_owner_snapshot_exposes_review_candidates_and_bounded_evidence(self) -> None:
        workspace = TrialWorkspace(
            event_store=InMemoryTrialEventStore(),
            id_factory=lambda: "generated-id",
        )
        attachment = ArchivedAttachmentRef(
            id="attachment-001",
            filename="drawing.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256=SHA,
            storage_key="accepted/attachment-001",
        )
        evidence_ref = f"drawing:{SHA}:page:1:line:8"
        evidence = DrawingEvidenceSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            ref=evidence_ref,
            page=1,
            line=8,
            kind="vision_region",
            excerpt="M42×4-6g",
            normalized_bbox=(0.7, 0.4, 0.1, 0.03),
        )
        review = DrawingReviewItemSnapshot(
            id="drawing-review-item:thread-scope",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_requires_review",
            severity="warning",
            affected_field="thread",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="drawing-review-candidate:thread-m42",
                    value="M42×4-6g",
                    confidence=0.74,
                    evidence=(evidence,),
                ),
            ),
            evidence_refs=(evidence_ref,),
            reason_codes=("same_field_scope_not_proven",),
        )
        analysis = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="review_required",
            facts=(
                DrawingFactSnapshot(
                    kind="thread",
                    value="M6x1-6H",
                    confidence=0.99,
                    evidence_ref=evidence_ref,
                    requires_owner_confirmation=False,
                    evidence=evidence,
                    subject_ref="feature:left-hole",
                    subject_label="left hole",
                ),
            ),
            blocker_codes=(),
            parser_version="fixture-v2",
            review_items=(review,),
        )
        workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-001",
                customer_ref="customer-001",
                redacted_text="请按图报价",
                received_at=NOW,
                attachments=(attachment,),
                drawing_analyses=(analysis,),
            )
        )

        payload = TrialPresenter(
            workspace=workspace,
            inquiries=NoInquiries(),
            clock=lambda: NOW,
        ).snapshot()

        inquiry = payload["inquiry"]
        assert isinstance(inquiry, dict)
        stored = inquiry["drawing_analyses"][0]
        self.assertEqual(stored["schema_version"], 3)
        self.assertEqual(stored["facts"][0]["subject_ref"], "feature:left-hole")
        self.assertEqual(stored["facts"][0]["subject_label"], "left hole")
        self.assertEqual(stored["review_items"][0]["id"], review.id)
        self.assertEqual(
            stored["review_items"][0]["candidates"][0]["value"],
            "M42×4-6g",
        )
        self.assertEqual(
            stored["review_items"][0]["candidates"][0]["evidence"][0]["excerpt"],
            "M42×4-6g",
        )
        self.assertEqual(
            stored["review_items"][0]["candidates"][0]["evidence"][0][
                "attachment_id"
            ],
            attachment.id,
        )
        self.assertEqual(
            stored["review_items"][0]["candidates"][0]["evidence"][0][
                "attachment_sha256"
            ],
            attachment.sha256,
        )
        self.assertEqual(
            stored["review_items"][0]["reason_codes"],
            ["same_field_scope_not_proven"],
        )
        self.assertTrue(stored["review_items"][0]["affects_quote"])
        self.assertTrue(stored["review_items"][0]["blocks_quote"])
        self.assertTrue(payload["inquiries"][0]["has_drawing_review"])

        workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="decision-command-001",
                message_id=payload["inquiry"]["messages"][0]["id"],
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id="drawing-review-candidate:thread-m42",
                decided_by="owner-001",
                decided_at=NOW,
                note="已对照图纸确认",
            )
        )

        decided_payload = TrialPresenter(
            workspace=workspace,
            inquiries=NoInquiries(),
            clock=lambda: NOW,
        ).snapshot()
        decided_inquiry = decided_payload["inquiry"]
        assert isinstance(decided_inquiry, dict)
        decided_item = decided_inquiry["drawing_analyses"][0]["review_items"][0]
        self.assertEqual(decided_item["state"], "resolved")
        self.assertFalse(decided_item["blocks_quote"])
        self.assertEqual(decided_item["current_decision"]["action"], "choose")
        self.assertEqual(
            decided_item["current_decision"]["resolved_value"],
            "M42×4-6g",
        )
        self.assertEqual(len(decided_item["decision_history"]), 1)
        self.assertFalse(
            decided_inquiry["drawing_analyses"][0]["requires_owner_review"]
        )
        decided_summary = decided_inquiry["drawing_analyses"][0]["part_summary"]
        decided_threads = next(
            section
            for section in decided_summary["sections"]
            if section["key"] == "threads"
        )
        self.assertEqual(
            decided_threads["lines"],
            ["M42×4-6g", "M6x1-6H"],
        )
        self.assertFalse(decided_payload["inquiries"][0]["has_drawing_review"])


if __name__ == "__main__":
    unittest.main()
