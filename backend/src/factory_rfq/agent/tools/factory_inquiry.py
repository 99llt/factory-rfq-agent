"""Read-only adapter for approved factory reference data and knowledge."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol, TypeAlias

from factory_rfq.agent.contracts import (
    AutoQuoteReadinessRequest,
    FactoryDataStatus,
    FactoryInquiryRequest,
    FactoryInquiryResult,
    FactoryQueryKind,
    KnowledgeLookupRequest,
    ReferenceLookupRequest,
    ServiceAvailabilityRequest,
)
from factory_rfq.domain.factory import AutoQuoteRequest, FactoryCatalog
from factory_rfq.knowledge import KnowledgeSearchModule, ReferenceDataModule
from factory_rfq.knowledge.model import (
    KnowledgeCitation,
    MachineView,
    MaterialPriceView,
    MaterialView,
    ProcessCapabilityView,
    QualityBoundaryView,
)


class FactoryCatalogProvider(Protocol):
    def get(self, *, as_of: datetime) -> FactoryCatalog | None: ...


ReferenceRecord: TypeAlias = (
    MaterialView | MaterialPriceView | MachineView | ProcessCapabilityView | QualityBoundaryView
)


@dataclass(frozen=True, slots=True)
class LiveFactoryInquiryTool:
    reference_data: ReferenceDataModule
    knowledge_search: KnowledgeSearchModule | None = None
    catalog_provider: FactoryCatalogProvider | None = None

    tool_id = "live-factory-inquiry-v1"

    def execute(self, request: FactoryInquiryRequest) -> FactoryInquiryResult:
        if isinstance(request, ReferenceLookupRequest):
            return self._reference_lookup(request)
        if isinstance(request, KnowledgeLookupRequest):
            return self._knowledge_lookup(request)
        if isinstance(request, ServiceAvailabilityRequest):
            return self._service_availability(request)
        if isinstance(request, AutoQuoteReadinessRequest):
            return self._auto_quote_readiness(request)
        raise TypeError("Unsupported factory inquiry request.")

    def _reference_lookup(self, request: ReferenceLookupRequest) -> FactoryInquiryResult:
        key = request.lookup_key.strip()
        stale_price_records: tuple[MaterialPriceView, ...] = ()
        try:
            records: tuple[ReferenceRecord, ...]
            if request.kind is FactoryQueryKind.MATERIAL:
                records = self.reference_data.materials(material_grade=key)
            elif request.kind is FactoryQueryKind.MATERIAL_PRICE:
                price_records = self.reference_data.material_prices(material_grade=key)
                current_prices = tuple(
                    record
                    for record in price_records
                    if _price_is_current(record, as_of=request.as_of.date())
                )
                if price_records and not current_prices:
                    stale_price_records = price_records
                records = current_prices
            elif request.kind is FactoryQueryKind.MACHINE:
                records = self.reference_data.machines(machine_code=key)
            elif request.kind is FactoryQueryKind.PROCESS_CAPABILITY:
                records = self.reference_data.process_capabilities(process=key)
            else:
                records = self.reference_data.quality_boundaries(characteristic=key)
        except Exception:
            return FactoryInquiryResult(
                inquiry_id=request.inquiry_id,
                inquiry_version=request.inquiry_version,
                query_kind=request.kind,
                status=FactoryDataStatus.FAILED,
                reason_codes=("factory_reference_lookup_failed",),
            )

        if stale_price_records:
            evidence_refs, truncated = _record_evidence(request.kind, stale_price_records)
            return FactoryInquiryResult(
                inquiry_id=request.inquiry_id,
                inquiry_version=request.inquiry_version,
                query_kind=request.kind,
                status=FactoryDataStatus.STALE,
                reason_codes=("material_price_stale",),
                evidence_refs=evidence_refs,
                record_count=len(stale_price_records),
                truncated=truncated,
            )

        evidence_refs, truncated = _record_evidence(request.kind, records)
        record_count = len(records)
        if record_count == 0:
            status = FactoryDataStatus.NOT_FOUND
        elif record_count == 1:
            status = FactoryDataStatus.AVAILABLE
        else:
            status = FactoryDataStatus.AMBIGUOUS
        return FactoryInquiryResult(
            inquiry_id=request.inquiry_id,
            inquiry_version=request.inquiry_version,
            query_kind=request.kind,
            status=status,
            reason_codes=(f"{request.kind.value}_{status.value}",),
            evidence_refs=evidence_refs,
            record_count=record_count,
            truncated=truncated,
        )

    def _knowledge_lookup(self, request: KnowledgeLookupRequest) -> FactoryInquiryResult:
        if self.knowledge_search is None:
            return self._unavailable(request, FactoryQueryKind.KNOWLEDGE)
        try:
            preview = self.knowledge_search.answer(request.question.strip())
        except Exception:
            return FactoryInquiryResult(
                inquiry_id=request.inquiry_id,
                inquiry_version=request.inquiry_version,
                query_kind=FactoryQueryKind.KNOWLEDGE,
                status=FactoryDataStatus.FAILED,
                reason_codes=("knowledge_search_failed",),
            )
        if preview.refused or not preview.citations:
            return FactoryInquiryResult(
                inquiry_id=request.inquiry_id,
                inquiry_version=request.inquiry_version,
                query_kind=FactoryQueryKind.KNOWLEDGE,
                status=FactoryDataStatus.REFUSED,
                reason_codes=("knowledge_answer_refused",),
                answer=(
                    preview.answer
                    if preview.refused
                    else "当前已发布知识库中没有足够证据回答这个问题。"
                ),
            )
        evidence_refs, truncated = _knowledge_evidence(preview.citations)
        return FactoryInquiryResult(
            inquiry_id=request.inquiry_id,
            inquiry_version=request.inquiry_version,
            query_kind=FactoryQueryKind.KNOWLEDGE,
            status=FactoryDataStatus.AVAILABLE,
            reason_codes=("knowledge_answer_available",),
            evidence_refs=evidence_refs,
            record_count=len(preview.citations),
            answer=preview.answer,
            truncated=truncated,
        )

    def _service_availability(
        self,
        request: ServiceAvailabilityRequest,
    ) -> FactoryInquiryResult:
        if request.kind is FactoryQueryKind.DELIVERY:
            return FactoryInquiryResult(
                inquiry_id=request.inquiry_id,
                inquiry_version=request.inquiry_version,
                query_kind=request.kind,
                status=FactoryDataStatus.UNAVAILABLE,
                reason_codes=("delivery_provider_unavailable",),
            )
        if self.catalog_provider is None:
            reason_code = (
                "cost_provider_unavailable"
                if request.kind is FactoryQueryKind.COST
                else "capacity_provider_unavailable"
            )
            return FactoryInquiryResult(
                inquiry_id=request.inquiry_id,
                inquiry_version=request.inquiry_version,
                query_kind=request.kind,
                status=FactoryDataStatus.UNAVAILABLE,
                reason_codes=(reason_code,),
            )
        try:
            catalog = self.catalog_provider.get(as_of=request.as_of)
        except Exception:
            return FactoryInquiryResult(
                inquiry_id=request.inquiry_id,
                inquiry_version=request.inquiry_version,
                query_kind=request.kind,
                status=FactoryDataStatus.FAILED,
                reason_codes=("factory_catalog_provider_failed",),
            )
        if catalog is None:
            return FactoryInquiryResult(
                inquiry_id=request.inquiry_id,
                inquiry_version=request.inquiry_version,
                query_kind=request.kind,
                status=FactoryDataStatus.NOT_FOUND,
                reason_codes=("approved_catalog_not_found",),
            )
        if request.kind is FactoryQueryKind.COST:
            return FactoryInquiryResult(
                inquiry_id=request.inquiry_id,
                inquiry_version=request.inquiry_version,
                query_kind=request.kind,
                status=FactoryDataStatus.AVAILABLE,
                reason_codes=("cost_rules_available",),
                evidence_refs=(catalog.cost_rules.evidence_ref,),
                record_count=1,
                versions=(
                    ("factory_catalog", catalog.version),
                    ("cost_rules", catalog.cost_rules.version),
                ),
            )
        capacity_status = (
            FactoryDataStatus.STALE
            if request.as_of > catalog.capacity.valid_until
            else FactoryDataStatus.AVAILABLE
        )
        return FactoryInquiryResult(
            inquiry_id=request.inquiry_id,
            inquiry_version=request.inquiry_version,
            query_kind=request.kind,
            status=capacity_status,
            reason_codes=(f"capacity_snapshot_{capacity_status.value}",),
            evidence_refs=(catalog.capacity.evidence_ref,),
            record_count=1,
            versions=(
                ("factory_catalog", catalog.version),
                ("capacity_snapshot", catalog.capacity.version),
            ),
        )

    def _auto_quote_readiness(
        self,
        request: AutoQuoteReadinessRequest,
    ) -> FactoryInquiryResult:
        if self.catalog_provider is None:
            return FactoryInquiryResult(
                inquiry_id=request.inquiry_id,
                inquiry_version=request.inquiry_version,
                query_kind=FactoryQueryKind.AUTO_QUOTE_READINESS,
                status=FactoryDataStatus.UNAVAILABLE,
                reason_codes=(
                    "factory_catalog_provider_unavailable",
                    "cost_provider_unavailable",
                    "capacity_provider_unavailable",
                ),
                auto_quote_allowed=False,
            )
        try:
            catalog = self.catalog_provider.get(as_of=request.as_of)
        except Exception:
            return FactoryInquiryResult(
                inquiry_id=request.inquiry_id,
                inquiry_version=request.inquiry_version,
                query_kind=FactoryQueryKind.AUTO_QUOTE_READINESS,
                status=FactoryDataStatus.FAILED,
                reason_codes=("factory_catalog_provider_failed",),
                auto_quote_allowed=False,
            )
        if catalog is None:
            return FactoryInquiryResult(
                inquiry_id=request.inquiry_id,
                inquiry_version=request.inquiry_version,
                query_kind=FactoryQueryKind.AUTO_QUOTE_READINESS,
                status=FactoryDataStatus.NOT_FOUND,
                reason_codes=("approved_catalog_not_found",),
                auto_quote_allowed=False,
            )
        try:
            decision = catalog.evaluate(
                AutoQuoteRequest(
                    material_code=request.material_code,
                    quantity=request.quantity,
                    process=request.process,
                    tolerance_mm=request.tolerance_mm,
                    estimated_machine_minutes=request.estimated_machine_minutes,
                    inspection_level=request.inspection_level,
                    feature_codes=request.feature_codes,
                    requires_certificate=request.requires_certificate,
                ),
                now=request.as_of,
            )
        except Exception:
            return FactoryInquiryResult(
                inquiry_id=request.inquiry_id,
                inquiry_version=request.inquiry_version,
                query_kind=FactoryQueryKind.AUTO_QUOTE_READINESS,
                status=FactoryDataStatus.FAILED,
                reason_codes=("factory_catalog_evaluation_failed",),
                auto_quote_allowed=False,
            )
        evidence_refs, truncated = _catalog_evidence(
            catalog,
            material_code=request.material_code,
            process=request.process,
        )
        return FactoryInquiryResult(
            inquiry_id=request.inquiry_id,
            inquiry_version=request.inquiry_version,
            query_kind=FactoryQueryKind.AUTO_QUOTE_READINESS,
            status=FactoryDataStatus.AVAILABLE,
            reason_codes=(
                "auto_quote_ready" if decision.auto_quote_allowed else "auto_quote_blocked",
            ),
            evidence_refs=evidence_refs,
            record_count=len(evidence_refs),
            auto_quote_allowed=decision.auto_quote_allowed,
            blocker_codes=decision.blocker_codes,
            versions=(
                ("factory_catalog", decision.factory_catalog_version),
                ("cost_rules", decision.cost_rule_version),
                ("capacity_snapshot", decision.capacity_snapshot_version),
                ("quality_rules", decision.quality_rule_version),
            ),
            truncated=truncated,
        )

    @staticmethod
    def _unavailable(
        request: KnowledgeLookupRequest | ServiceAvailabilityRequest | AutoQuoteReadinessRequest,
        kind: FactoryQueryKind,
    ) -> FactoryInquiryResult:
        return FactoryInquiryResult(
            inquiry_id=request.inquiry_id,
            inquiry_version=request.inquiry_version,
            query_kind=kind,
            status=FactoryDataStatus.UNAVAILABLE,
            reason_codes=(f"{kind.value}_unavailable",),
        )


def _record_evidence(
    kind: FactoryQueryKind,
    records: tuple[ReferenceRecord, ...],
) -> tuple[tuple[str, ...], bool]:
    refs = tuple(
        sorted({f"factory-record:{kind.value}:{record.id}@{record.version}" for record in records})
    )
    return refs[:20], len(refs) > 20


def _price_is_current(record: MaterialPriceView, *, as_of: date) -> bool:
    effective_from = (
        None if record.effective_from is None else date.fromisoformat(record.effective_from)
    )
    effective_to = None if record.effective_to is None else date.fromisoformat(record.effective_to)
    return (effective_from is None or effective_from <= as_of) and (
        effective_to is None or as_of <= effective_to
    )


def _knowledge_evidence(
    citations: tuple[KnowledgeCitation, ...],
) -> tuple[tuple[str, ...], bool]:
    refs: set[str] = set()
    for citation in citations:
        refs.add(f"knowledge-chunk:{citation.chunk_id}")
        refs.add(f"knowledge-document:{citation.document_id}@{citation.document_version}")
    ordered = tuple(sorted(refs))
    return ordered[:20], len(ordered) > 20


def _catalog_evidence(
    catalog: FactoryCatalog,
    *,
    material_code: str,
    process: str,
) -> tuple[tuple[str, ...], bool]:
    refs = {
        catalog.cost_rules.evidence_ref,
        catalog.capacity.evidence_ref,
        catalog.quality_rules.evidence_ref,
        *(
            material.evidence_ref
            for material in catalog.materials
            if material.code == material_code
        ),
        *(machine.evidence_ref for machine in catalog.machines if machine.process == process),
    }
    ordered = tuple(sorted(refs))
    return ordered[:20], len(ordered) > 20
