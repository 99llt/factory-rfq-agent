from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime

from factory_rfq.api.owner_quote_workspace import (
    CostDataCompleteness,
    QuoteEstimate,
    QuoteIssueKey,
    WorkspaceFreshness,
    WorkspaceProjectionState,
    project_owner_quote_workspace,
)
from factory_rfq.manufacturing import (
    ManualWorkItem,
    ManualWorkState,
    ManualWorkType,
    ManufacturingAnalysisSnapshot,
    ManufacturingCostDriver,
    ManufacturingProcessStep,
    ManufacturingRisk,
    QuoteAnalysisStatus,
)

NOW = datetime(2026, 7, 22, 12, 0, tzinfo=UTC)


def _analysis() -> ManufacturingAnalysisSnapshot:
    return ManufacturingAnalysisSnapshot(
        id="manufacturing-001",
        conversation_id="conversation-001",
        inquiry_id="inquiry-001",
        case_fingerprint="a" * 64,
        module_version="manufacturing-v1",
        knowledge_version="knowledge-v1",
        created_at=NOW,
        core_conclusions=("6061 铝合金车铣复合件。",),
        process_route=(
            ManufacturingProcessStep(
                key="turning",
                label="CNC车削",
                basis="回转主体",
            ),
            ManufacturingProcessStep(
                key="milling",
                label="四轴铣削",
                basis="周向槽孔",
            ),
        ),
        cost_drivers=(
            ManufacturingCostDriver(
                key="material",
                label="材料与毛坯",
                reason="6061-T6 圆棒",
                impact="medium",
            ),
            ManufacturingCostDriver(
                key="machine_time",
                label="车铣机时",
                reason="两次装夹",
                impact="high",
            ),
            ManufacturingCostDriver(
                key="quality",
                label="检测",
                reason="关键公差检测",
                impact="high",
            ),
        ),
        risks=(),
        missing_inputs=("材料审核单价", "预计加工工时"),
        customer_questions=(),
        internal_reviews=(),
        auto_handled=("图号和比例已自动处理",),
        quote_status=QuoteAnalysisStatus.PRELIMINARY_READY,
        recommended_reply="图纸已经分析完成，我们正在核算成本。",
        evidence_refs=("drawing:material",),
    )


