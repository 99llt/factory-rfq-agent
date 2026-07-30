from __future__ import annotations

import json
import unittest
from dataclasses import replace
from datetime import UTC, datetime

from factory_rfq.drawing.vision import VisionHttpResponse
from factory_rfq.manufacturing import (
    KimiManufacturingAnalysisError,
    KimiManufacturingAnalysisModule,
    KimiManufacturingConfig,
    KimiManufacturingModel,
    ManualWorkType,
    ManufacturingAnalysisModule,
    QuoteAnalysisStatus,
)
from factory_rfq.manufacturing.contracts import (
    manufacturing_analysis_from_payload,
    manufacturing_analysis_payload,
)
from factory_rfq.trial.contracts import (
    DrawingAnalysisSnapshot,
    DrawingFactSnapshot,
    DrawingReviewCandidateSnapshot,
    DrawingReviewItemSnapshot,
    DrawingReviewType,
)
from factory_rfq.trial.inquiry_case import (
    InquiryAttachmentSnapshot,
    InquiryCaseSnapshot,
    InquiryFieldSnapshot,
    InquiryFieldSource,
    InquiryFieldStatus,
)

NOW = datetime(2026, 7, 22, 10, 0, tzinfo=UTC)


def _field(
    field: str,
    value: str,
    *,
    kind: str | None = None,
    evidence: str,
    source: InquiryFieldSource = InquiryFieldSource.DRAWING,
    status: InquiryFieldStatus = InquiryFieldStatus.OBSERVED,
    confidence: float | None = 0.98,
) -> InquiryFieldSnapshot:
    return InquiryFieldSnapshot(
        field=field,
        value=value,
        source=source,
        status=status,
        evidence_refs=(evidence,),
        updated_at=NOW,
        observation_kind=kind,
        confidence=confidence,
    )


