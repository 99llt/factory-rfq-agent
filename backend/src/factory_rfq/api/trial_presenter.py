"""Stable read model for the local RFQ trial console.

The presenter joins append-only trial observations with the authoritative inquiry
view.  It never writes either model and deliberately returns plain snake_case
data so HTTP and future channel adapters share one contract.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from math import ceil
from typing import Protocol

from factory_rfq.api.drawing_quote_presenter import present_drawing_quote_estimate
from factory_rfq.api.owner_quote_workspace import (
    CostDataCompleteness,
    OwnerQuoteIssue,
    OwnerQuoteWorkspace,
    QuoteEstimate,
    WorkspaceProjectionState,
    project_owner_quote_workspace,
)
from factory_rfq.application.inquiry_module import InquiryNotFound
from factory_rfq.domain.model import InquiryStatus, InquiryView, RequirementSet
from factory_rfq.drawing.part_summary import (
    PartSummaryCandidate,
    PartSummaryCard,
    build_quote_part_summary,
)
from factory_rfq.drawing.part_summary_ai import PartSummaryComposer
from factory_rfq.manufacturing import ManufacturingAnalysisSnapshot
from factory_rfq.trial.contracts import (
    AgentNode,
    AgentRun,
    AgentRunStatus,
    AgentRunView,
    ConversationView,
    DrawingAnalysisRevision,
    DrawingAnalysisSnapshot,
    DrawingCustomerConfirmation,
    DrawingReviewCarryForwardEvaluation,
    DrawingReviewCarryForwardStatus,
    DrawingReviewDecision,
    EvaluationVerdict,
    InboundChannel,
    OwnerTask,
    OwnerTaskKind,
    OwnerTaskStatus,
    WorkStatus,
)
from factory_rfq.trial.drawing_review_policy import (
    DrawingReviewState,
    drawing_analysis_requires_owner_review,
    drawing_review_items,
    effective_drawing_facts,
    resolve_drawing_reviews,
)
from factory_rfq.trial.flow import active_drawing_package, authoritative_owner_task_id
from factory_rfq.trial.inquiry_case import authoritative_inquiry_input_fingerprint
from factory_rfq.trial.workspace import TrialWorkspace


class InquiryReader(Protocol):
    def get(self, inquiry_id: str) -> InquiryView: ...


_NODE_LABELS = {
    "work_claimed": "Worker 领取任务",
    "authoritative_inquiry_linked": "关联正式询单",
    "drawing_analysis_completed": "图纸解析与证据提取",
    "drawing_context_reused": "复用老板已确认的图纸要求",
    "drawing_context_pending": "等待当前图纸包完成分析",
    "drawing_context_frozen": "冻结本次图纸与老板裁决输入",
    "inquiry_case_snapshot_frozen": "冻结统一询盘状态",
    "manufacturing_analysis_completed": "生成制造分析结论",
    "conversation_context_assembled": "组装会话上下文",
    "customer_message_received": "接收客户消息",
    "input_risk_evaluated": "输入风险检查",
    "drawing_context_validated": "校验图纸候选上下文",
    "model_input_minimized": "最小化模型上下文",
    "model_requested": "请求模型",
    "model_completed": "模型完成",
    "model_response_validated": "校验结构化结果",
    "factory_tool_route_evaluated": "判断是否查询工厂资料",
    "factory_tool_requested": "查询工厂资料",
    "factory_tool_completed": "工厂资料返回",
    "factory_tool_result_validated": "校验工厂资料证据",
    "send_policy_evaluated": "发送政策检查",
    "conversation_outcome_produced": "生成会话结果",
    "test_channel_response_committed": "提交测试渠道回复",
    "worker_failed": "Worker 失败收口",
}

_NODE_BUSINESS_SUMMARIES = {
    "work_claimed": "专用 Worker 已幂等领取本条消息，没有在浏览器内直接运行 Agent。",
    "authoritative_inquiry_linked": "测试会话已关联真实询单状态机，后续写入仍受业务门禁约束。",
    "drawing_analysis_completed": (
        "读取已归档图纸，记录候选字段、阻塞原因和可追溯证据，不直接写入报价。"
    ),
    "drawing_context_reused": (
        "后续文字消息继续使用当前有效图纸包及老板裁决，无需重复解析图纸。"
    ),
    "drawing_context_pending": "当前最新图纸仍在解析，旧图纸不会冒充当前报价依据。",
    "drawing_context_frozen": (
        "记录本次 Agent 实际读取的图纸版本和裁决编号，历史重放不会读取未来决策。"
    ),
    "inquiry_case_snapshot_frozen": (
        "把最新客户补充、有效图纸版本和老板裁决合成同一份带指纹的输入。"
    ),
    "manufacturing_analysis_completed": (
        "把图纸事实压缩为工艺、成本驱动、风险、缺失项和报价准备状态。"
    ),
    "conversation_context_assembled": "汇总最近四轮消息、候选历史和澄清次数供本次判断。",
    "customer_message_received": "客户原话已进入受控试运行链路并完成幂等接收。",
    "input_risk_evaluated": "检查辱骂、刷屏、提示词注入和议价风险。",
    "drawing_context_validated": (
        "只把经过身份校验的压缩图纸候选交给 Agent，"
        "原图和完整 OCR 文本不会进入对话模型。"
    ),
    "model_input_minimized": "仅保留完成本次判断需要的脱敏上下文。",
    "model_requested": "将受控结构化任务交给指定模型。",
    "model_completed": "模型返回候选，不直接写入正式要求或承诺。",
    "model_response_validated": "检查字段、动作和回复是否符合契约。",
    "factory_tool_route_evaluated": "按明确规则决定是否读取材料、能力或已发布知识。",
    "factory_tool_requested": "只发送精确查询键，不向工具传整库资料。",
    "factory_tool_completed": "记录命中、冲突、过期、不可用或失败，不让 Agent 猜测。",
    "factory_tool_result_validated": "核对询单版本并保留可追溯证据引用。",
    "send_policy_evaluated": "拦截未经老板批准的价格、交期和生产承诺。",
    "conversation_outcome_produced": "形成可追踪的回复、补问或人工待办。",
    "test_channel_response_committed": "回复和候选已追加记录到内部测试渠道。",
    "worker_failed": "本次运行安全失败，保留节点供维护者排查。",
}


class TrialPresenter:
    def __init__(
        self,
        *,
        workspace: TrialWorkspace,
        inquiries: InquiryReader,
        clock: Callable[[], datetime] | None = None,
        worker_stale_after: timedelta = timedelta(seconds=45),
        part_summary_composer: PartSummaryComposer | None = None,
    ) -> None:
        if worker_stale_after <= timedelta(0):
            raise ValueError("worker_stale_after must be positive")
        self._workspace = workspace
        self._inquiries = inquiries
        self._clock = clock or (lambda: datetime.now(UTC))
        self._worker_stale_after = worker_stale_after
        # Kept as a constructor compatibility seam for runtime wiring. Read
        # presenters must remain pure and never invoke a model on page refresh.
        del part_summary_composer

    def snapshot(self, *, conversation_id: str | None = None) -> dict[str, object]:
        conversations = self._workspace.list_conversations()
        conversation = self._select_conversation(conversations, conversation_id)
        inquiry = self._inquiry_for(conversation)
        run_views = self._workspace.list_run_views()
        selected_runs = tuple(
            view
            for view in run_views
            if conversation is not None and view.run.conversation_id == conversation.id
        )
        return {
            "inquiry": (
                self._present_conversation(conversation, inquiry)
                if conversation is not None
                else None
            ),
            "inquiries": [
                self._present_inquiry_summary(item, self._inquiry_for(item), run_views)
                for item in conversations
            ],
            "selected_conversation_id": conversation.id if conversation is not None else None,
            "owner_tasks": self._present_owner_tasks(conversation, inquiry),
            "runs": [
                self._present_run(view.run, view.nodes, conversations) for view in selected_runs
            ],
            "metrics": self._present_metrics(conversations, run_views),
            "worker_state": self._worker_state(conversations, run_views),
        }

    def drawing_revision(
        self,
        *,
        message_id: str,
        revision_id: str,
    ) -> dict[str, object]:
        """Present one immutable drawing revision without promoting it to active."""

        package = self._workspace.drawing_package_snapshot(
            message_id,
            analysis_revision_id=revision_id,
            include_history=True,
        )
        revision = next(
            item for item in package.revision_history if item.id == revision_id
        )
        active_revision = package.revision_history[-1]
        reviews = resolve_drawing_reviews(
            tuple((message_id, analysis) for analysis in package.analyses),
            package.decisions,
            package.customer_confirmations,
        )
        carry_forwards = tuple(
            item
            for item in package.carry_forwards
            if item.target_revision_id == revision.id
        )
        return {
            "revision": self._present_drawing_analysis_revision_summary(
                revision,
                carry_forwards=carry_forwards,
                open_review_count=sum(
                    review.state is DrawingReviewState.OPEN and review.affects_quote
                    for review in reviews
                ),
                is_active=revision.id == active_revision.id,
                reanalysis_pending=(
                    package.pending_reanalysis is not None
                    and revision.id == active_revision.id
                ),
            ),
            "analyses": self._present_drawing_analyses(
                message_id=message_id,
                analysis_revision_id=revision.id,
                analyses=package.analyses,
                decisions=package.decisions,
                customer_confirmations=package.customer_confirmations,
                requirements=None,
                include_quote_estimate=False,
            ),
            "decisions": [
                _present_drawing_review_decision(decision)
                for decision in package.decisions
            ],
            "carry_forwards": [
                _present_drawing_review_carry_forward(item)
                for item in carry_forwards
            ],
        }

    @staticmethod
    def _select_conversation(
        conversations: tuple[ConversationView, ...],
        conversation_id: str | None,
    ) -> ConversationView | None:
        if conversation_id is None:
            return conversations[0] if conversations else None
        conversation = next((item for item in conversations if item.id == conversation_id), None)
        if conversation is None:
            raise KeyError(conversation_id)
        return conversation

    def _inquiry_for(self, conversation: ConversationView | None) -> InquiryView | None:
        if conversation is None or conversation.inquiry_id is None:
            return None
        try:
            return self._inquiries.get(conversation.inquiry_id)
        except InquiryNotFound:
            return None

    def _present_conversation(
        self,
        conversation: ConversationView,
        inquiry: InquiryView | None,
    ) -> dict[str, object]:
        messages_by_id = {message.id: message for message in conversation.messages}
        latest_evaluation = {
            evaluation.response_id: evaluation for evaluation in conversation.evaluations
        }
        timeline: list[tuple[datetime, dict[str, object]]] = []
        for message in conversation.messages:
            timeline.append(
                (
                    message.received_at,
                    {
                        "id": message.id,
                        "sender": "customer",
                        "body": message.redacted_text,
                        "sent_at": message.received_at.isoformat(),
                        "agent_run_id": None,
                        "evaluation": None,
                    },
                )
            )
        for response in conversation.responses:
            evaluation = latest_evaluation.get(response.id)
            timeline.append(
                (
                    response.created_at,
                    {
                        "id": response.id,
                        "sender": response.origin.value,
                        "body": response.redacted_text,
                        "sent_at": response.created_at.isoformat(),
                        "agent_run_id": (
                            response.run_id if response.origin.value == "agent" else None
                        ),
                        "evaluation": (
                            {"verdict": evaluation.verdict.value}
                            if evaluation is not None
                            else None
                        ),
                    },
                )
            )
        timeline.sort(key=lambda item: item[0])
        candidates: list[dict[str, object]] = []
        for requirement in conversation.requirements:
            selected = next(
                (
                    entry
                    for entry in reversed(requirement.history)
                    if entry.value == requirement.current_value
                ),
                requirement.history[-1],
            )
            values = tuple(dict.fromkeys(entry.value for entry in requirement.history))
            if requirement.has_conflict:
                candidate_status = "conflict"
            elif requirement.current_value_confirmed:
                candidate_status = "confirmed"
            else:
                candidate_status = "candidate"
            evidence: list[dict[str, object]] = []
            for entry in requirement.history:
                source = messages_by_id.get(entry.source_message_id)
                evidence.append(
                    {
                        "message_id": entry.source_message_id,
                        "drawing_evidence_ref": entry.evidence_ref,
                        "quote": source.redacted_text if source is not None else entry.value,
                        "received_at": (
                            source.received_at.isoformat()
                            if source is not None
                            else entry.recorded_at.isoformat()
                        ),
                    }
                )
            candidates.append(
                {
                    "id": selected.id,
                    "field": requirement.field,
                    "value": requirement.current_value or selected.value,
                    "status": candidate_status,
                    "source_kind": (
                        "drawing"
                        if selected.evidence_ref is not None
                        else "customer_message"
                    ),
                    "confidence": None,
                    "version": len(requirement.history),
                    "conflicting_values": list(values) if requirement.has_conflict else [],
                    "evidence": evidence,
                }
            )
        active_package = active_drawing_package(self._workspace, conversation.id)
        drawing_revisions = active_package.revision_history
        active_drawing_revision = drawing_revisions[-1] if drawing_revisions else None
        active_reviews = (
            resolve_drawing_reviews(
                tuple(
                    (active_package.message_id, analysis)
                    for analysis in active_package.analyses
                ),
                active_package.decisions,
                active_package.customer_confirmations,
            )
            if active_package.message_id is not None and not active_package.pending
            else ()
        )
        active_open_review_count = sum(
            review.state is DrawingReviewState.OPEN and review.affects_quote
            for review in active_reviews
        )
        drawing_revision_history = [
            self._present_drawing_analysis_revision_summary(
                revision,
                carry_forwards=tuple(
                    item
                    for item in active_package.carry_forwards
                    if item.target_revision_id == revision.id
                ),
                open_review_count=(
                    active_open_review_count
                    if active_drawing_revision is not None
                    and revision.id == active_drawing_revision.id
                    else 0
                ),
                is_active=(
                    active_drawing_revision is not None
                    and revision.id == active_drawing_revision.id
                ),
                reanalysis_pending=(
                    active_package.reanalysis_pending
                    and active_drawing_revision is not None
                    and revision.id == active_drawing_revision.id
                ),
            )
            for revision in drawing_revisions
        ]
        drawing_analyses = (
            self._present_drawing_analyses(
                message_id=active_package.message_id,
                analysis_revision_id=active_package.analysis_revision_id,
                analyses=active_package.analyses,
                decisions=active_package.decisions,
                customer_confirmations=active_package.customer_confirmations,
                requirements=(inquiry.requirements if inquiry is not None else None),
                include_quote_estimate=True,
            )
            if active_package.message_id is not None
            and active_package.analysis_revision_id is not None
            else []
        )
        missing_fields = (
            list(inquiry.missing_fields)
            if inquiry is not None
            else [
                field
                for field in (
                    "part_name_or_use",
                    "material",
                    "quantity",
                    "tolerance",
                    "surface_treatment",
                    "requested_delivery_date",
                )
                if not any(
                    requirement.field == field
                    and requirement.current_value is not None
                    and not requirement.has_conflict
                    for requirement in conversation.requirements
                )
            ]
        )
        manufacturing_analysis = self._workspace.latest_manufacturing_analysis(
            conversation.id
        )
        owner_quote_workspace = None
        if manufacturing_analysis is not None:
            latest_accepted_message_id = next(
                (
                    message.id
                    for message in reversed(conversation.messages)
                    if message.accepted_for_processing
                ),
                None,
            )
            current_decision_ids = tuple(
                decision.id for decision in active_package.decisions
            )
            inquiry_inputs_match = (
                inquiry is None
                or (
                    manufacturing_analysis.source_inquiry_input_fingerprint
                    == authoritative_inquiry_input_fingerprint(inquiry)
                    if manufacturing_analysis.source_inquiry_input_fingerprint
                    is not None
                    else manufacturing_analysis.source_inquiry_version
                    == inquiry.version
                )
            )
            input_identity_matches = (
                manufacturing_analysis.source_message_id
                == latest_accepted_message_id
                and manufacturing_analysis.source_analysis_revision_id
                == active_package.analysis_revision_id
                and manufacturing_analysis.source_decision_ids
                == current_decision_ids
                and inquiry_inputs_match
            )
            pending_message_ids = {
                message_id
                for message_id in (
                    latest_accepted_message_id,
                    active_package.message_id,
                )
                if message_id is not None
            }
            has_pending_work = any(
                work.status in {WorkStatus.PENDING, WorkStatus.CLAIMED}
                for message_id in pending_message_ids
                for work in self._workspace.work_items_for_message(message_id)
            )
            recomputing = (
                (not input_identity_matches and has_pending_work)
                or active_package.pending
            )
            projection_state = WorkspaceProjectionState(
                current_case_fingerprint=(
                    manufacturing_analysis.case_fingerprint
                    if input_identity_matches
                    else f"changed:{manufacturing_analysis.case_fingerprint}"
                ),
                recomputing=recomputing,
                reason=(
                    (
                        "图纸识别失败，系统正在自动重试。"
                        if active_package.reanalysis_pending
                        else "客户补充或图纸版本正在重新分析。"
                    )
                    if recomputing
                    else (
                        "客户、图纸或老板裁决已经变化，当前摘要已失效。"
                        if not input_identity_matches
                        else None
                    )
                ),
                sent_customer_question_keys=tuple(
                    conversation.sent_manufacturing_question_keys
                ),
            )
            requirements = inquiry.requirements if inquiry is not None else None
            quantity = (
                requirements.quantity
                if requirements is not None
                else _conversation_quantity(conversation)
            )
            requested_delivery = (
                requirements.requested_delivery_date
                if requirements is not None
                else _conversation_requirement_value(
                    conversation,
                    "requested_delivery_date",
                )
            )
            owner_quote_workspace = _present_owner_quote_workspace(
                project_owner_quote_workspace(
                    manufacturing_analysis,
                    QuoteEstimate(
                        case_fingerprint=manufacturing_analysis.case_fingerprint,
                        quantity=quantity,
                        requested_delivery=requested_delivery,
                        cost_data_completeness=CostDataCompleteness.NONE,
                    ),
                    part_summary=(
                        self._quote_part_summary(
                            active_package.analyses[0],
                            message_id=active_package.message_id,
                            decisions=active_package.decisions,
                            customer_confirmations=(
                                active_package.customer_confirmations
                            ),
                        )
                        if len(active_package.analyses) == 1
                        else None
                    ),
                    state=projection_state,
                    resolved_manual_work_keys=(
                        self._workspace.resolved_manufacturing_work_keys(
                            manufacturing_analysis.id
                        )
                    ),
                )
            )
        return {
            "id": inquiry.id if inquiry is not None else conversation.id,
            "conversation_id": conversation.id,
            "customer_label": _customer_label(conversation),
            "source_channel": conversation.channel.value,
            "operating_mode": (
                inquiry.operating_mode.value if inquiry is not None else "simulation"
            ),
            "version": inquiry.version if inquiry is not None else 0,
            "clarification_attempts": len(conversation.guided_fields),
            "missing_fields": missing_fields,
            "messages": [entry for _, entry in timeline],
            "candidates": candidates,
            "drawing_analyses": drawing_analyses,
            "active_drawing_analysis_revision": (
                drawing_revision_history[-1] if drawing_revision_history else None
            ),
            "drawing_analysis_revision_history": drawing_revision_history,
            "manufacturing_analysis": _present_manufacturing_analysis(
                manufacturing_analysis
            ),
            "owner_quote_workspace": owner_quote_workspace,
        }

    def _present_part_summary(
        self,
        analysis: DrawingAnalysisSnapshot,
        *,
        message_id: str,
        decisions: tuple[DrawingReviewDecision, ...],
        customer_confirmations: tuple[DrawingCustomerConfirmation, ...] = (),
    ) -> dict[str, object]:
        card = self._quote_part_summary(
            analysis,
            message_id=message_id,
            decisions=decisions,
            customer_confirmations=customer_confirmations,
        )
        return _present_part_summary_card(card, {})

    def _quote_part_summary(
        self,
        analysis: DrawingAnalysisSnapshot,
        *,
        message_id: str | None,
        decisions: tuple[DrawingReviewDecision, ...],
        customer_confirmations: tuple[DrawingCustomerConfirmation, ...] = (),
    ) -> PartSummaryCard:
        effective_reviews = (
            {
                review.review_item_id: review
                for review in resolve_drawing_reviews(
                    ((message_id, analysis),),
                    decisions,
                    customer_confirmations,
                )
            }
            if message_id is not None
            else {}
        )
        candidates: list[PartSummaryCandidate] = []
        for item in drawing_review_items(analysis):
            effective = effective_reviews.get(item.id)
            if (
                effective is not None
                and effective.state is DrawingReviewState.RESOLVED
            ):
                continue
            for candidate in item.candidates:
                evidence_ref = next(
                    (evidence.ref for evidence in candidate.evidence),
                    next(iter(item.evidence_refs), ""),
                )
                if not evidence_ref:
                    continue
                candidates.append(
                    PartSummaryCandidate(
                        kind=item.affected_field or "",
                        value=candidate.value,
                        confidence=candidate.confidence or 0.0,
                        evidence_ref=evidence_ref,
                    )
                )
        facts = (
            effective_drawing_facts(
                analysis,
                message_id=message_id,
                decisions=decisions,
                customer_confirmations=customer_confirmations,
            )
            if message_id is not None
            else analysis.facts
        )
        return build_quote_part_summary(facts, candidates)

    def _present_drawing_analyses(
        self,
        *,
        message_id: str,
        analysis_revision_id: str,
        analyses: tuple[DrawingAnalysisSnapshot, ...],
        decisions: tuple[DrawingReviewDecision, ...],
        customer_confirmations: tuple[DrawingCustomerConfirmation, ...],
        requirements: RequirementSet | None,
        include_quote_estimate: bool,
    ) -> list[dict[str, object]]:
        """Present one revision's analyses without consulting mutable active state."""

        decision_histories_by_item: dict[str, list[DrawingReviewDecision]] = {}
        for decision in decisions:
            decision_histories_by_item.setdefault(decision.review_item_id, []).append(
                decision
            )
        effective_reviews = {
            review.review_item_id: review
            for review in resolve_drawing_reviews(
                tuple((message_id, analysis) for analysis in analyses),
                decisions,
                customer_confirmations,
            )
        }
        presented: list[dict[str, object]] = []
        for analysis in analyses:
            review_items: list[dict[str, object]] = []
            for item in drawing_review_items(analysis):
                effective = effective_reviews[item.id]
                history = decision_histories_by_item.get(item.id, [])
                review_items.append(
                    {
                        "id": item.id,
                        "review_type": item.review_type.value,
                        "code": item.code,
                        "severity": item.severity,
                        "affected_field": item.affected_field,
                        "relation": item.relation,
                        "resolution_mode": item.resolution_mode,
                        "candidates": [
                            {
                                "id": candidate.id,
                                "value": candidate.value,
                                "confidence": candidate.confidence,
                                "subject_ref": candidate.subject_ref,
                                "subject_label": candidate.subject_label,
                                "subject_status": candidate.subject_status,
                                "evidence": [
                                    {
                                        "attachment_id": evidence.attachment_id,
                                        "attachment_sha256": (
                                            evidence.attachment_sha256
                                        ),
                                        "reference": evidence.ref,
                                        "page": evidence.page,
                                        "line": evidence.line,
                                        "kind": evidence.kind,
                                        "excerpt": evidence.excerpt,
                                        "normalized_bbox": evidence.normalized_bbox,
                                    }
                                    for evidence in candidate.evidence
                                ],
                            }
                            for candidate in item.candidates
                        ],
                        "evidence_refs": list(item.evidence_refs),
                        "page": item.page,
                        "occurrence_count": item.occurrence_count,
                        "reason_codes": list(item.reason_codes),
                        "state": effective.state.value,
                        "affects_quote": effective.affects_quote,
                        "blocks_quote": effective.blocks_quote,
                        "current_decision": (
                            _present_drawing_review_decision(history[-1])
                            if history
                            else None
                        ),
                        "decision_history": [
                            _present_drawing_review_decision(decision)
                            for decision in history
                        ],
                    }
                )
            reviews_for_analysis = tuple(
                effective_reviews[item.id] for item in drawing_review_items(analysis)
            )
            presented.append(
                {
                    "message_id": message_id,
                    "analysis_revision_id": analysis_revision_id,
                    "attachment_id": analysis.attachment_id,
                    "attachment_sha256": analysis.attachment_sha256,
                    "disposition": analysis.disposition,
                    "part_summary": self._present_part_summary(
                        analysis,
                        message_id=message_id,
                        decisions=decisions,
                        customer_confirmations=customer_confirmations,
                    ),
                    "facts": [
                        {
                            "kind": fact.kind,
                            "value": fact.value,
                            "confidence": fact.confidence,
                            "evidence_ref": fact.evidence_ref,
                            "requires_owner_confirmation": (
                                fact.requires_owner_confirmation
                            ),
                            "subject_ref": fact.subject_ref,
                            "subject_label": fact.subject_label,
                            "evidence": (
                                {
                                    "attachment_id": fact.evidence.attachment_id,
                                    "attachment_sha256": (
                                        fact.evidence.attachment_sha256
                                    ),
                                    "page": fact.evidence.page,
                                    "line": fact.evidence.line,
                                    "kind": fact.evidence.kind,
                                    "excerpt": fact.evidence.excerpt,
                                    "normalized_bbox": (
                                        fact.evidence.normalized_bbox
                                    ),
                                }
                                if fact.evidence is not None
                                else None
                            ),
                        }
                        for fact in analysis.facts
                    ],
                    "review_items": review_items,
                    "blocker_codes": list(analysis.blocker_codes),
                    "warnings": list(analysis.warnings),
                    "parser_version": analysis.parser_version,
                    "pages_processed": analysis.pages_processed,
                    "requires_owner_review": drawing_analysis_requires_owner_review(
                        analysis,
                        reviews_for_analysis,
                    ),
                    "schema_version": analysis.schema_version,
                    "quote_estimate": (
                        present_drawing_quote_estimate(
                            requirements=requirements,
                            quote_blocked=(
                                bool(analysis.blocker_codes)
                                or any(
                                    review.blocks_quote
                                    for review in reviews_for_analysis
                                )
                            ),
                        )
                        if include_quote_estimate
                        else None
                    ),
                }
            )
        return presented

    def _present_drawing_analysis_revision_summary(
        self,
        revision: DrawingAnalysisRevision,
        *,
        carry_forwards: tuple[DrawingReviewCarryForwardEvaluation, ...],
        open_review_count: int,
        is_active: bool,
        reanalysis_pending: bool,
    ) -> dict[str, object]:
        return {
            "id": revision.id,
            "message_id": revision.message_id,
            "version": revision.version,
            "recorded_at": revision.recorded_at.isoformat(),
            "source_task_id": revision.source_task_id,
            "source_report_id": revision.source_report_id,
            "supersedes_revision_id": revision.supersedes_revision_id,
            "provenance": {
                "analyzer": revision.versions.analyzer,
                "model": revision.versions.model,
                "prompt": revision.versions.prompt,
                "verifier": revision.versions.verifier,
                "policy": revision.versions.policy,
            },
            "attachment_count": len(revision.analyses),
            "fact_count": sum(len(analysis.facts) for analysis in revision.analyses),
            "review_item_count": sum(
                len(drawing_review_items(analysis)) for analysis in revision.analyses
            ),
            "inherited_count": sum(
                item.status is DrawingReviewCarryForwardStatus.INHERITED
                for item in carry_forwards
            ),
            "invalidated_count": sum(
                item.status is DrawingReviewCarryForwardStatus.INVALIDATED
                for item in carry_forwards
            ),
            "open_review_count": open_review_count,
            "is_active": is_active,
            "reanalysis_pending": reanalysis_pending,
        }

    def _present_inquiry_summary(
        self,
        conversation: ConversationView,
        inquiry: InquiryView | None,
        run_views: tuple[AgentRunView, ...],
    ) -> dict[str, object]:
        tasks = self._present_owner_tasks(conversation, inquiry)
        activity_at = [
            *(message.received_at for message in conversation.messages),
            *(response.created_at for response in conversation.responses),
        ]
        last_message = conversation.messages[-1] if conversation.messages else None
        active_package = active_drawing_package(self._workspace, conversation.id)
        analyses_by_message = (
            tuple(
                (active_package.message_id, analysis)
                for analysis in active_package.analyses
            )
            if active_package.message_id is not None
            else ()
        )
        decisions = active_package.decisions
        effective_reviews = resolve_drawing_reviews(
            analyses_by_message,
            decisions,
            active_package.customer_confirmations,
        )
        return {
            "conversation_id": conversation.id,
            "inquiry_id": inquiry.id if inquiry is not None else None,
            "customer_label": _customer_label(conversation),
            "source_channel": conversation.channel.value,
            "operating_mode": (
                inquiry.operating_mode.value if inquiry is not None else "simulation"
            ),
            "status": inquiry.status.value if inquiry is not None else "simulation",
            "opened_at": (
                conversation.messages[0].received_at.isoformat()
                if conversation.messages
                else None
            ),
            "last_activity_at": max(activity_at).isoformat() if activity_at else None,
            "last_message_preview": (
                _preview_text(last_message.redacted_text) if last_message is not None else None
            ),
            "open_task_count": sum(1 for task in tasks if task["state"] == "open"),
            "unconfirmed_candidate_count": sum(
                1
                for requirement in conversation.requirements
                if requirement.has_conflict or not requirement.current_value_confirmed
            ),
            "has_drawing_review": active_package.pending or any(
                drawing_analysis_requires_owner_review(
                    analysis,
                    tuple(
                        review
                        for review in effective_reviews
                        if review.message_id == message_id
                    ),
                )
                for message_id, analysis in analyses_by_message
            ),
            "run_count": sum(
                1 for view in run_views if view.run.conversation_id == conversation.id
            ),
        }

    def _present_owner_tasks(
        self,
        conversation: ConversationView | None,
        inquiry: InquiryView | None,
    ) -> list[dict[str, object]]:
        if conversation is None:
            return []
        status = inquiry.status if inquiry is not None else None
        tasks: list[dict[str, object]] = []
        kind_map = {
            OwnerTaskKind.HUMAN_HANDOFF: "manual_handoff",
            OwnerTaskKind.QUOTE_ACCEPTANCE_CONFIRMATION: "customer_acceptance",
            OwnerTaskKind.PRICE_NEGOTIATION: "manual_handoff",
            OwnerTaskKind.QUOTE_REJECTION_REVIEW: "manual_handoff",
        }
        for task in conversation.owner_tasks:
            presented_kind = (
                "manual_quote"
                if task.reason_code
                == "drawing_review_unable_requires_manual_quote"
                else kind_map[task.kind]
            )
            state = "open" if task.status is OwnerTaskStatus.OPEN else "completed"
            if task.kind is OwnerTaskKind.QUOTE_ACCEPTANCE_CONFIRMATION and not (
                status in {
                    InquiryStatus.QUOTE_SENT,
                    InquiryStatus.SIMULATED_QUOTE_PRESENTED,
                }
                and inquiry is not None
                and _acceptance_task_follows_quote(conversation, inquiry, task)
            ):
                state = "completed"
            tasks.append(
                {
                    "id": task.id,
                    "kind": presented_kind,
                    "work_type": (
                        "quote_blocker"
                        if presented_kind in {"manual_quote", "quote_review"}
                        else "internal_engineering"
                    ),
                    "title": _task_title(presented_kind),
                    "reason": _task_reason(task),
                    "created_at": task.created_at.isoformat(),
                    "state": state,
                    "evidence_summary": (
                        f"图纸复核裁决 {task.response_id.removeprefix('drawing-review-decision:')}"
                        if task.reason_code
                        == "drawing_review_unable_requires_manual_quote"
                        else f"Agent response {task.response_id}"
                    ),
                }
            )
        if inquiry is None:
            return tasks
        synthesized = {
            InquiryStatus.READY_FOR_ASSESSMENT: (
                "manual_quote",
                "录入手工测试报价",
                "要求已由老板确认，可以进行受控手工报价。",
            ),
            InquiryStatus.QUOTE_REVIEW_PENDING: (
                "quote_review",
                "完成报价一审",
                "报价草案未经老板一审，不能作为正式报价发送。",
            ),
            InquiryStatus.QUOTE_APPROVED: (
                "quote_review",
                "重试发送已批准报价",
                "报价已经通过审批，但上次呈现没有完成；重试前会重新校验图纸依据。",
            ),
            InquiryStatus.PRODUCTION_REVIEW_PENDING: (
                "production_review",
                "完成生产二审",
                "客户接受不等于生产放行，必须独立完成第二次审核。",
            ),
            InquiryStatus.SIMULATED_PRODUCTION_REVIEW_PENDING: (
                "production_review",
                "完成模拟生产二审",
                "本次只验证审核判断，不会生成真实生产放行。",
            ),
        }.get(inquiry.status)
        if synthesized is not None:
            kind, title, reason = synthesized
            tasks.append(
                {
                    "id": authoritative_owner_task_id(inquiry, kind),
                    "kind": kind,
                    "work_type": (
                        "quote_blocker"
                        if kind in {"manual_quote", "quote_review"}
                        else "internal_engineering"
                    ),
                    "title": title,
                    "reason": reason,
                    "created_at": inquiry.updated_at.isoformat(),
                    "state": "open",
                    "evidence_summary": f"Inquiry {inquiry.id} · v{inquiry.version}",
                }
            )
        return tasks

    def _present_run(
        self,
        run: AgentRun,
        nodes: tuple[AgentNode, ...],
        conversations: tuple[ConversationView, ...],
    ) -> dict[str, object]:
        response = next(
            (
                response
                for conversation in conversations
                for response in conversation.responses
                if response.run_id == run.id
            ),
            None,
        )
        node_duration_ms = sum(node.duration_ms for node in nodes)
        duration_ms = (
            max(
                node_duration_ms,
                int((run.completed_at - run.started_at).total_seconds() * 1000),
            )
            if run.completed_at is not None
            else node_duration_ms
        )
        return {
            "id": run.id,
            "status": run.status.value,
            "action_label": response.action.value if response is not None else run.status.value,
            "duration_ms": duration_ms,
            "input_tokens": sum(node.input_tokens for node in nodes),
            "output_tokens": sum(node.output_tokens for node in nodes),
            "versions": {
                "model": run.model_name,
                "prompt": run.prompt_version,
                "skills": ", ".join(run.skill_versions),
                "rules": run.rule_version,
                "code": run.code_version,
            },
            "nodes": [self._present_node(run, node) for node in nodes],
        }

    @staticmethod
    def _present_node(run: AgentRun, node: AgentNode) -> dict[str, object]:
        facts = dict((*node.input_summary, *node.output_summary))
        return {
            "id": f"{run.id}:node:{node.sequence}",
            "sequence": node.sequence,
            "node_name": node.name,
            "node_label": _NODE_LABELS.get(node.name, node.name.replace("_", " ")),
            "business_summary": _NODE_BUSINESS_SUMMARIES.get(
                node.name, "记录本次 Agent 处理节点的可观察结果。"
            ),
            "input_summary": _summary_text(node.input_summary),
            "output_summary": _summary_text(node.output_summary),
            "duration_ms": node.duration_ms,
            "input_tokens": node.input_tokens,
            "output_tokens": node.output_tokens,
            "model": facts.get("model_id") or (run.model_name if "model" in node.name else None),
            "tool_name": facts.get("tool_name"),
            "error_code": node.error_code,
            "error_message": None,
            "evidence": [
                {"label": "Evidence", "reference": ref, "excerpt": None}
                for ref in node.evidence_refs
            ],
        }

    @staticmethod
    def _present_metrics(
        conversations: tuple[ConversationView, ...],
        run_views: tuple[AgentRunView, ...],
    ) -> dict[str, object]:
        latest_evaluation_by_response = {
            evaluation.response_id: evaluation
            for conversation in conversations
            for evaluation in conversation.evaluations
        }
        evaluations = list(latest_evaluation_by_response.values())
        total = len(evaluations)
        weighted_correct = sum(
            1.0
            if item.verdict is EvaluationVerdict.CORRECT
            else 0.5
            if item.verdict is EvaluationVerdict.PARTIAL
            else 0.0
            for item in evaluations
        )
        durations: list[int] = []
        estimated_cost_micros = 0
        for view in run_views:
            run = view.run
            nodes = view.nodes
            if run.completed_at is not None:
                durations.append(
                    max(
                        sum(node.duration_ms for node in nodes),
                        int((run.completed_at - run.started_at).total_seconds() * 1000),
                    )
                )
            estimated_cost_micros += view.estimated_cost_micros
            if run.completed_at is None and nodes:
                durations.append(sum(node.duration_ms for node in nodes))
        return {
            "extraction_accuracy": weighted_correct / total if total else None,
            "duplicate_question_rate": (
                sum("repeated_question" in item.issue_tags for item in evaluations) / total
                if total
                else None
            ),
            "missed_handoff_rate": (
                sum("wrong_handoff" in item.issue_tags for item in evaluations) / total
                if total
                else None
            ),
            "p95_latency_ms": _percentile_95(durations),
            "estimated_cost_cny": estimated_cost_micros / 1_000_000,
        }

    def _worker_state(
        self,
        conversations: tuple[ConversationView, ...],
        run_views: tuple[AgentRunView, ...],
    ) -> str:
        heartbeat = self._workspace.latest_worker_heartbeat()
        if (
            heartbeat is None
            or self._clock() - heartbeat.observed_at > self._worker_stale_after
        ):
            return "offline"
        if any(view.run.status is AgentRunStatus.RUNNING for view in run_views):
            return "busy"
        terminal_message_ids = {
            view.run.message_id
            for view in run_views
            if view.run.status in {AgentRunStatus.COMPLETED, AgentRunStatus.FAILED}
        }
        if any(
            message.accepted_for_processing and message.id not in terminal_message_ids
            for conversation in conversations
            for message in conversation.messages
        ):
            return "busy"
        return "online"


