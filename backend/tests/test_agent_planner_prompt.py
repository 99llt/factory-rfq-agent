from __future__ import annotations

import json
import unittest
from dataclasses import replace

from factory_rfq.agent.contracts import (
    CandidateRequirement,
    ConversationModelRequest,
    RequirementField,
)
from factory_rfq.agent.tools.deepseek import (
    DeepSeekConfig,
    DeepSeekConversationModel,
    HttpRequest,
    HttpResponse,
    LocalRuleConversationModel,
)


class RecordingHttpTransport:
    def __init__(self) -> None:
        self.requests: list[HttpRequest] = []

    def post(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        return HttpResponse(
            status_code=200,
            body=json.dumps(
                {
                    "model": "deepseek-v4-pro",
                    "choices": [{"message": {"content": '{"action":"no_reply"}'}}],
                }
            ),
        )


def model_request(
    *,
    message: str,
    candidates: tuple[CandidateRequirement, ...] = (),
) -> ConversationModelRequest:
    return ConversationModelRequest(
        message_id="message-planner",
        message_text=message,
        recent_messages=(),
        candidates=candidates,
        missing_fields=tuple(
            field
            for field in RequirementField
            if field not in {candidate.field for candidate in candidates}
        ),
        clarification_attempts=(),
    )


def requirement(field: RequirementField, value: str) -> CandidateRequirement:
    return CandidateRequirement(
        field=field,
        value=value,
        source_message_id="message-existing",
    )


class AgentPlannerPromptTests(unittest.TestCase):
    def test_deepseek_prompt_requires_a_closed_plan_with_response_composition_last(
        self,
    ) -> None:
        transport = RecordingHttpTransport()
        model = DeepSeekConversationModel(
            config=DeepSeekConfig(api_key="test-key"),
            transport=transport,
        )

        model.complete(model_request(message="请评估这批零件。"))

        payload = json.loads(transport.requests[0].body)
        system_prompt = payload["messages"][0]["content"]
        self.assertIn("next_skills", system_prompt)
        self.assertIn("plan_reason_codes", system_prompt)
        for skill in (
            "process_assessment",
            "quality_assessment",
            "delivery_assessment",
            "quote_readiness",
            "response_composition",
        ):
            self.assertIn(skill, system_prompt)
        self.assertIn("response_composition 必须是最后一步", system_prompt)

    def test_deepseek_request_has_a_hard_output_token_cost_limit(self) -> None:
        transport = RecordingHttpTransport()
        model = DeepSeekConversationModel(
            config=DeepSeekConfig(api_key="test-key", max_output_tokens=600),
            transport=transport,
        )

        model.complete(model_request(message="请评估这批零件。"))

        payload = json.loads(transport.requests[0].body)
        self.assertEqual(payload["max_tokens"], 600)

    def test_remaining_run_budget_can_lower_the_deepseek_output_limit(self) -> None:
        transport = RecordingHttpTransport()
        model = DeepSeekConversationModel(
            config=DeepSeekConfig(api_key="test-key", max_output_tokens=600),
            transport=transport,
        )
        request = replace(
            model_request(message="Please assess this inquiry."),
            max_output_tokens=37,
        )

        input_upper_bound = model.input_token_upper_bound(request)
        model.complete(request)

        payload = json.loads(transport.requests[0].body)
        self.assertGreater(input_upper_bound, 0)
        self.assertEqual(payload["max_tokens"], 37)

    def test_local_fallback_plans_all_five_skills_for_a_complete_ordinary_inquiry(
        self,
    ) -> None:
        candidates = (
            requirement(RequirementField.PART_NAME_OR_USE, "设备定位块"),
            requirement(RequirementField.MATERIAL, "6061-T6"),
            requirement(RequirementField.QUANTITY, "100件"),
            requirement(RequirementField.TOLERANCE, "±0.02mm"),
            requirement(RequirementField.SURFACE_TREATMENT, "阳极氧化"),
            requirement(RequirementField.REQUESTED_DELIVERY_DATE, "2026-08-01"),
        )

        completion = LocalRuleConversationModel().complete(
            model_request(message="以上信息确认，请评估并报价。", candidates=candidates)
        )
        payload = json.loads(completion.content)

        self.assertEqual(
            payload["next_skills"],
            [
                "process_assessment",
                "quality_assessment",
                "delivery_assessment",
                "quote_readiness",
                "response_composition",
            ],
        )
        self.assertTrue(payload["plan_reason_codes"])

    def test_local_fallback_routes_quality_and_delivery_risks_to_their_skills(
        self,
    ) -> None:
        completion = LocalRuleConversationModel().complete(
            model_request(message="航空件公差±0.005mm，明天急交，请尽快报价。")
        )
        payload = json.loads(completion.content)

        self.assertIn("quality_assessment", payload["next_skills"])
        self.assertIn("delivery_assessment", payload["next_skills"])
        self.assertEqual(payload["next_skills"][-1], "response_composition")
        self.assertIn("quality_requirement_detected", payload["plan_reason_codes"])
        self.assertIn("delivery_requirement_detected", payload["plan_reason_codes"])


if __name__ == "__main__":
    unittest.main()
