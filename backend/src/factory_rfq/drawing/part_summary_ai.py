"""Optional AI composer for the inferential part-summary sections.

Only the three suggestion fields (estimated blank, process route, complex
features) come from a model; everything else on the card is deterministic.
Failures and missing configuration degrade to "待人工评估" and never block
the card.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from .part_summary import SummaryFact

_MAX_SUGGESTION_CHARS = 240


@dataclass(frozen=True, slots=True)
class PartSummarySuggestions:
    estimated_blank: str
    process_route: str
    complex_features: str


class PartSummaryComposer(Protocol):
    def compose(self, *, facts: Sequence[SummaryFact]) -> PartSummarySuggestions | None: ...


class DeepSeekPartSummaryComposer:
    model_id = "deepseek-v4-flash"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.deepseek.com",
        max_input_facts: int = 120,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._max_input_facts = max_input_facts

    def compose(self, *, facts: Sequence[SummaryFact]) -> PartSummarySuggestions | None:
        if not self._api_key or not facts:
            return None
        try:
            from openai import OpenAI
        except ImportError:
            return None
        fact_lines = [
            f"- {fact.kind}: {fact.value}"
            for fact in facts[: self._max_input_facts]
            if fact.value.strip()
        ]
        if not fact_lines:
            return None
        try:
            client = OpenAI(api_key=self._api_key, base_url=self._base_url)
            response = client.chat.completions.create(
                model=self.model_id,
                response_format={"type": "json_object"},
                temperature=0,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "你是机加工报价工程师助理。根据给定的图纸事实,只输出一个 JSON 对象,"
                            "包含三个字符串字段:estimated_blank(预计毛坯,如 Ø50 铝圆棒)、"
                            "process_route(建议工艺路线,工序用 + 连接)、complex_features(复杂特征,"
                            "如槽/窗口数量、台阶孔、薄壁结构)。每条不超过 100 字。只能根据给定事实"
                            "推断,拿不准的字段写“不确定”,禁止编造数值、价格或交期。"
                        ),
                    },
                    {
                        "role": "user",
                        "content": "图纸事实如下:\n" + "\n".join(fact_lines),
                    },
                ],
            )
            content = response.choices[0].message.content
            if not content:
                return None
            payload = json.loads(content)
            return PartSummarySuggestions(
                estimated_blank=_bounded(payload.get("estimated_blank")),
                process_route=_bounded(payload.get("process_route")),
                complex_features=_bounded(payload.get("complex_features")),
            )
        except Exception:
            return None


def _bounded(value: object) -> str:
    text = str(value or "").strip()
    return text[:_MAX_SUGGESTION_CHARS] if text else "不确定"