def _acceptance_task_follows_quote(
    conversation: ConversationView,
    inquiry: InquiryView,
    task: OwnerTask,
) -> bool:
    presented_at = max(
        (
            event.occurred_at
            for event in inquiry.audit_events
            if event.action in {"mark_formal_quote_sent", "present_simulated_quote"}
            and event.outcome == "applied"
        ),
        default=None,
    )
    if presented_at is None:
        return False
    response = next(
        (item for item in conversation.responses if item.id == task.response_id),
        None,
    )
    if response is None:
        return False
    message = next(
        (item for item in conversation.messages if item.id == response.message_id),
        None,
    )
    return message is not None and message.received_at > presented_at


def _present_part_summary_card(
    card: PartSummaryCard,
    suggestion_lines: dict[str, str | None],
) -> dict[str, object]:
    sections: list[dict[str, object]] = []
    for section in card.sections:
        lines: tuple[str, ...] = section.lines
        if section.suggested:
            suggestion = suggestion_lines.get(section.key)
            lines = (suggestion,) if suggestion else section.lines or ("待人工评估",)
        sections.append(
            {
                "key": section.key,
                "title": section.title,
                "lines": list(lines),
                "suggested": section.suggested,
                "evidence_refs": list(section.evidence_refs),
            }
        )
    return {
        "part_name": card.part_name,
        "drawing_number": card.drawing_number,
        "revision": card.revision,
        "sections": sections,
    }