class OwnerQuoteWorkspaceTests(unittest.TestCase):
    def test_missing_cost_data_never_produces_price_or_margin(self) -> None:
        workspace = project_owner_quote_workspace(_analysis())

        self.assertEqual(workspace.quote_status, QuoteAnalysisStatus.PRELIMINARY_READY)
        self.assertEqual(workspace.currency, "CNY")
        self.assertIsNone(workspace.suggested_unit_price)
        self.assertIsNone(workspace.suggested_total_price)
        self.assertIsNone(workspace.target_margin_rate)
        self.assertIsNone(workspace.expected_margin_rate)
        self.assertEqual(workspace.process_summary, "CNC车削 → 四轴铣削")

    def test_quote_issue_key_is_normalized_order_independent_and_change_sensitive(self) -> None:
        first = QuoteIssueKey.from_parts(
            field="THREAD",
            candidate_values=("M42 × 4", "M2.5"),
            subject_ref=" Main Hole ",
            impact_code="SPECIAL_THREAD",
        )
        equivalent = QuoteIssueKey.from_parts(
            field="thread",
            candidate_values=("m2.5", "m42 x 4"),
            subject_ref="main   hole",
            impact_code="special_thread",
        )

        self.assertEqual(first, equivalent)
        self.assertNotEqual(
            first,
            QuoteIssueKey.from_parts(
                field="thread",
                candidate_values=("M42 x 4", "M3"),
                subject_ref="main hole",
                impact_code="special_thread",
            ),
        )
        self.assertNotEqual(
            first,
            QuoteIssueKey.from_parts(
                field="thread",
                candidate_values=("M42 x 4", "M2.5"),
                subject_ref="side hole",
                impact_code="special_thread",
            ),
        )

    def test_workspace_keeps_complete_sorted_business_lists(self) -> None:
        risks = tuple(
            ManufacturingRisk(
                key=f"risk-{index}",
                title=f"风险 {index}",
                why_important=f"原因 {index}",
                impact="报价与生产",
                handling=f"处理 {index}",
                severity=severity,
            )
            for index, severity in enumerate(
                ("low", "high", "medium", "high", "low"),
                start=1,
            )
        )
        blockers = tuple(
            ManualWorkItem(
                key=f"blocker-{index}",
                work_type=ManualWorkType.QUOTE_BLOCKER,
                title=f"阻塞 {index}",
                detail=f"报价条件 {index} 未解决",
                priority=priority,
                owner_action_required=True,
                state=ManualWorkState.OPEN,
            )
            for index, priority in enumerate((20, 90, 40, 70), start=1)
        )
        analysis = replace(
            _analysis(),
            risks=risks,
            customer_questions=("请确认数量。", "请确认交期。"),
            internal_reviews=("复核A", "复核B", "复核C", "复核D"),
            manual_work_items=blockers,
        )

        workspace = project_owner_quote_workspace(analysis)

        self.assertEqual(len(workspace.cost_drivers), 3)
        self.assertEqual(len(workspace.risks), 5)
        self.assertEqual(len(workspace.quote_blockers), 4)
        self.assertEqual(len(workspace.customer_questions), 1)
        self.assertEqual(len(workspace.internal_reviews), 1)
        self.assertIn("确认数量", workspace.customer_questions[0].detail)
        self.assertIn("确认交期", workspace.customer_questions[0].detail)
        for review in ("复核A", "复核B", "复核C", "复核D"):
            self.assertIn(review, workspace.internal_reviews[0].detail)
        self.assertEqual(
            [item.source_key for item in workspace.quote_blockers],
            ["blocker-2", "blocker-4", "blocker-3", "blocker-1"],
        )
        self.assertEqual(
            [item.source_key for item in workspace.risks],
            ["risk-2", "risk-4", "risk-3", "risk-1", "risk-5"],
        )

    def test_customer_question_status_comes_from_persisted_sent_keys(self) -> None:
        questions = (
            ManualWorkItem(
                key="customer-question:drawing-weight-unit:abc",
                work_type=ManualWorkType.CUSTOMER_QUESTION,
                title="向客户补充确认",
                detail="请确认重量单位。",
                priority=70,
                owner_action_required=False,
                state=ManualWorkState.OPEN,
                affected_field="weight_unit",
            ),
            ManualWorkItem(
                key="customer-question:drawing-thread-spec:def",
                work_type=ManualWorkType.CUSTOMER_QUESTION,
                title="向客户补充确认",
                detail="请确认螺纹深度。",
                priority=69,
                owner_action_required=False,
                state=ManualWorkState.OPEN,
                affected_field="thread",
            ),
        )
        analysis = replace(
            _analysis(),
            customer_questions=tuple(item.detail for item in questions),
            manual_work_items=questions,
            recommended_reply="请确认重量单位。请确认螺纹深度。",
        )

        pending = project_owner_quote_workspace(analysis)
        waiting = project_owner_quote_workspace(
            analysis,
            state=WorkspaceProjectionState(
                current_case_fingerprint=analysis.case_fingerprint,
                sent_customer_question_keys=tuple(item.key for item in questions),
            ),
        )

        self.assertEqual(pending.customer_questions[0].status.value, "pending_send")
        self.assertEqual(waiting.customer_questions[0].status.value, "waiting_customer")
        self.assertEqual(
            pending.recommended_reply_question_keys,
            tuple(item.key for item in questions),
        )
        self.assertEqual(waiting.recommended_reply_question_keys, ())
        self.assertTrue(pending.can_send_recommended_reply)
        self.assertFalse(waiting.can_send_recommended_reply)

    def test_recommended_reply_advances_to_the_next_unsent_question_batch(
        self,
    ) -> None:
        questions = tuple(
            ManualWorkItem(
                key=f"customer-question:{index}",
                work_type=ManualWorkType.CUSTOMER_QUESTION,
                title="向客户补充确认",
                detail=f"请确认问题 {index}。",
                priority=70 - index,
                owner_action_required=False,
                state=ManualWorkState.OPEN,
            )
            for index in range(1, 4)
        )
        analysis = replace(
            _analysis(),
            customer_questions=tuple(item.detail for item in questions),
            manual_work_items=questions,
            recommended_reply=questions[0].detail + questions[1].detail,
        )

        workspace = project_owner_quote_workspace(
            analysis,
            state=WorkspaceProjectionState(
                current_case_fingerprint=analysis.case_fingerprint,
                sent_customer_question_keys=(questions[0].key, questions[1].key),
            ),
        )

        self.assertEqual(
            workspace.recommended_reply_question_keys,
            (questions[2].key,),
        )
        self.assertIn(questions[2].detail, workspace.recommended_reply)
        self.assertNotIn(questions[0].detail, workspace.recommended_reply)
        self.assertNotIn(questions[1].detail, workspace.recommended_reply)
        self.assertTrue(workspace.can_send_recommended_reply)

    def test_resolved_internal_work_is_removed_and_readiness_is_recomputed(self) -> None:
        internal_work = ManualWorkItem(
            key="internal-engineering:thread-gauge",
            work_type=ManualWorkType.INTERNAL_ENGINEERING,
            title="内部工程复核",
            detail="确认特殊螺纹刀具与检测方式",
            priority=80,
            owner_action_required=True,
            state=ManualWorkState.OPEN,
        )
        analysis = replace(
            _analysis(),
            missing_inputs=(),
            internal_reviews=(internal_work.detail,),
            manual_work_items=(internal_work,),
            quote_status=QuoteAnalysisStatus.PRELIMINARY_READY,
        )

        before = project_owner_quote_workspace(analysis)
        after = project_owner_quote_workspace(
            analysis,
            resolved_manual_work_keys=(internal_work.key,),
        )

        self.assertEqual(before.internal_reviews[0].source_keys, (internal_work.key,))
        self.assertEqual(after.internal_reviews, ())
        self.assertEqual(after.next_actions, ())
        self.assertEqual(after.quote_status, QuoteAnalysisStatus.FORMAL_READY)

    def test_same_quote_issue_merges_evidence_instead_of_creating_duplicates(self) -> None:
        shared = {
            "work_type": ManualWorkType.QUOTE_BLOCKER,
            "title": "特殊螺纹待确认",
            "detail": "M42×4(P1)-6g 的定义尚未确认",
            "priority": 100,
            "owner_action_required": True,
            "state": ManualWorkState.OPEN,
        }
        analysis = replace(
            _analysis(),
            manual_work_items=(
                ManualWorkItem(
                    key="ocr-thread-review",
                    evidence_refs=("drawing:ocr:thread",),
                    **shared,
                ),
                ManualWorkItem(
                    key="vision-thread-review",
                    evidence_refs=("drawing:vision:thread",),
                    **shared,
                ),
            ),
        )

        workspace = project_owner_quote_workspace(analysis)

        self.assertEqual(len(workspace.quote_blockers), 1)
        self.assertEqual(
            workspace.quote_blockers[0].evidence_refs,
            ("drawing:ocr:thread", "drawing:vision:thread"),
        )

    def test_same_field_and_value_on_different_subjects_remain_separate_blockers(self) -> None:
        shared = {
            "work_type": ManualWorkType.QUOTE_BLOCKER,
            "title": "螺纹待确认",
            "detail": "M6-6H",
            "priority": 100,
            "owner_action_required": True,
            "state": ManualWorkState.OPEN,
            "affected_field": "thread",
            "candidate_values": ("M6-6H",),
        }
        analysis = replace(
            _analysis(),
            manual_work_items=(
                ManualWorkItem(
                    key="thread-main",
                    subject_ref="main-hole",
                    **shared,
                ),
                ManualWorkItem(
                    key="thread-side",
                    subject_ref="side-hole",
                    **shared,
                ),
            ),
        )

        workspace = project_owner_quote_workspace(analysis)

        self.assertEqual(len(workspace.quote_blockers), 2)
        self.assertNotEqual(
            workspace.quote_blockers[0].issue_key,
            workspace.quote_blockers[1].issue_key,
        )

    def test_drawing_review_noise_is_hidden_and_real_blockers_are_business_grouped(self) -> None:
        raw_dimension_text = (
            "unresolved_annotation: dimension text cluster | nominal 39.5 | deviation 0.1"
        )
        analysis = replace(
            _analysis(),
            manual_work_items=(
                ManualWorkItem(
                    key="quote-blocker:drawing-review:noise",
                    work_type=ManualWorkType.QUOTE_BLOCKER,
                    title="报价关键图纸项待确认",
                    detail=raw_dimension_text,
                    priority=100,
                    owner_action_required=True,
                    state=ManualWorkState.OPEN,
                    affected_field="unresolved_annotation",
                    candidate_values=(raw_dimension_text,),
                    evidence_refs=("drawing:noise",),
                ),
                ManualWorkItem(
                    key="quote-blocker:drawing-review:model",
                    work_type=ManualWorkType.QUOTE_BLOCKER,
                    title="报价关键图纸项待确认",
                    detail="drawing_requires_3d_model 尚无可安全采用的候选值。",
                    priority=100,
                    owner_action_required=True,
                    state=ManualWorkState.OPEN,
                    affected_field="drawing_requires_3d_model",
                    evidence_refs=("drawing:model",),
                ),
                ManualWorkItem(
                    key="quote-blocker:drawing-review:unit",
                    work_type=ManualWorkType.QUOTE_BLOCKER,
                    title="报价关键图纸项待确认",
                    detail="drawing_unit_not_declared 尚无可安全采用的候选值。",
                    priority=100,
                    owner_action_required=True,
                    state=ManualWorkState.OPEN,
                    affected_field="drawing_unit_not_declared",
                    evidence_refs=("drawing:unit",),
                ),
                ManualWorkItem(
                    key="quote-blocker:drawing-review:thread",
                    work_type=ManualWorkType.QUOTE_BLOCKER,
                    title="报价关键图纸项待确认",
                    detail="thread: raw OCR candidate A / raw OCR candidate B",
                    priority=100,
                    owner_action_required=True,
                    state=ManualWorkState.OPEN,
                    affected_field="thread",
                    candidate_values=("raw OCR candidate A", "raw OCR candidate B"),
                    evidence_refs=("drawing:thread",),
                ),
                ManualWorkItem(
                    key="quote-blocker:drawing-review:surface",
                    work_type=ManualWorkType.QUOTE_BLOCKER,
                    title="报价关键图纸项待确认",
                    detail="surface_treatment: raw OCR process note",
                    priority=100,
                    owner_action_required=True,
                    state=ManualWorkState.OPEN,
                    affected_field="surface_treatment",
                    candidate_values=("raw OCR process note",),
                    evidence_refs=("drawing:surface",),
                ),
            ),
        )

        workspace = project_owner_quote_workspace(analysis)

        self.assertEqual(
            {item.title for item in workspace.quote_blockers},
            {"还缺客户资料", "关键工艺要求待集中复核"},
        )
        default_copy = " ".join(
            (
                *(item.title for item in workspace.quote_blockers),
                *(item.detail for item in workspace.quote_blockers),
                *(item.title for item in workspace.next_actions),
                *(item.detail for item in workspace.next_actions),
            )
        )
        for technical_token in (
            "unresolved_annotation",
            "dimension text cluster",
            "drawing_requires_3d_model",
            "raw OCR",
        ):
            self.assertNotIn(technical_token, default_copy)
        self.assertFalse(
            {item.issue_key for item in workspace.quote_blockers}
            & {item.issue_key for item in workspace.next_actions}
        )

    def test_duplicate_cost_and_risk_records_merge_all_evidence(self) -> None:
        material = ManufacturingCostDriver(
            key="material",
            label="材料与毛坯",
            reason="6061-T6 圆棒",
            impact="medium",
            evidence_refs=("drawing:ocr:material",),
        )
        quality = ManufacturingCostDriver(
            key="quality",
            label="检测",
            reason="关键公差检测",
            impact="high",
        )
        risk = ManufacturingRisk(
            key="thread_fit",
            title="阳极后螺纹可能变紧",
            why_important="膜厚改变有效尺寸",
            impact="报价与质量",
            handling="确认遮蔽和通止规方案",
            severity="high",
            evidence_refs=("drawing:ocr:thread",),
        )
        analysis = replace(
            _analysis(),
            cost_drivers=(
                material,
                replace(material, evidence_refs=("drawing:vision:material",)),
                quality,
            ),
            risks=(
                risk,
                replace(risk, evidence_refs=("drawing:vision:thread",)),
            ),
        )

        workspace = project_owner_quote_workspace(analysis)

        self.assertEqual(len(workspace.cost_drivers), 2)
        self.assertEqual(
            next(
                item for item in workspace.cost_drivers if item.source_key == "material"
            ).evidence_refs,
            ("drawing:ocr:material", "drawing:vision:material"),
        )
        self.assertEqual(len(workspace.risks), 1)
        self.assertEqual(
            workspace.risks[0].evidence_refs,
            ("drawing:ocr:thread", "drawing:vision:thread"),
        )

    def test_duplicate_customer_and_internal_actions_share_one_issue_key(self) -> None:
        workspace = project_owner_quote_workspace(
            replace(
                _analysis(),
                customer_questions=("请确认交期。", "请确认交期。"),
                internal_reviews=("复核检测能力", "复核检测能力"),
            )
        )

        self.assertEqual(len(workspace.customer_questions), 1)
        self.assertEqual(len(workspace.internal_reviews), 1)
        self.assertEqual(len(workspace.next_actions), 2)

    def test_customer_and_internal_actions_are_grouped_without_parent_blocker_duplicates(
        self,
    ) -> None:
        customer_blocker = ManualWorkItem(
            key="quote-blocker:customer-input",
            work_type=ManualWorkType.QUOTE_BLOCKER,
            title="报价条件尚未齐全",
            detail="等待客户补充：STEP模型、硬质阳极膜厚",
            priority=100,
            owner_action_required=False,
            state=ManualWorkState.OPEN,
        )
        analysis = replace(
            _analysis(),
            customer_questions=(
                "请提供与当前图纸版本一致的 STEP 模型。",
                "请确认硬质阳极的膜厚要求。",
            ),
            internal_reviews=(
                "确认 M42×4(P1) 的螺纹定义、刀具与检测方式",
                "确认阳极前螺纹预留量、遮蔽和通止规方案",
            ),
            manual_work_items=(customer_blocker,),
        )

        workspace = project_owner_quote_workspace(analysis)

        self.assertEqual(len(workspace.customer_questions), 1)
        self.assertEqual(len(workspace.internal_reviews), 1)
        self.assertEqual(len(workspace.next_actions), 2)
        self.assertEqual(len(workspace.quote_blockers), 1)
        self.assertEqual(
            workspace.quote_blockers[0].issue_key,
            workspace.customer_questions[0].issue_key,
        )
        self.assertIn("STEP", workspace.customer_questions[0].detail)
        self.assertIn("膜厚", workspace.customer_questions[0].detail)
        self.assertIn("M42", workspace.internal_reviews[0].detail)
        self.assertIn("预留量", workspace.internal_reviews[0].detail)

    def test_drawing_customer_blocker_is_not_repeated_when_reply_already_asks_for_it(
        self,
    ) -> None:
        drawing_step_blocker = ManualWorkItem(
            key="quote-blocker:drawing-review:step-model",
            work_type=ManualWorkType.QUOTE_BLOCKER,
            title="报价关键图纸项待确认",
            detail="drawing_requires_3d_model 尚无可安全采用的候选值",
            priority=100,
            owner_action_required=True,
            state=ManualWorkState.OPEN,
            affected_field="drawing_requires_3d_model",
            evidence_refs=("drawing:step-note",),
        )
        workspace = project_owner_quote_workspace(
            replace(
                _analysis(),
                customer_questions=("请提供与当前图纸版本一致的 STEP 模型。",),
                manual_work_items=(drawing_step_blocker,),
            )
        )

        self.assertEqual(len(workspace.customer_questions), 1)
        self.assertEqual(len(workspace.quote_blockers), 1)
        self.assertEqual(
            workspace.quote_blockers[0].issue_key,
            workspace.customer_questions[0].issue_key,
        )
        self.assertEqual(workspace.quote_blockers[0].priority, 100)
        self.assertEqual(len(workspace.next_actions), 1)
        self.assertIn("STEP", workspace.next_actions[0].detail)

    def test_grouped_work_issue_key_changes_when_subject_scope_changes(self) -> None:
        def projected(subject_ref: str):
            item = ManualWorkItem(
                key=f"internal-engineering:{subject_ref}",
                work_type=ManualWorkType.INTERNAL_ENGINEERING,
                title="内部工程复核",
                detail="确认螺纹检测方案",
                priority=80,
                owner_action_required=True,
                state=ManualWorkState.OPEN,
                subject_ref=subject_ref,
            )
            return project_owner_quote_workspace(
                replace(
                    _analysis(),
                    internal_reviews=(item.detail,),
                    manual_work_items=(item,),
                )
            ).internal_reviews[0]

        self.assertNotEqual(
            projected("main-thread").issue_key,
            projected("side-thread").issue_key,
        )

    def test_drawing_engineering_blocker_folds_internal_review_into_one_todo(
        self,
    ) -> None:
        drawing_blocker = ManualWorkItem(
            key="quote-blocker:drawing-review:thread",
            work_type=ManualWorkType.QUOTE_BLOCKER,
            title="报价关键图纸项待确认",
            detail="thread：M42×4(P1)-6g",
            priority=100,
            owner_action_required=True,
            state=ManualWorkState.OPEN,
            affected_field="thread",
        )
        internal = ManualWorkItem(
            key="internal-engineering:thread-gauge",
            work_type=ManualWorkType.INTERNAL_ENGINEERING,
            title="内部工程复核",
            detail="确认特殊螺纹刀具与检测方式",
            priority=80,
            owner_action_required=True,
            state=ManualWorkState.OPEN,
        )

        workspace = project_owner_quote_workspace(
            replace(
                _analysis(),
                internal_reviews=(internal.detail,),
                manual_work_items=(drawing_blocker, internal),
            )
        )

        self.assertEqual(len(workspace.quote_blockers), 1)
        self.assertEqual(workspace.internal_reviews, ())
        self.assertEqual(workspace.next_actions, ())
        self.assertIn(internal.detail, workspace.quote_blockers[0].detail)

    def test_folded_engineering_issue_key_keeps_internal_subject_scope(self) -> None:
        drawing_blocker = ManualWorkItem(
            key="quote-blocker:drawing-review:thread",
            work_type=ManualWorkType.QUOTE_BLOCKER,
            title="报价关键图纸项待确认",
            detail="thread 尚需核对",
            priority=100,
            owner_action_required=True,
            state=ManualWorkState.OPEN,
            affected_field="thread",
        )

        def projected(subject_ref: str):
            internal = ManualWorkItem(
                key=f"internal-engineering:{subject_ref}",
                work_type=ManualWorkType.INTERNAL_ENGINEERING,
                title="内部工程复核",
                detail="确认螺纹检测方案",
                priority=80,
                owner_action_required=True,
                state=ManualWorkState.OPEN,
                subject_ref=subject_ref,
            )
            return project_owner_quote_workspace(
                replace(
                    _analysis(),
                    internal_reviews=(internal.detail,),
                    manual_work_items=(drawing_blocker, internal),
                )
            ).quote_blockers[0]

        self.assertNotEqual(
            projected("main-thread").issue_key,
            projected("side-thread").issue_key,
        )

    def test_partial_cost_estimate_cannot_leak_unreliable_price_or_margin(self) -> None:
        estimate = QuoteEstimate(
            case_fingerprint="a" * 64,
            quantity=100,
            currency="CNY",
            suggested_unit_price=88.0,
            suggested_total_price=8800.0,
            target_margin_rate=0.3,
            expected_margin_rate=0.24,
            cost_data_completeness=CostDataCompleteness.PARTIAL,
        )

        workspace = project_owner_quote_workspace(_analysis(), estimate)

        self.assertEqual(workspace.quantity, 100)
        self.assertEqual(workspace.cost_data_completeness, CostDataCompleteness.PARTIAL)
        self.assertIsNone(workspace.suggested_unit_price)
        self.assertIsNone(workspace.suggested_total_price)
        self.assertIsNone(workspace.target_margin_rate)
        self.assertIsNone(workspace.expected_margin_rate)

    def test_complete_persisted_cost_estimate_is_exposed_without_recalculation(self) -> None:
        estimate = QuoteEstimate(
            case_fingerprint="a" * 64,
            quantity=100,
            currency="CNY",
            suggested_unit_price=88.0,
            suggested_total_price=8800.0,
            target_margin_rate=0.3,
            expected_margin_rate=0.24,
            cost_data_completeness=CostDataCompleteness.COMPLETE,
        )

        workspace = project_owner_quote_workspace(_analysis(), estimate)

        self.assertEqual(workspace.suggested_unit_price, 88.0)
        self.assertEqual(workspace.suggested_total_price, 8800.0)
        self.assertEqual(workspace.target_margin_rate, 0.3)
        self.assertEqual(workspace.expected_margin_rate, 0.24)

    def test_changed_input_marks_workspace_stale_and_disables_actions(self) -> None:
        estimate = QuoteEstimate(
            case_fingerprint="a" * 64,
            quantity=100,
            suggested_unit_price=88.0,
            suggested_total_price=8800.0,
            target_margin_rate=0.3,
            expected_margin_rate=0.24,
            cost_data_completeness=CostDataCompleteness.COMPLETE,
        )
        state = WorkspaceProjectionState(current_case_fingerprint="b" * 64)

        workspace = project_owner_quote_workspace(_analysis(), estimate, state=state)

        self.assertEqual(workspace.freshness, WorkspaceFreshness.STALE)
        self.assertIn("输入", workspace.freshness_reason or "")
        self.assertFalse(workspace.can_send_recommended_reply)
        self.assertFalse(workspace.can_generate_quote)
        self.assertFalse(workspace.can_approve_quote)
        self.assertIsNone(workspace.suggested_unit_price)

    def test_recomputing_state_is_visible_without_running_analysis(self) -> None:
        workspace = project_owner_quote_workspace(
            _analysis(),
            state=WorkspaceProjectionState(
                current_case_fingerprint="b" * 64,
                recomputing=True,
                reason="图纸新版本正在重新分析",
            ),
        )

        self.assertEqual(workspace.freshness, WorkspaceFreshness.RECOMPUTING)
        self.assertEqual(workspace.freshness_reason, "图纸新版本正在重新分析")
        self.assertFalse(workspace.can_send_recommended_reply)

    def test_delivery_effect_is_visible_even_without_a_price_estimate(self) -> None:
        delivery_risk = ManufacturingRisk(
            key="delivery_capacity",
            title="15天交期存在加急风险",
            why_important="表面处理需要外发并占用交付周期",
            impact="报价与交期",
            handling="确认机台和氧化供应商产能",
            severity="high",
            evidence_refs=("message:delivery",),
        )

        workspace = project_owner_quote_workspace(replace(_analysis(), risks=(delivery_risk,)))

        self.assertIn("15天交期", workspace.delivery_impact)
        self.assertIn("确认机台和氧化供应商产能", workspace.delivery_impact)

    def test_workspace_exposes_identity_reply_actions_and_trace_counts(self) -> None:
        analysis = replace(
            _analysis(),
            customer_questions=("请确认数量。",),
            internal_reviews=("复核特殊螺纹", "复核检测能力"),
        )

        workspace = project_owner_quote_workspace(analysis)

        self.assertEqual(workspace.conversation_id, "conversation-001")
        self.assertEqual(workspace.inquiry_id, "inquiry-001")
        self.assertEqual(workspace.core_conclusions, analysis.core_conclusions)
        self.assertEqual(workspace.missing_inputs, analysis.missing_inputs)
        self.assertEqual(workspace.recommended_reply, analysis.recommended_reply)
        self.assertEqual(len(workspace.next_actions), 2)
        self.assertTrue(workspace.technical_trace.available)
        self.assertEqual(
            dict(workspace.technical_trace.counts),
            {
                "evidence": 1,
                "process_steps": 2,
                "cost_drivers": 3,
                "risks": 0,
                "manual_work_items": 0,
                "customer_questions": 1,
                "internal_reviews": 2,
                "auto_handled": 1,
            },
        )


if __name__ == "__main__":
    unittest.main()