class ManufacturingAnalysisModuleTests(unittest.TestCase):
    def test_kimi_manufacturing_prompt_is_text_only_and_not_the_drawing_prompt(
        self,
    ) -> None:
        case = InquiryCaseSnapshot(
            conversation_id="conversation-kimi-prompt",
            inquiry_id="inquiry-kimi-prompt",
            latest_message_id="message-kimi-prompt",
            latest_message_text="100件，15天交货。",
            fields=(
                _field(
                    "material",
                    "6061-T6",
                    kind="material",
                    evidence="drawing:material",
                ),
                _field(
                    "quantity",
                    "100",
                    evidence="message:quantity",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
            ),
            drawing_message_id="message-drawing",
            analysis_revision_id="drawing-revision",
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="kimi-k2.6",
            input_fingerprint="7" * 64,
            captured_at=NOW,
        )

        class Transport:
            def __init__(self) -> None:
                self.requests = []

            def post(self, request):  # type: ignore[no-untyped-def]
                self.requests.append(request)
                content = {
                    "core_conclusions": ["可按数控加工方案核价。"],
                    "process_route": [
                        {"label": "数控加工", "basis": "按图纸事实"}
                    ],
                    "cost_drivers": [
                        {
                            "label": "材料",
                            "reason": "6061-T6",
                            "impact": "材料成本",
                        },
                        {
                            "label": "加工",
                            "reason": "尺寸要求",
                            "impact": "机时成本",
                        },
                        {
                            "label": "检验",
                            "reason": "图纸公差",
                            "impact": "检验成本",
                        },
                    ],
                    "risks": [],
                    "internal_reviews": [],
                    "quote_status": "formal_ready",
                }
                return VisionHttpResponse(
                    status_code=200,
                    body=json.dumps(
                        {
                            "id": "chatcmpl-kimi-manufacturing",
                            "choices": [
                                {
                                    "message": {
                                        "content": json.dumps(
                                            content,
                                            ensure_ascii=False,
                                        )
                                    }
                                }
                            ],
                            "usage": {
                                "prompt_tokens": 1200,
                                "completion_tokens": 500,
                            },
                        },
                        ensure_ascii=False,
                    ),
                )

        transport = Transport()
        model = KimiManufacturingModel(
            config=KimiManufacturingConfig(
                api_key="secret",
                base_url="https://api.moonshot.cn/v1",
                model_id="kimi-k2.6",
            ),
            transport=transport,
        )

        model.analyze(case)

        self.assertEqual(len(transport.requests), 1)
        payload = json.loads(transport.requests[0].body)
        self.assertEqual(payload["model"], "kimi-k2.6")
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertNotIn("image_url", transport.requests[0].body)
        system_prompt = payload["messages"][0]["content"]
        self.assertIn("只做独立的制造工艺分析", system_prompt)
        self.assertIn("不得重新向客户提问", system_prompt)
        user_payload = json.loads(payload["messages"][1]["content"])
        self.assertEqual(
            user_payload["drawing_information"][0]["value"],
            "6061-T6",
        )
        self.assertEqual(
            user_payload["customer_information"][0]["value"],
            "100",
        )

    def test_kimi_analysis_consumes_the_completed_case_as_a_separate_stage(
        self,
    ) -> None:
        case = InquiryCaseSnapshot(
            conversation_id="conversation-kimi",
            inquiry_id="inquiry-kimi",
            latest_message_id="message-kimi",
            latest_message_text="数量100件，交期15天，膜厚按50±10μm。",
            fields=(
                _field(
                    "material",
                    "6061-T6",
                    kind="material",
                    evidence="drawing:material",
                ),
                _field(
                    "surface_treatment",
                    "黑色硬质阳极氧化，膜厚50±10μm",
                    kind="surface_treatment",
                    evidence="message:coating",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
                _field(
                    "quantity",
                    "100",
                    evidence="message:quantity",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
                _field(
                    "requested_delivery_date",
                    "15天",
                    evidence="message:delivery",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
            ),
            drawing_message_id="message-drawing",
            analysis_revision_id="drawing-revision-kimi",
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="kimi-k2.6",
            input_fingerprint="9" * 64,
            captured_at=NOW,
            inquiry_version=8,
            inquiry_input_fingerprint="8" * 64,
        )

        class StubKimiModel:
            model_id = "kimi-k2.6"

            def __init__(self) -> None:
                self.calls: list[InquiryCaseSnapshot] = []

            def analyze(self, received: InquiryCaseSnapshot) -> dict[str, object]:
                self.calls.append(received)
                return {
                    "core_conclusions": [
                        "该零件适合数控加工，阳极前需预留膜厚余量。"
                    ],
                    "process_route": [
                        {"label": "备料", "basis": "材料为6061-T6"},
                        {"label": "数控加工", "basis": "按图纸尺寸和公差加工"},
                        {
                            "label": "硬质阳极氧化",
                            "basis": "客户确认膜厚50±10μm",
                        },
                    ],
                    "cost_drivers": [
                        {
                            "label": "材料",
                            "reason": "6061-T6",
                            "impact": "影响材料单价和利用率",
                        },
                        {
                            "label": "机加工",
                            "reason": "尺寸与公差要求",
                            "impact": "影响机时与检验工时",
                        },
                        {
                            "label": "表面处理",
                            "reason": "硬质阳极膜厚50±10μm",
                            "impact": "影响外协成本和加工余量",
                        },
                    ],
                    "risks": [
                        {
                            "title": "螺纹与膜厚配合",
                            "why_important": "膜层会改变成品尺寸",
                            "impact": "可能影响装配",
                            "handling": "阳极前预留余量并遮蔽关键螺纹",
                            "severity": "medium",
                        }
                    ],
                    "internal_reviews": ["核对阳极供应商可实现的膜厚范围"],
                    "quote_status": "formal_ready",
                }

        model = StubKimiModel()

        result = KimiManufacturingAnalysisModule(
            clock=lambda: NOW,
            model=model,
        ).analyze(case)

        self.assertEqual(model.calls, [case])
        self.assertEqual(result.module_version, "kimi-manufacturing-kimi-k2.6-v1")
        self.assertEqual(result.quote_status, QuoteAnalysisStatus.FORMAL_READY)
        self.assertEqual(result.missing_inputs, ())
        self.assertEqual(result.customer_questions, ())
        self.assertEqual(
            result.recommended_reply,
            "工艺分析已完成，已进入报价准备。",
        )
        self.assertEqual(len(result.process_route), 3)
        self.assertEqual(len(result.cost_drivers), 3)
        self.assertIn("50±10μm", result.cost_drivers[2].reason)
        self.assertEqual(
            result.evidence_refs,
            (
                "drawing:material",
                "message:coating",
                "message:quantity",
                "message:delivery",
            ),
        )
        self.assertTrue(
            all(
                item.evidence_refs == result.evidence_refs
                for item in (
                    *result.process_route,
                    *result.cost_drivers,
                    *result.risks,
                )
            )
        )

    def test_kimi_analysis_rejects_customer_questions_and_invented_amounts(
        self,
    ) -> None:
        case = InquiryCaseSnapshot(
            conversation_id="conversation-kimi-output-guard",
            inquiry_id="inquiry-kimi-output-guard",
            latest_message_id="message-kimi-output-guard",
            latest_message_text="The inquiry information is complete.",
            fields=(
                _field(
                    "material",
                    "6061-T6",
                    kind="material",
                    evidence="drawing:material",
                ),
            ),
            drawing_message_id="message-drawing",
            analysis_revision_id="drawing-revision",
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="kimi-k2.6",
            input_fingerprint="6" * 64,
            captured_at=NOW,
        )

        safe_result: dict[str, object] = {
            "core_conclusions": ["Use CNC machining."],
            "process_route": [{"label": "Machining", "basis": "Drawing facts"}],
            "cost_drivers": [
                {"label": "Material", "reason": "6061-T6", "impact": "Material use"},
                {"label": "Machining", "reason": "Geometry", "impact": "Machine time"},
                {"label": "Inspection", "reason": "Tolerance", "impact": "Inspection time"},
            ],
            "risks": [],
            "internal_reviews": [],
            "quote_status": "formal_ready",
        }

        class StubKimiModel:
            model_id = "kimi-k2.6"

            def __init__(self, result: dict[str, object]) -> None:
                self.result = result

            def analyze(self, received: InquiryCaseSnapshot) -> dict[str, object]:
                return self.result

        unsafe_results = (
            {
                **safe_result,
                "recommended_reply": "Manufacturing analysis is complete.",
            },
            {
                **safe_result,
                "core_conclusions": ["请客户确认是否接受这个工艺？"],
            },
            {
                **safe_result,
                "core_conclusions": ["建议报价 12.5 元/件。"],
            },
            {
                **safe_result,
                "core_conclusions": ["请补充 STEP 文件。"],
            },
            {
                **safe_result,
                "core_conclusions": ["Please provide the STEP file."],
            },
            {
                **safe_result,
                "internal_reviews": ["客户需补充 STEP 文件。"],
            },
            {
                **safe_result,
                "core_conclusions": ["Kindly upload the STEP file."],
            },
            {
                **safe_result,
                "core_conclusions": ["Please share the STEP file."],
            },
            {
                **safe_result,
                "core_conclusions": ["Could the customer provide the STEP file?"],
            },
            {
                **safe_result,
                "core_conclusions": ["请把 STEP 文件发来。"],
            },
            {
                **safe_result,
                "core_conclusions": ["建议报价一百元/件。"],
            },
            {
                **safe_result,
                "core_conclusions": ["建议报价十二块钱/件。"],
            },
            {
                **safe_result,
                "core_conclusions": ["建议单价 12.5。"],
            },
            {
                **safe_result,
                "core_conclusions": ["Estimated unit cost: 12.5"],
            },
            {
                **safe_result,
                "core_conclusions": ["建议每件 12.5"],
            },
        )
        for unsafe_result in unsafe_results:
            with (
                self.subTest(result=unsafe_result),
                self.assertRaises(KimiManufacturingAnalysisError),
            ):
                KimiManufacturingAnalysisModule(
                    clock=lambda: NOW,
                    model=StubKimiModel(unsafe_result),
                ).analyze(case)

        internal_question = {
            **safe_result,
            "internal_reviews": ["是否需要专用夹具？请内部工程确认。"],
        }
        KimiManufacturingAnalysisModule(
            clock=lambda: NOW,
            model=StubKimiModel(internal_question),
        ).analyze(case)

    def test_manual_work_taxonomy_is_closed_to_the_six_owner_routes(self) -> None:
        self.assertEqual(
            {item.value for item in ManualWorkType},
            {
                "customer_question",
                "internal_engineering",
                "quick_confirm",
                "system_retry",
                "hidden",
                "quote_blocker",
            },
        )

    def test_analyze_turns_drawing_facts_into_a_bounded_quote_brief(self) -> None:
        case = InquiryCaseSnapshot(
            conversation_id="conversation-001",
            inquiry_id="inquiry-001",
            latest_message_id="message-002",
            latest_message_text="数量1000件，15天左右，其他按图纸。",
            fields=(
                _field("material", "6061-T6", kind="material", evidence="drawing:material"),
                _field("thread", "M42×4(P1)-6g", kind="thread", evidence="drawing:thread:1"),
                _field("thread", "M43×0.5-6H", kind="thread", evidence="drawing:thread:2"),
                _field(
                    "surface_treatment",
                    "#120喷砂 + 黑色硬质阳极氧化",
                    kind="surface_treatment",
                    evidence="drawing:surface",
                ),
                _field(
                    "tolerance",
                    "同轴度 0.05 mm",
                    kind="geometric_tolerance",
                    evidence="drawing:gdt",
                ),
                _field(
                    "technical_note",
                    "未注尺寸按3D模型；A面不允许接触痕",
                    kind="technical_note",
                    evidence="drawing:note",
                ),
                _field(
                    "quantity",
                    "1000",
                    evidence="message:002",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
                _field(
                    "requested_delivery_date",
                    "15天左右",
                    evidence="message:002",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
            ),
            drawing_message_id="message-001",
            analysis_revision_id="drawing-revision-001",
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="deepseek-v4-pro",
            input_fingerprint="a" * 64,
            captured_at=NOW,
            inquiry_version=7,
            inquiry_input_fingerprint="c" * 64,
            attachments=(
                InquiryAttachmentSnapshot(
                    filename="drawing.pdf",
                    media_type="application/pdf",
                    sha256="b" * 64,
                ),
            ),
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertEqual(result.quote_status, QuoteAnalysisStatus.PRELIMINARY_READY)
        self.assertGreaterEqual(len(result.process_route), 4)
        self.assertIn("thread_machining", {step.key for step in result.process_route})
        self.assertIn("surface_finishing", {step.key for step in result.process_route})
        self.assertEqual(len(result.cost_drivers), 6)
        self.assertIn("delivery_capacity", {item.key for item in result.cost_drivers})
        delivery_driver = next(
            item for item in result.cost_drivers if item.key == "delivery_capacity"
        )
        self.assertIn("15天左右", delivery_driver.reason)
        self.assertIn("thread_coating_allowance", {risk.key for risk in result.risks})
        self.assertIn("special_thread_definition", {risk.key for risk in result.risks})
        self.assertIn("STEP模型", result.missing_inputs)
        self.assertIn("硬质阳极膜厚", result.missing_inputs)
        self.assertLessEqual(len(result.customer_questions), 2)
        self.assertFalse(any("M42" in item for item in result.internal_reviews))
        self.assertIn("图纸我已经看过了", result.recommended_reply)
        self.assertEqual(result.case_fingerprint, case.input_fingerprint)
        self.assertEqual(result.source_message_id, "message-002")
        self.assertEqual(result.source_analysis_revision_id, "drawing-revision-001")
        self.assertEqual(result.source_decision_ids, ())
        self.assertEqual(result.source_inquiry_version, 7)
        self.assertEqual(result.source_inquiry_input_fingerprint, "c" * 64)
        replayed = manufacturing_analysis_from_payload(
            manufacturing_analysis_payload(result),
            created_at=NOW,
        )
        self.assertEqual(replayed.source_message_id, result.source_message_id)
        self.assertEqual(
            replayed.source_analysis_revision_id,
            result.source_analysis_revision_id,
        )
        self.assertEqual(replayed.source_inquiry_version, 7)
        self.assertEqual(replayed.source_inquiry_input_fingerprint, "c" * 64)
        work_types = {item.work_type for item in result.manual_work_items}
        self.assertIn(ManualWorkType.CUSTOMER_QUESTION, work_types)
        self.assertIn(ManualWorkType.INTERNAL_ENGINEERING, work_types)
        self.assertTrue(
            all(
                not item.owner_action_required
                for item in result.manual_work_items
                if item.work_type is ManualWorkType.CUSTOMER_QUESTION
            )
        )

    def test_analysis_keeps_all_customer_questions_for_collapsed_overflow(self) -> None:
        missing = tuple(
            InquiryFieldSnapshot(
                field=field,
                value=None,
                source=InquiryFieldSource.SYSTEM,
                status=InquiryFieldStatus.MISSING,
                evidence_refs=(),
                updated_at=NOW,
            )
            for field in (
                "part_name_or_use",
                "material",
                "quantity",
                "tolerance",
                "surface_treatment",
                "requested_delivery_date",
            )
        )
        case = InquiryCaseSnapshot(
            conversation_id="conversation-overflow",
            inquiry_id="inquiry-overflow",
            latest_message_id="message-overflow",
            latest_message_text="请帮我报价。",
            fields=missing,
            drawing_message_id=None,
            analysis_revision_id=None,
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="deepseek-v4-pro",
            input_fingerprint="f" * 64,
            captured_at=NOW,
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertEqual(len(result.customer_questions), 6)
        self.assertIn("方便说一下零件名称或用途吗？", result.customer_questions)
        self.assertIn("您希望什么时候交货？", result.customer_questions)

    def test_uncertain_drawing_facts_do_not_change_the_quote_brief(self) -> None:
        case = InquiryCaseSnapshot(
            conversation_id="conversation-uncertain",
            inquiry_id="inquiry-uncertain",
            latest_message_id="message-uncertain",
            latest_message_text="6061-T6，100件，30天交付。",
            fields=(
                _field("material", "6061-T6", kind="material", evidence="drawing:material"),
                _field(
                    "quantity",
                    "100",
                    evidence="message:uncertain",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
                _field(
                    "requested_delivery_date",
                    "30天",
                    evidence="message:uncertain",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
                _field(
                    "technical_note",
                    "未注尺寸必须依据3D模型",
                    kind="technical_note",
                    evidence="drawing:uncertain-note",
                    status=InquiryFieldStatus.UNCERTAIN,
                    confidence=0.31,
                ),
                _field(
                    "thread",
                    "M42×4(P1)-6g",
                    kind="thread",
                    evidence="drawing:uncertain-thread",
                    status=InquiryFieldStatus.UNCERTAIN,
                    confidence=0.30,
                ),
            ),
            drawing_message_id="message-uncertain",
            analysis_revision_id="revision-uncertain",
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="deepseek-v4-pro",
            input_fingerprint="1" * 64,
            captured_at=NOW,
            attachments=(
                InquiryAttachmentSnapshot(
                    filename="drawing.pdf",
                    media_type="application/pdf",
                    sha256="2" * 64,
                ),
            ),
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertNotIn("STEP模型", result.missing_inputs)
        self.assertFalse(any("M42" in item for item in result.internal_reviews))

    def test_verified_inspection_requirement_satisfies_anodize_thickness_input(self) -> None:
        case = InquiryCaseSnapshot(
            conversation_id="conversation-anodize-thickness",
            inquiry_id="inquiry-anodize-thickness",
            latest_message_id="message-anodize-thickness",
            latest_message_text="100 件，表面处理按图。",
            fields=(
                _field(
                    "material",
                    "6061-T6",
                    kind="material",
                    evidence="drawing:material",
                ),
                _field(
                    "quantity",
                    "100",
                    evidence="message:anodize-thickness",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
                _field(
                    "surface_treatment",
                    "黑色硬质阳极氧化",
                    kind="surface_treatment",
                    evidence="drawing:surface",
                ),
                _field(
                    "inspection_requirement",
                    "硬质阳极膜厚 20±2 μm，按 ISO 2360 检验",
                    kind="inspection_requirement",
                    evidence="drawing:inspection",
                ),
            ),
            drawing_message_id="message-anodize-thickness",
            analysis_revision_id="revision-anodize-thickness",
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="deepseek-v4-pro",
            input_fingerprint="7" * 64,
            captured_at=NOW,
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertNotIn("硬质阳极膜厚", result.missing_inputs)
        self.assertFalse(any("膜厚" in item for item in result.customer_questions))

    def test_authoritative_inquiry_fact_supersedes_legacy_drawing_observation(
        self,
    ) -> None:
        authoritative_evidence = "inquiry:inquiry-authoritative:requirements:v4"
        case = InquiryCaseSnapshot(
            conversation_id="conversation-authoritative",
            inquiry_id="inquiry-authoritative",
            latest_message_id="message-authoritative",
            latest_message_text="材料由老板确认，数量100件。",
            fields=(
                _field(
                    "material",
                    "6061-T6",
                    kind="material",
                    evidence="drawing:material:legacy",
                ),
                _field(
                    "material",
                    "7075-T6",
                    evidence=authoritative_evidence,
                    source=InquiryFieldSource.OWNER,
                    status=InquiryFieldStatus.CONFIRMED,
                    confidence=None,
                ),
                _field(
                    "quantity",
                    "100",
                    evidence="message:authoritative",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
            ),
            drawing_message_id="message-drawing",
            analysis_revision_id="drawing-revision-legacy",
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="deepseek-v4-pro",
            input_fingerprint="9" * 64,
            captured_at=NOW,
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        material_summary = result.core_conclusions[0]
        material_driver = next(
            item for item in result.cost_drivers if item.key == "material"
        )
        self.assertIn("7075-T6", material_summary)
        self.assertNotIn("6061-T6", material_summary)
        self.assertIn("7075-T6", material_driver.reason)
        self.assertNotIn("6061-T6", material_driver.reason)
        self.assertEqual(material_driver.evidence_refs, (authoritative_evidence,))
        self.assertNotIn("threads", {item.key for item in result.cost_drivers})

    def test_uncertain_drawing_field_stays_internal_instead_of_duplicate_customer_question(
        self,
    ) -> None:
        case = InquiryCaseSnapshot(
            conversation_id="conversation-review",
            inquiry_id="inquiry-review",
            latest_message_id="message-review",
            latest_message_text="请按图报价100件。",
            fields=(
                _field(
                    "quantity",
                    "100",
                    evidence="message:review",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
                _field(
                    "material",
                    "6061-T6",
                    kind="material",
                    evidence="drawing:uncertain-material",
                    status=InquiryFieldStatus.UNCERTAIN,
                    confidence=0.41,
                ),
                InquiryFieldSnapshot(
                    field="material",
                    value=None,
                    source=InquiryFieldSource.SYSTEM,
                    status=InquiryFieldStatus.MISSING,
                    evidence_refs=(),
                    updated_at=NOW,
                ),
            ),
            drawing_message_id="message-review",
            analysis_revision_id="revision-review",
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="deepseek-v4-pro",
            input_fingerprint="3" * 64,
            captured_at=NOW,
            open_quote_review_ids=("review-material",),
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertEqual(result.quote_status, QuoteAnalysisStatus.MANUAL_REQUIRED)
        self.assertNotIn("材料要求", result.missing_inputs)
        self.assertFalse(any("材料" in item for item in result.customer_questions))

    def test_uncertain_drawing_weight_without_unit_becomes_customer_question(
        self,
    ) -> None:
        case = InquiryCaseSnapshot(
            conversation_id="conversation-weight-unit",
            inquiry_id="inquiry-weight-unit",
            latest_message_id="message-weight-unit",
            latest_message_text="100件，按图报价。",
            fields=(
                _field("material", "6061-T6", kind="material", evidence="drawing:material"),
                _field(
                    "quantity",
                    "100",
                    evidence="message:weight-unit",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
                _field(
                    "weight",
                    "36.429",
                    kind="weight",
                    evidence="drawing:weight:1",
                    status=InquiryFieldStatus.UNCERTAIN,
                    confidence=0.95,
                ),
                InquiryFieldSnapshot(
                    field="tolerance",
                    value=None,
                    source=InquiryFieldSource.SYSTEM,
                    status=InquiryFieldStatus.MISSING,
                    evidence_refs=(),
                    updated_at=NOW,
                ),
            ),
            drawing_message_id="message-weight-unit",
            analysis_revision_id="revision-weight-unit",
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="kimi-k2.6",
            input_fingerprint="4" * 64,
            captured_at=NOW,
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertIn("重量单位", result.missing_inputs)
        self.assertIn(
            "图纸上的重量写的是 36.429，但没有注明单位。"
            "请问是克还是公斤？",
            result.customer_questions,
        )
        self.assertFalse(
            any("推测单位为" in item or "单位应为" in item for item in result.customer_questions)
        )
        customer_work = tuple(
            item
            for item in result.manual_work_items
            if item.work_type is ManualWorkType.CUSTOMER_QUESTION
            and item.affected_field == "weight_unit"
        )
        self.assertEqual(len(customer_work), 1)
        self.assertFalse(customer_work[0].owner_action_required)
        self.assertEqual(customer_work[0].affected_field, "weight_unit")
        self.assertEqual(customer_work[0].candidate_values, ("g", "kg"))
        self.assertIsNone(customer_work[0].suggested_value)
        self.assertEqual(customer_work[0].evidence_refs, ("drawing:weight:1",))
        self.assertNotIn("按零件尺寸判断", result.recommended_reply)

    def test_model_extracted_size_allows_a_conditional_weight_unit_guess(self) -> None:
        case = InquiryCaseSnapshot(
            conversation_id="conversation-weight-size",
            inquiry_id="inquiry-weight-size",
            latest_message_id="message-weight-size",
            latest_message_text="100件，按图报价。",
            fields=(
                _field("material", "6061-T6", kind="material", evidence="drawing:material"),
                _field(
                    "quantity",
                    "100",
                    evidence="message:weight-size",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
                _field(
                    "weight",
                    "36.429",
                    kind="weight",
                    evidence="drawing:weight:size",
                    status=InquiryFieldStatus.UNCERTAIN,
                    confidence=0.95,
                ),
                _field(
                    "unresolved_annotation",
                    "overall size | 70 x 100 x 30 mm",
                    kind="unresolved_annotation",
                    evidence="drawing:model-size:1",
                    status=InquiryFieldStatus.UNCERTAIN,
                    confidence=0.82,
                ),
            ),
            drawing_message_id="message-weight-size",
            analysis_revision_id="revision-weight-size",
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="kimi-k2.6",
            input_fingerprint="5" * 64,
            captured_at=NOW,
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertIn(
            "图纸上的重量写的是 36.429。结合零件尺寸看，"
            "我理解单位是克，请问对吗？如果是公斤，也请告诉我。",
            result.customer_questions,
        )
        weight_work = next(
            item
            for item in result.manual_work_items
            if item.affected_field == "weight_unit"
        )
        self.assertEqual(weight_work.candidate_values, ("g", "kg"))
        self.assertEqual(weight_work.suggested_value, "g")
        self.assertEqual(
            weight_work.evidence_refs,
            ("drawing:weight:size", "drawing:model-size:1"),
        )

    def test_dimension_clusters_allow_a_natural_conditional_g_question(
        self,
    ) -> None:
        case = InquiryCaseSnapshot(
            conversation_id="conversation-weight-dimension-clusters",
            inquiry_id="inquiry-weight-dimension-clusters",
            latest_message_id="message-weight-dimension-clusters",
            latest_message_text="100件，按图报价。",
            fields=(
                _field("material", "6061 Alloy", kind="material", evidence="drawing:material"),
                _field(
                    "quantity",
                    "100",
                    evidence="message:weight-dimension-clusters",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
                _field(
                    "weight",
                    "36.429",
                    kind="weight",
                    evidence="drawing:weight:dimension-clusters",
                    status=InquiryFieldStatus.UNCERTAIN,
                    confidence=0.95,
                ),
                _field(
                    "unresolved_annotation",
                    (
                        "dimension text cluster | nominal 21.7 | sign + | deviation 0.1 / "
                        "dimension text cluster | nominal 44 h9 | sign - | deviation 0.062 / "
                        "dimension text cluster | nominal 46.8 | sign - | deviation 0.1"
                    ),
                    kind="unresolved_annotation",
                    evidence="drawing:dimension-clusters:1",
                    status=InquiryFieldStatus.UNCERTAIN,
                    confidence=0.82,
                ),
            ),
            drawing_message_id="message-weight-dimension-clusters",
            analysis_revision_id="revision-weight-dimension-clusters",
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="kimi-k2.6",
            input_fingerprint="6" * 64,
            captured_at=NOW,
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertIn(
            "图纸上的重量写的是 36.429。结合零件尺寸看，"
            "我理解单位是克，请问对吗？如果是公斤，也请告诉我。",
            result.customer_questions,
        )
        self.assertFalse(
            any(
                "请选择" in question or "A." in question or "B." in question
                for question in result.customer_questions
            )
        )
        weight_work = next(
            item
            for item in result.manual_work_items
            if item.affected_field == "weight_unit"
        )
        self.assertEqual(weight_work.candidate_values, ("g", "kg"))
        self.assertEqual(weight_work.suggested_value, "g")
        self.assertEqual(
            weight_work.evidence_refs,
            (
                "drawing:weight:dimension-clusters",
                "drawing:dimension-clusters:1",
            ),
        )

    def test_conflicting_drawing_weight_stays_in_owner_review(self) -> None:
        weight_conflict = DrawingReviewItemSnapshot(
            id="review-drawing-weight-conflict",
            review_type=DrawingReviewType.CONFLICT,
            code="drawing_fact_conflict:weight",
            severity="blocker",
            affected_field="weight",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="candidate-weight-a",
                    value="36.429",
                    confidence=0.92,
                ),
                DrawingReviewCandidateSnapshot(
                    id="candidate-weight-b",
                    value="0.036429",
                    confidence=0.88,
                ),
            ),
        )
        case = InquiryCaseSnapshot(
            conversation_id="conversation-weight-conflict",
            inquiry_id="inquiry-weight-conflict",
            latest_message_id="message-weight-conflict",
            latest_message_text="100件，按图报价。",
            fields=(
                _field("material", "6061-T6", kind="material", evidence="drawing:material"),
                _field(
                    "quantity",
                    "100",
                    evidence="message:weight-conflict",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
                _field(
                    "weight",
                    "36.429 / 0.036429",
                    kind="weight",
                    evidence="drawing:weight:conflict",
                    status=InquiryFieldStatus.CONFLICT,
                    confidence=0.72,
                ),
            ),
            drawing_message_id="message-weight-conflict",
            analysis_revision_id="revision-weight-conflict",
            drawing_analyses=(
                DrawingAnalysisSnapshot(
                    attachment_id="attachment-weight-conflict",
                    attachment_sha256="a" * 64,
                    disposition="review_required",
                    facts=(),
                    blocker_codes=("drawing_fact_conflict:weight",),
                    parser_version="fixture-v3",
                    review_items=(weight_conflict,),
                ),
            ),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="kimi-k2.6",
            input_fingerprint="a" * 64,
            captured_at=NOW,
            open_quote_review_ids=(weight_conflict.id,),
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertFalse(
            any("重量" in item for item in result.customer_questions)
        )
        blocker = next(
            item
            for item in result.manual_work_items
            if item.work_type is ManualWorkType.QUOTE_BLOCKER
        )
        self.assertTrue(blocker.owner_action_required)
        self.assertEqual(
            blocker.candidate_values,
            ("36.429", "0.036429"),
        )

    def test_customer_confirmed_weight_unit_closes_drawing_question(self) -> None:
        case = InquiryCaseSnapshot(
            conversation_id="conversation-weight-unit-resolved",
            inquiry_id="inquiry-weight-unit-resolved",
            latest_message_id="message-weight-unit-resolved",
            latest_message_text="重量单位是 g。",
            fields=(
                _field("material", "6061-T6", kind="material", evidence="drawing:material"),
                _field(
                    "quantity",
                    "100",
                    evidence="message:weight-unit",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
                _field(
                    "weight",
                    "36.429",
                    kind="weight",
                    evidence="drawing:weight:1",
                    status=InquiryFieldStatus.UNCERTAIN,
                    confidence=0.95,
                ),
                _field(
                    "weight_unit",
                    "g",
                    evidence="message:weight-unit-resolved",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
            ),
            drawing_message_id="message-weight-unit",
            analysis_revision_id="revision-weight-unit",
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="deepseek-v4-pro",
            input_fingerprint="5" * 64,
            captured_at=NOW,
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertNotIn("重量单位", result.missing_inputs)
        self.assertFalse(any("应为 g（克）" in item for item in result.customer_questions))

    def test_open_drawing_dimension_unit_review_becomes_customer_question(self) -> None:
        unit_review = DrawingReviewItemSnapshot(
            id="review-drawing-unit",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_unit_not_declared",
            severity="high",
            affected_field="declared_unit",
        )
        case = InquiryCaseSnapshot(
            conversation_id="conversation-drawing-unit",
            inquiry_id="inquiry-drawing-unit",
            latest_message_id="message-drawing-unit",
            latest_message_text="100件，按图报价。",
            fields=(
                _field("material", "6061-T6", kind="material", evidence="drawing:material"),
                _field(
                    "quantity",
                    "100",
                    evidence="message:drawing-unit",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
            ),
            drawing_message_id="message-drawing-unit",
            analysis_revision_id="revision-drawing-unit",
            drawing_analyses=(
                DrawingAnalysisSnapshot(
                    attachment_id="attachment-drawing-unit",
                    attachment_sha256="6" * 64,
                    disposition="review_required",
                    facts=(),
                    blocker_codes=("drawing_unit_not_declared",),
                    parser_version="fixture-v3",
                    review_items=(unit_review,),
                ),
            ),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="kimi-k2.6",
            input_fingerprint="6" * 64,
            captured_at=NOW,
            open_quote_review_ids=("review-drawing-unit",),
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertIn("图纸尺寸单位", result.missing_inputs)
        self.assertIn(
            "图纸没有注明尺寸单位，请问图上的尺寸是毫米还是英寸？",
            result.customer_questions,
        )
        self.assertFalse(
            any("推测图纸单位" in item or "单位应为" in item for item in result.customer_questions)
        )
        blockers = tuple(
            item
            for item in result.manual_work_items
            if item.work_type is ManualWorkType.QUOTE_BLOCKER
        )
        self.assertEqual(blockers, ())
        question = next(
            item
            for item in result.manual_work_items
            if item.work_type is ManualWorkType.CUSTOMER_QUESTION
        )
        self.assertEqual(question.source_review_ids, ("review-drawing-unit",))
        self.assertIsNone(question.suggested_value)

    def test_model_extracted_size_allows_conditional_drawing_unit_guess(self) -> None:
        unit_review = DrawingReviewItemSnapshot(
            id="review-drawing-unit-with-size",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_unit_not_declared",
            severity="high",
            affected_field="declared_unit",
        )
        case = InquiryCaseSnapshot(
            conversation_id="conversation-drawing-unit-with-size",
            inquiry_id="inquiry-drawing-unit-with-size",
            latest_message_id="message-drawing-unit-with-size",
            latest_message_text="100件，按图报价。",
            fields=(
                _field("material", "6061-T6", kind="material", evidence="drawing:material"),
                _field(
                    "quantity",
                    "100",
                    evidence="message:drawing-unit-with-size",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
                _field(
                    "unresolved_annotation",
                    "overall size | 70 x 100 x 30 mm",
                    kind="unresolved_annotation",
                    evidence="drawing:model-size:unit",
                    status=InquiryFieldStatus.UNCERTAIN,
                    confidence=0.82,
                ),
            ),
            drawing_message_id="message-drawing-unit-with-size",
            analysis_revision_id="revision-drawing-unit-with-size",
            drawing_analyses=(
                DrawingAnalysisSnapshot(
                    attachment_id="attachment-drawing-unit-with-size",
                    attachment_sha256="6" * 64,
                    disposition="review_required",
                    facts=(),
                    blocker_codes=("drawing_unit_not_declared",),
                    parser_version="fixture-v3",
                    review_items=(unit_review,),
                ),
            ),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="kimi-k2.6",
            input_fingerprint="6" * 64,
            captured_at=NOW,
            open_quote_review_ids=("review-drawing-unit-with-size",),
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertIn(
            "图纸没有注明尺寸单位。结合图上的尺寸看，"
            "我理解应该按毫米计算，请问对吗？如果是英寸，也请告诉我。",
            result.customer_questions,
        )
        question = next(
            item
            for item in result.manual_work_items
            if item.affected_field == "drawing_unit"
        )
        self.assertEqual(question.suggested_value, "mm")

    def test_conflicting_drawing_units_stay_in_owner_review(self) -> None:
        unit_conflict = DrawingReviewItemSnapshot(
            id="review-drawing-unit-conflict",
            review_type=DrawingReviewType.CONFLICT,
            code="drawing_fact_conflict:declared_unit",
            severity="blocker",
            affected_field="declared_unit",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="candidate-unit-mm",
                    value="mm",
                    confidence=0.92,
                ),
                DrawingReviewCandidateSnapshot(
                    id="candidate-unit-inch",
                    value="inch",
                    confidence=0.88,
                ),
            ),
        )
        case = InquiryCaseSnapshot(
            conversation_id="conversation-drawing-unit-conflict",
            inquiry_id="inquiry-drawing-unit-conflict",
            latest_message_id="message-drawing-unit-conflict",
            latest_message_text="100件，按图报价。",
            fields=(
                _field("material", "6061-T6", kind="material", evidence="drawing:material"),
                _field(
                    "quantity",
                    "100",
                    evidence="message:drawing-unit-conflict",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
            ),
            drawing_message_id="message-drawing-unit-conflict",
            analysis_revision_id="revision-drawing-unit-conflict",
            drawing_analyses=(
                DrawingAnalysisSnapshot(
                    attachment_id="attachment-drawing-unit-conflict",
                    attachment_sha256="b" * 64,
                    disposition="review_required",
                    facts=(),
                    blocker_codes=("drawing_fact_conflict:declared_unit",),
                    parser_version="fixture-v3",
                    review_items=(unit_conflict,),
                ),
            ),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="kimi-k2.6",
            input_fingerprint="b" * 64,
            captured_at=NOW,
            open_quote_review_ids=(unit_conflict.id,),
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertFalse(
            any("尺寸单位" in item for item in result.customer_questions)
        )
        blocker = next(
            item
            for item in result.manual_work_items
            if item.work_type is ManualWorkType.QUOTE_BLOCKER
        )
        self.assertTrue(blocker.owner_action_required)
        self.assertEqual(blocker.source_review_ids, ())
        self.assertEqual(blocker.candidate_values, ("mm", "inch"))

    def test_open_thread_review_becomes_customer_question(self) -> None:
        thread_review = DrawingReviewItemSnapshot(
            id="review-thread-spec",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_scope_uncertain",
            severity="warning",
            affected_field="thread",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="candidate-m25",
                    value="2×M2.5-6H",
                    confidence=0.62,
                ),
            ),
        )
        case = InquiryCaseSnapshot(
            conversation_id="conversation-thread-spec",
            inquiry_id="inquiry-thread-spec",
            latest_message_id="message-thread-spec",
            latest_message_text="100件，按图报价。",
            fields=(
                _field("material", "6061-T6", kind="material", evidence="drawing:material"),
                _field(
                    "quantity",
                    "100",
                    evidence="message:thread-spec",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
            ),
            drawing_message_id="message-thread-spec",
            analysis_revision_id="revision-thread-spec",
            drawing_analyses=(
                DrawingAnalysisSnapshot(
                    attachment_id="attachment-thread-spec",
                    attachment_sha256="7" * 64,
                    disposition="review_required",
                    facts=(),
                    blocker_codes=(),
                    parser_version="fixture-v3",
                    review_items=(thread_review,),
                ),
            ),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="kimi-k2.6",
            input_fingerprint="7" * 64,
            captured_at=NOW,
            open_quote_review_ids=("review-thread-spec",),
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertIn("螺纹深度或牙底尺寸", result.missing_inputs)
        question = next(
            item for item in result.customer_questions if "螺纹" in item
        )
        self.assertIn("2×M2.5-6H", question)
        self.assertIn("STEP", question)
        blockers = tuple(
            item
            for item in result.manual_work_items
            if item.work_type is ManualWorkType.QUOTE_BLOCKER
        )
        self.assertEqual(blockers, ())

        resolved_case = replace(case, open_quote_review_ids=())
        resolved = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(resolved_case)
        self.assertFalse(any("螺纹" in item for item in resolved.customer_questions))

    def test_thread_question_uses_three_normalized_callouts_from_duplicate_ocr(
        self,
    ) -> None:
        review = DrawingReviewItemSnapshot(
            id="review-thread-duplicate-ocr",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_scope_uncertain",
            severity="warning",
            affected_field="thread",
            candidates=tuple(
                DrawingReviewCandidateSnapshot(
                    id=f"candidate-thread-{index}",
                    value=value,
                    confidence=0.8,
                )
                for index, value in enumerate(
                    (
                        "M43×0.5-6H/0.4×45°",
                        "M43x0.5-6H/0.4x45°",
                        "2×M2,5-6H/0,25×45°*",
                        "M42x4P11-6g",
                        "M42×4(P1)-6g",
                        "2xM2.5-6H/0.25x45°",
                    ),
                    start=1,
                )
            ),
        )
        case = InquiryCaseSnapshot(
            conversation_id="conversation-thread-duplicate-ocr",
            inquiry_id="inquiry-thread-duplicate-ocr",
            latest_message_id="message-thread-duplicate-ocr",
            latest_message_text="100件，按图报价。",
            fields=(
                _field("material", "6061-T6", kind="material", evidence="drawing:material"),
                _field(
                    "quantity",
                    "100",
                    evidence="message:thread-duplicate-ocr",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
            ),
            drawing_message_id="message-thread-duplicate-ocr",
            analysis_revision_id="revision-thread-duplicate-ocr",
            drawing_analyses=(
                DrawingAnalysisSnapshot(
                    attachment_id="attachment-thread-duplicate-ocr",
                    attachment_sha256="8" * 64,
                    disposition="review_required",
                    facts=(),
                    blocker_codes=(),
                    parser_version="fixture-v3",
                    review_items=(review,),
                ),
            ),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="kimi-k2.6",
            input_fingerprint="8" * 64,
            captured_at=NOW,
            open_quote_review_ids=(review.id,),
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        question = next(item for item in result.customer_questions if "螺纹" in item)
        self.assertEqual(question.count("M43"), 1)
        self.assertEqual(question.count("M42"), 1)
        self.assertEqual(question.count("M2.5"), 1)
        self.assertNotIn("P11", question)
        work_item = next(
            item
            for item in result.manual_work_items
            if item.affected_field == "thread"
            and item.work_type is ManualWorkType.CUSTOMER_QUESTION
        )
        self.assertEqual(
            set(work_item.candidate_values),
            {
                "M42×4(P1)-6g",
                "M43×0.5-6H/0.4×45°",
                "2×M2.5-6H/0.25×45°",
            },
        )

    def test_missing_3d_model_becomes_customer_question_until_step_uploaded(self) -> None:
        note_fact = DrawingFactSnapshot(
            kind="technical_note",
            value="3.未注尺寸按3D模型制作。",
            confidence=0.9,
            evidence_ref=f"drawing:{'8' * 64}:page:1:line:30",
            requires_owner_confirmation=False,
        )
        analyses = (
            DrawingAnalysisSnapshot(
                attachment_id="attachment-3d",
                attachment_sha256="8" * 64,
                disposition="analyzed",
                facts=(note_fact,),
                blocker_codes=(),
                parser_version="fixture-v3",
            ),
        )
        base_kwargs = {
            "conversation_id": "conversation-3d",
            "inquiry_id": "inquiry-3d",
            "latest_message_id": "message-3d",
            "latest_message_text": "100件，按图报价。",
            "fields": (
                _field("material", "6061-T6", kind="material", evidence="drawing:material"),
                _field(
                    "quantity",
                    "100",
                    evidence="message:3d",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
            ),
            "drawing_message_id": "message-3d",
            "analysis_revision_id": "revision-3d",
            "drawing_analyses": analyses,
            "decision_ids": (),
            "knowledge_version": "knowledge-v1",
            "rule_version": "rules-v1",
            "model_version": "kimi-k2.6",
            "input_fingerprint": "8" * 64,
            "captured_at": NOW,
        }
        module = ManufacturingAnalysisModule(clock=lambda: NOW)

        without_step = module.analyze(InquiryCaseSnapshot(**base_kwargs))
        self.assertIn("3D模型", without_step.missing_inputs)
        self.assertIn(
            "另外，图纸注明未标尺寸要按 3D 模型制作，"
            "麻烦提供一下对应的 STEP 文件。",
            without_step.customer_questions,
        )

        with_step = module.analyze(
            InquiryCaseSnapshot(
                **base_kwargs,
                attachments=(
                    InquiryAttachmentSnapshot(
                        filename="part.step",
                        media_type="application/step",
                        sha256="9" * 64,
                    ),
                ),
            )
        )
        self.assertFalse(any("STEP" in item for item in with_step.customer_questions))

    def test_complete_ordinary_inquiry_requires_no_owner_operations(self) -> None:
        case = InquiryCaseSnapshot(
            conversation_id="conversation-complete",
            inquiry_id="inquiry-complete",
            latest_message_id="message-complete",
            latest_message_text="100件，材料6061-T6，普通车削件。",
            fields=(
                _field("material", "6061-T6", kind="material", evidence="drawing:material"),
                _field(
                    "quantity",
                    "100",
                    evidence="message:complete",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
            ),
            drawing_message_id=None,
            analysis_revision_id=None,
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="deepseek-v4-pro",
            input_fingerprint="c" * 64,
            captured_at=NOW,
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertEqual(result.quote_status, QuoteAnalysisStatus.FORMAL_READY)
        self.assertEqual(result.owner_action_count, 0)
        self.assertTrue(
            all(
                item.work_type in {ManualWorkType.QUICK_CONFIRM, ManualWorkType.HIDDEN}
                for item in result.manual_work_items
            )
        )

        blocked = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(
            replace(
                case,
                input_fingerprint="d" * 64,
                open_quote_review_ids=("review-true-conflict",),
            )
        )
        self.assertEqual(blocked.quote_status, QuoteAnalysisStatus.MANUAL_REQUIRED)
        self.assertEqual(blocked.manual_work_items[0].work_type, ManualWorkType.QUOTE_BLOCKER)
        self.assertTrue(blocked.manual_work_items[0].owner_action_required)

        resolved = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(
            replace(
                case,
                input_fingerprint="e" * 64,
                drawing_analyses=(
                    DrawingAnalysisSnapshot(
                        attachment_id="attachment-resolved",
                        attachment_sha256="f" * 64,
                        disposition="review_required",
                        facts=(),
                        blocker_codes=("drawing_fact_conflict:material",),
                        parser_version="fixture-v3",
                    ),
                ),
                open_quote_review_ids=(),
            )
        )
        self.assertEqual(resolved.quote_status, QuoteAnalysisStatus.FORMAL_READY)

        legacy_payload = manufacturing_analysis_payload(result)
        legacy_payload.pop("manual_work_items")
        legacy_payload.pop("source_message_id")
        legacy_payload.pop("source_analysis_revision_id")
        legacy_payload.pop("source_decision_ids")
        legacy_payload.pop("source_inquiry_version")
        legacy_payload.pop("source_inquiry_input_fingerprint")
        replayed = manufacturing_analysis_from_payload(legacy_payload, created_at=NOW)
        self.assertEqual(replayed.manual_work_items, ())
        self.assertIsNone(replayed.source_message_id)
        self.assertIsNone(replayed.source_analysis_revision_id)
        self.assertEqual(replayed.source_decision_ids, ())
        self.assertIsNone(replayed.source_inquiry_version)
        self.assertIsNone(replayed.source_inquiry_input_fingerprint)

    def test_drawing_failure_retries_before_owner_escalation_and_stops_at_v3(
        self,
    ) -> None:
        failed = DrawingAnalysisSnapshot(
            attachment_id="attachment-retry-policy",
            attachment_sha256="a" * 64,
            disposition="failed",
            facts=(),
            blocker_codes=("drawing_analysis_failed",),
            parser_version="none",
        )
        case = InquiryCaseSnapshot(
            conversation_id="conversation-retry-policy",
            inquiry_id="inquiry-retry-policy",
            latest_message_id="message-retry-policy",
            latest_message_text="请按图报价。",
            fields=(),
            drawing_message_id="message-retry-policy",
            analysis_revision_id="revision-retry-policy",
            drawing_analyses=(failed,),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="kimi-k2.6",
            input_fingerprint="a" * 64,
            captured_at=NOW,
            drawing_analysis_version=1,
        )
        module = ManufacturingAnalysisModule(clock=lambda: NOW)

        retrying = module.analyze(case)
        exhausted = module.analyze(
            replace(
                case,
                input_fingerprint="b" * 64,
                drawing_analysis_version=3,
            )
        )

        self.assertTrue(
            any(
                item.work_type is ManualWorkType.SYSTEM_RETRY
                for item in retrying.manual_work_items
            )
        )
        self.assertFalse(
            any(
                item.work_type is ManualWorkType.QUOTE_BLOCKER
                for item in retrying.manual_work_items
            )
        )
        self.assertFalse(
            any(
                item.work_type is ManualWorkType.SYSTEM_RETRY
                for item in exhausted.manual_work_items
            )
        )
        self.assertTrue(
            any(
                item.work_type is ManualWorkType.QUOTE_BLOCKER
                and item.owner_action_required
                for item in exhausted.manual_work_items
            )
        )

    def test_each_open_drawing_blocker_keeps_field_candidates_and_subject(self) -> None:
        reviews = (
            DrawingReviewItemSnapshot(
                id="review-main-thread",
                review_type=DrawingReviewType.CONFLICT,
                code="drawing_fact_conflict:thread",
                severity="high",
                affected_field="thread",
                candidates=(
                    DrawingReviewCandidateSnapshot(
                        id="candidate-m42",
                        value="M42×4(P1)-6g",
                        confidence=0.94,
                        subject_ref="main-thread",
                    ),
                ),
            ),
            DrawingReviewItemSnapshot(
                id="review-side-thread",
                review_type=DrawingReviewType.CONFLICT,
                code="drawing_fact_conflict:thread",
                severity="high",
                affected_field="thread",
                candidates=(
                    DrawingReviewCandidateSnapshot(
                        id="candidate-m25",
                        value="M2.5-6H",
                        confidence=0.92,
                        subject_ref="side-hole",
                    ),
                ),
            ),
        )
        case = InquiryCaseSnapshot(
            conversation_id="conversation-review-items",
            inquiry_id="inquiry-review-items",
            latest_message_id="message-review-items",
            latest_message_text="100件，按图加工。",
            fields=(
                _field("material", "6061-T6", kind="material", evidence="drawing:material"),
                _field(
                    "quantity",
                    "100",
                    evidence="message:review-items",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
            ),
            drawing_message_id="message-review-items",
            analysis_revision_id="revision-review-items",
            drawing_analyses=(
                DrawingAnalysisSnapshot(
                    attachment_id="attachment-review-items",
                    attachment_sha256="f" * 64,
                    disposition="review_required",
                    facts=(),
                    blocker_codes=("drawing_fact_conflict:thread",),
                    parser_version="fixture-v3",
                    review_items=reviews,
                ),
            ),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="deepseek-v4-pro",
            input_fingerprint="f" * 64,
            captured_at=NOW,
            open_quote_review_ids=("review-main-thread", "review-side-thread"),
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)
        blockers = tuple(
            item
            for item in result.manual_work_items
            if item.work_type is ManualWorkType.QUOTE_BLOCKER
        )

        self.assertEqual(len(blockers), 2)
        self.assertEqual(
            {(item.affected_field, item.candidate_values, item.subject_ref) for item in blockers},
            {
                ("thread", ("M42×4(P1)-6g",), "main-thread"),
                ("thread", ("M2.5-6H",), "side-hole"),
            },
        )


if __name__ == "__main__":
    unittest.main()