def _conversation_requirement_value(
    conversation: ConversationView,
    field: str,
) -> str | None:
    requirement = next(
        (item for item in conversation.requirements if item.field == field),
        None,
    )
    return requirement.current_value if requirement is not None else None


def _conversation_quantity(conversation: ConversationView) -> int | None:
    value = _conversation_requirement_value(conversation, "quantity")
    if value is None:
        return None
    match = re.search(r"\d+", value.replace(",", ""))
    if match is None:
        return None
    quantity = int(match.group())
    return quantity if quantity > 0 else None


def _present_owner_quote_workspace(
    workspace: OwnerQuoteWorkspace,
) -> dict[str, object]:
    def issue(item: OwnerQuoteIssue) -> dict[str, object]:
        return {
            "issue_key": str(item.issue_key),
            "source_key": item.source_key,
            "title": item.title,
            "detail": item.detail,
            "priority": item.priority,
            "evidence_refs": list(item.evidence_refs),
            "source_keys": list(item.source_keys),
            "status": item.status.value if item.status is not None else None,
        }

    return {
        "analysis_id": workspace.analysis_id,
        "conversation_id": workspace.conversation_id,
        "inquiry_id": workspace.inquiry_id,
        "case_fingerprint": workspace.case_fingerprint,
        "freshness": workspace.freshness.value,
        "freshness_reason": workspace.freshness_reason,
        "quote_status": workspace.quote_status.value,
        "quantity": workspace.quantity,
        "requested_delivery": workspace.requested_delivery,
        "currency": workspace.currency,
        "suggested_unit_price": workspace.suggested_unit_price,
        "suggested_total_price": workspace.suggested_total_price,
        "target_margin_rate": workspace.target_margin_rate,
        "expected_margin_rate": workspace.expected_margin_rate,
        "cost_data_completeness": workspace.cost_data_completeness.value,
        "part_summary": (
            _present_part_summary_card(workspace.part_summary, {})
            if workspace.part_summary is not None
            else None
        ),
        "process_summary": workspace.process_summary,
        "delivery_impact": workspace.delivery_impact,
        "core_conclusions": list(workspace.core_conclusions),
        "missing_inputs": list(workspace.missing_inputs),
        "cost_drivers": [
            {
                "issue_key": str(item.issue_key),
                "source_key": item.source_key,
                "label": item.label,
                "reason": item.reason,
                "impact": item.impact,
                "evidence_refs": list(item.evidence_refs),
            }
            for item in workspace.cost_drivers
        ],
        "risks": [
            {
                "issue_key": str(item.issue_key),
                "source_key": item.source_key,
                "title": item.title,
                "why_important": item.why_important,
                "impact": item.impact,
                "handling": item.handling,
                "severity": item.severity,
                "evidence_refs": list(item.evidence_refs),
            }
            for item in workspace.risks
        ],
        "quote_blockers": [issue(item) for item in workspace.quote_blockers],
        "customer_questions": [issue(item) for item in workspace.customer_questions],
        "internal_reviews": [issue(item) for item in workspace.internal_reviews],
        "next_actions": [issue(item) for item in workspace.next_actions],
        "recommended_reply": workspace.recommended_reply,
        "recommended_reply_question_keys": list(
            workspace.recommended_reply_question_keys
        ),
        "technical_trace": {
            "available": workspace.technical_trace.available,
            "counts": {
                key: value for key, value in workspace.technical_trace.counts
            },
        },
        "can_send_recommended_reply": workspace.can_send_recommended_reply,
        "can_generate_quote": workspace.can_generate_quote,
        "can_approve_quote": workspace.can_approve_quote,
    }


