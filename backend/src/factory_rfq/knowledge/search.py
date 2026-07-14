from __future__ import annotations

from typing import Protocol

from .model import (
    KnowledgeAnswerPreview,
    KnowledgeCitation,
    KnowledgeSearchHit,
)
from .ports import KnowledgeSearchRepository


class QueryEmbedder(Protocol):
    def embed_query(self, query: str) -> tuple[float, ...]: ...


class KnowledgeAnswerer(Protocol):
    model_id: str

    def answer(
        self,
        *,
        question: str,
        evidence: tuple[KnowledgeSearchHit, ...],
    ) -> str: ...


class KnowledgeSearchModule:
    def __init__(
        self,
        *,
        repository: KnowledgeSearchRepository,
        embedder: QueryEmbedder,
        answerer: KnowledgeAnswerer,
        minimum_similarity: float = 0.42,
        result_limit: int = 5,
    ) -> None:
        if not 0 <= minimum_similarity <= 1:
            raise ValueError("Minimum similarity must be between zero and one.")
        if result_limit < 1:
            raise ValueError("Search result limit must be positive.")
        self._repository = repository
        self._embedder = embedder
        self._answerer = answerer
        self._minimum_similarity = minimum_similarity
        self._result_limit = result_limit

    def answer(self, question: str) -> KnowledgeAnswerPreview:
        normalized = question.strip()
        if not normalized:
            raise ValueError("Knowledge question must not be empty.")
        hits = self._repository.search_chunks(
            query_embedding=self._embedder.embed_query(normalized),
            limit=self._result_limit,
        )
        evidence = tuple(hit for hit in hits if hit.similarity >= self._minimum_similarity)
        if not evidence:
            return KnowledgeAnswerPreview(
                answer="当前已发布知识库中没有足够证据回答这个问题。",
                refused=True,
                citations=(),
            )
        answer = self._answerer.answer(question=normalized, evidence=evidence)
        normalized_answer = answer.strip()
        if not normalized_answer or any(
            marker in normalized_answer for marker in ("证据不足", "无法确认")
        ):
            return KnowledgeAnswerPreview(
                answer="当前已发布知识库中没有足够证据回答这个问题。",
                refused=True,
                citations=(),
            )
        return KnowledgeAnswerPreview(
            answer=normalized_answer,
            refused=False,
            citations=tuple(
                KnowledgeCitation(
                    chunk_id=hit.chunk_id,
                    document_id=hit.document_id,
                    document_title=hit.document_title,
                    document_version=hit.document_version,
                    source=hit.source,
                    similarity=hit.similarity,
                )
                for hit in evidence
            ),
        )
