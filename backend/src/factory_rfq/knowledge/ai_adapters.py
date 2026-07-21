from __future__ import annotations

import json
from typing import Any

from .file_processing import KnowledgeAnalysis, ParsedSection
from .model import (
    KnowledgeCategory,
    KnowledgeSearchHit,
    SourceLocator,
    StructuredFactDraft,
    StructuredRecordType,
)


class LocalBgeSmallZhEmbedder:
    model_id = "BAAI/bge-small-zh-v1.5"
    dimensions = 512
    _query_instruction = "为这个句子生成表示以用于检索相关文章："

    def __init__(self, *, device: str | None = None) -> None:
        self._device = device
        self._model: Any | None = None

    def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        if not texts:
            return ()
        vectors = self._load_model().encode(
            list(texts),
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        return tuple(tuple(float(value) for value in vector) for vector in vectors)

    def embed_query(self, query: str) -> tuple[float, ...]:
        text = self._query_instruction + query.strip()
        return self.embed((text,))[0]

    def _load_model(self) -> Any:
        if self._model is None:
            try:
                from sentence_transformers import (  # type: ignore[import-not-found,unused-ignore]
                    SentenceTransformer,
                )
            except ImportError as error:  # pragma: no cover - deployment dependency
                raise RuntimeError(
                    "Local BGE embeddings require the knowledge dependency group."
                ) from error
            self._model = SentenceTransformer(self.model_id, device=self._device)
        return self._model


class DeepSeekKnowledgeAnalyzer:
    model_id = "deepseek-v4-flash"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.deepseek.com",
        max_input_chars: int = 48_000,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._max_input_chars = max_input_chars

    def analyze(
        self,
        *,
        category: KnowledgeCategory,
        sections: tuple[ParsedSection, ...],
    ) -> KnowledgeAnalysis:
        if not self._api_key:
            raise RuntimeError("DeepSeek API key is not configured.")
        section_data = [
            {
                "index": index,
                "source": section.source.as_dict(),
                "content": section.content,
            }
            for index, section in enumerate(sections)
        ]
        serialized = json.dumps(section_data, ensure_ascii=False)
        if len(serialized) > self._max_input_chars:
            serialized = serialized[: self._max_input_chars]
        response = _deepseek_client(self._api_key, self._base_url).chat.completions.create(
            model=self.model_id,
            response_format={"type": "json_object"},
            temperature=0,
            messages=[
                {
                    "role": "system",
                    "content": _EXTRACTION_SYSTEM_PROMPT,
                },
                {
                    "role": "user",
                    "content": (
                        f"用户初分类：{category.value}\n"
                        "请分析以下带索引的资料片段，并只返回 JSON：\n" + serialized
                    ),
                },
            ],
        )
        content = response.choices[0].message.content
        if not content:
            raise RuntimeError("DeepSeek returned an empty extraction response.")
        return _analysis_from_json(json.loads(content), sections=sections)


class DeepSeekKnowledgeAnswerer:
    model_id = "deepseek-v4-flash"

    def __init__(self, *, api_key: str, base_url: str = "https://api.deepseek.com") -> None:
        self._api_key = api_key
        self._base_url = base_url

    def answer(
        self,
        *,
        question: str,
        evidence: tuple[KnowledgeSearchHit, ...],
    ) -> str:
        if not self._api_key:
            raise RuntimeError("DeepSeek API key is not configured.")
        evidence_text = "\n\n".join(
            f"[证据 {index}] {hit.document_title} v{hit.document_version} "
            f"{hit.source.as_dict()}\n{hit.content}"
            for index, hit in enumerate(evidence, start=1)
        )
        response = _deepseek_client(self._api_key, self._base_url).chat.completions.create(
            model=self.model_id,
            temperature=0,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "你是机加工厂内部知识助手。只能根据给出的已发布证据回答；"
                        "不得补充常识或猜测。证据不足时只回答：证据不足，无法确认。"
                    ),
                },
                {"role": "user", "content": f"问题：{question}\n\n{evidence_text}"},
            ],
        )
        return (response.choices[0].message.content or "").strip()


def _deepseek_client(api_key: str, base_url: str):  # type: ignore[no-untyped-def]
    try:
        from openai import OpenAI  # type: ignore[import-not-found,unused-ignore]
    except ImportError as error:  # pragma: no cover - deployment dependency
        raise RuntimeError(
            "DeepSeek integration requires the knowledge dependency group."
        ) from error
    return OpenAI(api_key=api_key, base_url=base_url)


def _analysis_from_json(
    value: dict[str, Any],
    *,
    sections: tuple[ParsedSection, ...],
) -> KnowledgeAnalysis:
    fine_categories = tuple(
        str(item).strip() for item in value.get("fine_categories", []) if str(item).strip()
    )
    rag_indexes = tuple(
        sorted(
            {
                int(item)
                for item in value.get("rag_section_indexes", [])
                if isinstance(item, int) and 0 <= item < len(sections)
            }
        )
    )
    facts: list[StructuredFactDraft] = []
    for raw in value.get("structured_facts", []):
        if not isinstance(raw, dict):
            continue
        section_index = int(raw["source_section_index"])
        if not 0 <= section_index < len(sections):
            raise ValueError("Structured fact references an unknown source section.")
        facts.append(
            StructuredFactDraft(
                record_type=StructuredRecordType(str(raw["record_type"])),
                record_key=str(raw["record_key"]).strip(),
                payload=dict(raw["payload"]),
                source=_anchored_source(
                    sections[section_index].source,
                    SourceLocator.from_dict(dict(raw.get("source", {}))),
                ),
                confidence=float(raw["confidence"]),
            )
        )
    warnings = tuple(str(item) for item in value.get("warnings", []))
    return KnowledgeAnalysis(fine_categories, rag_indexes, tuple(facts), warnings)


def _anchored_source(base: SourceLocator, detail: SourceLocator) -> SourceLocator:
    return SourceLocator(
        page=base.page,
        sheet=base.sheet,
        cell_range=detail.cell_range or base.cell_range,
        section=detail.section or base.section,
        line_start=detail.line_start or base.line_start,
        line_end=detail.line_end or base.line_end,
    )


_EXTRACTION_SYSTEM_PROMPT = """你是机加工工厂资料清洗器，不是客服。你的输出必须是一个 JSON 对象：
{
  "fine_categories": ["细分类英文标识"],
  "rag_section_indexes": [适合语义检索的输入片段索引],
    "structured_facts": [{
    "record_type": "material|material_price|machine|process_capability|quality_boundary",
    "record_key": "稳定且可判重的业务键",
    "payload": {},
    "source_section_index": 0,
    "source": {"page": 1, "sheet": "名称", "cell_range": "A1:F2", "section": "章节"},
    "confidence": 0.0
  }],
  "warnings": []
}
不要编造资料中没有的数值或单位。商业条款、包装物流和普通 SOP 只进入 RAG，不要硬塞入五类结构化表。
如果资料明显属于客户图纸、客户合同或单次询单，把 customer_specific_document 放入 warnings，
且返回空的 rag_section_indexes 和 structured_facts。"""