def _present_manufacturing_analysis(
    snapshot: ManufacturingAnalysisSnapshot | None,
) -> dict[str, object] | None:
    if snapshot is None:
        return None
    return {
        "id": snapshot.id,
        "case_fingerprint": snapshot.case_fingerprint,
        "module_version": snapshot.module_version,
        "knowledge_version": snapshot.knowledge_version,
        "created_at": snapshot.created_at,
        "core_conclusions": list(snapshot.core_conclusions),
        "process_route": [
            {
                "key": item.key,
                "label": item.label,
                "basis": item.basis,
                "evidence_refs": list(item.evidence_refs),
            }
            for item in snapshot.process_route
        ],
        "cost_drivers": [
            {
                "key": item.key,
                "label": item.label,
                "reason": item.reason,
                "impact": item.impact,
                "evidence_refs": list(item.evidence_refs),
            }
            for item in snapshot.cost_drivers
        ],
        "risks": [
            {
                "key": item.key,
                "title": item.title,
                "why_important": item.why_important,
                "impact": item.impact,
                "handling": item.handling,
                "severity": item.severity,
                "evidence_refs": list(item.evidence_refs),
            }
            for item in snapshot.risks
        ],
        "missing_inputs": list(snapshot.missing_inputs),
        "customer_questions": list(snapshot.customer_questions),
        "internal_reviews": list(snapshot.internal_reviews),
        "auto_handled": list(snapshot.auto_handled),
        "quote_status": snapshot.quote_status.value,
        "recommended_reply": snapshot.recommended_reply,
        "evidence_refs": list(snapshot.evidence_refs),
        "owner_action_count": snapshot.owner_action_count,
        "manual_work_items": [
            {
                "key": item.key,
                "work_type": item.work_type.value,
                "title": item.title,
                "detail": item.detail,
                "priority": item.priority,
                "owner_action_required": item.owner_action_required,
                "state": item.state.value,
                "evidence_refs": list(item.evidence_refs),
                "affected_field": item.affected_field,
                "candidate_values": list(item.candidate_values),
                "subject_ref": item.subject_ref,
            }
            for item in snapshot.manual_work_items
        ],
    }


def _present_drawing_review_decision(
    decision: DrawingReviewDecision,
) -> dict[str, object]:
    return {
        "id": decision.id,
        "command_id": decision.command_id,
        "action": decision.action.value,
        "candidate_id": decision.candidate_id,
        "resolved_value": decision.resolved_value,
        "subject_ref": decision.subject_ref,
        "accepted_candidates": [
            {
                "candidate_id": assignment.candidate_id,
                "subject_ref": assignment.subject_ref,
                "subject_label": assignment.subject_label,
                "candidate_value": assignment.candidate_value,
            }
            for assignment in decision.accepted_candidates
        ],
        "note": decision.note,
        "decided_by": decision.decided_by,
        "decided_at": decision.decided_at,
        "supersedes_decision_id": decision.supersedes_decision_id,
        "analysis_revision_id": decision.analysis_revision_id,
        "inherited_from_decision_id": decision.inherited_from_decision_id,
    }


def _present_drawing_review_carry_forward(
    evaluation: DrawingReviewCarryForwardEvaluation,
) -> dict[str, object]:
    return {
        "id": evaluation.id,
        "source_revision_id": evaluation.source_revision_id,
        "target_revision_id": evaluation.target_revision_id,
        "source_decision_id": evaluation.source_decision_id,
        "source_review_item_id": evaluation.source_review_item_id,
        "status": evaluation.status.value,
        "reason_code": evaluation.reason_code,
        "evaluated_at": evaluation.evaluated_at,
        "target_review_item_id": evaluation.target_review_item_id,
        "target_decision_id": evaluation.target_decision_id,
    }


def _preview_text(text: str, *, limit: int = 40) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return f"{collapsed[:limit]}…"


def _customer_label(conversation: ConversationView) -> str:
    if conversation.channel is InboundChannel.CUSTOMER_DEMO:
        suffix = conversation.customer_ref.rsplit(":", 1)[-1][:8]
        return f"测试渠道客户 · {suffix}"
    return conversation.customer_ref


def _summary_text(summary: Iterable[tuple[str, str]]) -> str:
    return "; ".join(f"{key}={value}" for key, value in summary)


def _percentile_95(values: list[int]) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, ceil(len(ordered) * 0.95) - 1)]


def _task_title(kind: str) -> str:
    return {
        "manual_handoff": "人工处理客户询盘",
        "manual_quote": "录入人工报价",
        "customer_acceptance": "确认客户接受报价",
    }.get(kind, "处理老板待办")


def _task_reason(task: OwnerTask) -> str:
    if task.reason_code == "drawing_review_unable_requires_manual_quote":
        return "图纸关键项无法确定，需老板人工报价。"
    return {
        OwnerTaskKind.HUMAN_HANDOFF: "Agent 判断需要老板补充业务决策。",
        OwnerTaskKind.QUOTE_ACCEPTANCE_CONFIRMATION: "客户表达接受意向，需老板确认后写入。",
        OwnerTaskKind.PRICE_NEGOTIATION: "客户提出议价，Agent 无权自行降价。",
        OwnerTaskKind.QUOTE_REJECTION_REVIEW: "客户拒绝报价，需要老板决定后续处理。",
    }[task.kind]
