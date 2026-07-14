from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import cast

from factory_rfq.agent.contracts import (
    AutoQuoteReadinessRequest,
    FactoryDataStatus,
    FactoryQueryKind,
    KnowledgeLookupRequest,
    ReferenceLookupRequest,
    ServiceAvailabilityRequest,
)
from factory_rfq.agent.tools.factory_inquiry import (
    FactoryCatalogProvider,
    LiveFactoryInquiryTool,
)
from factory_rfq.domain.factory import (
    CapacitySnapshot,
    CostRuleSet,
    FactoryCatalog,
    MachineCapability,
    MaterialCapability,
    QualityRuleSet,
)
from factory_rfq.knowledge import KnowledgeSearchModule, ReferenceDataModule, SourceLocator
from factory_rfq.knowledge.model import (
    KnowledgeAnswerPreview,
    KnowledgeCitation,
    MachineView,
    MaterialPriceView,
    MaterialView,
    ProcessCapabilityView,
    QualityBoundaryView,
)

NOW = datetime(2026, 7, 14, 12, 0, tzinfo=UTC)


class FakeReferenceData:
    def __init__(
        self,
        *,
        materials: tuple[MaterialView, ...] = (),
        material_prices: tuple[MaterialPriceView, ...] = (),
        machines: tuple[MachineView, ...] = (),
        process_capabilities: tuple[ProcessCapabilityView, ...] = (),
        quality_boundaries: tuple[QualityBoundaryView, ...] = (),
    ) -> None:
        self._materials = materials
        self._material_prices = material_prices
        self._machines = machines
        self._process_capabilities = process_capabilities
        self._quality_boundaries = quality_boundaries

    def materials(self, *, material_grade: str) -> tuple[MaterialView, ...]:
        return self._materials if material_grade == "6061-T6" else ()

    def material_prices(self, *, material_grade: str) -> tuple[MaterialPriceView, ...]:
        return self._material_prices if material_grade == "6061-T6" else ()

    def machines(self, *, machine_code: str) -> tuple[MachineView, ...]:
        return self._machines if machine_code == "VMC850-01" else ()

    def process_capabilities(self, *, process: str) -> tuple[ProcessCapabilityView, ...]:
        return self._process_capabilities if process == "3-axis-milling" else ()

    def quality_boundaries(self, *, characteristic: str) -> tuple[QualityBoundaryView, ...]:
        return self._quality_boundaries if characteristic == "flatness" else ()


class FakeKnowledgeSearch:
    def __init__(self, preview: KnowledgeAnswerPreview) -> None:
        self._preview = preview

    def answer(self, question: str) -> KnowledgeAnswerPreview:
        return self._preview


class StaticCatalogProvider:
    def __init__(self, catalog: FactoryCatalog) -> None:
        self._catalog = catalog

    def get(self, *, as_of: datetime) -> FactoryCatalog:
        return self._catalog


class FailingCatalogProvider:
    def get(self, *, as_of: datetime) -> FactoryCatalog:
        raise RuntimeError("secret database location must not escape")


class EmptyCatalogProvider:
    def get(self, *, as_of: datetime) -> None:
        return None


def _material(*, record_id: str, version: int = 1) -> MaterialView:
    return MaterialView(
        id=record_id,
        record_key="6061-T6|plate",
        material_grade="6061-T6",
        standard="GB/T 3190",
        temper="T6",
        form="plate",
        specification="20 mm",
        source_document_id="document-materials",
        source=SourceLocator(sheet="materials", cell_range="A2:F2"),
        version=version,
    )


def _material_price(
    *,
    record_id: str,
    effective_from: str | None,
    effective_to: str | None,
    version: int = 1,
) -> MaterialPriceView:
    return MaterialPriceView(
        id=record_id,
        record_key="6061-T6|plate|20 mm",
        material_grade="6061-T6",
        form="plate",
        specification="20 mm",
        supplier="supplier-a",
        price_minor=2_850,
        currency="CNY",
        price_unit="kg",
        effective_from=effective_from,
        effective_to=effective_to,
        source_document_id="document-prices",
        source=SourceLocator(sheet="prices", cell_range="A2:J2"),
        version=version,
    )


def _catalog(*, capacity_valid_until: datetime) -> FactoryCatalog:
    return FactoryCatalog(
        version="factory-v3",
        materials=(
            MaterialCapability(
                code="6061-T6",
                stocked=True,
                max_auto_quantity=1_000,
                evidence_ref="material-sheet:v3",
            ),
        ),
        machines=(
            MachineCapability(
                id="vmc-001",
                process="3-axis-milling",
                minimum_tolerance_mm=Decimal("0.02"),
                available_for_auto_quote=True,
                evidence_ref="capability-study:vmc-001",
            ),
        ),
        cost_rules=CostRuleSet(
            version="cost-v2",
            currency="CNY",
            machine_rate_minor_per_hour={"3-axis-milling": 12_000},
            setup_fee_minor=20_000,
            minimum_quote_minor=50_000,
            margin_basis_points=2_000,
            evidence_ref="approved-cost-sheet:v2",
        ),
        capacity=CapacitySnapshot(
            version="capacity-v5",
            available_minutes_by_process={"3-axis-milling": 10_000},
            captured_at=NOW - timedelta(hours=1),
            valid_until=capacity_valid_until,
            evidence_ref="capacity-snapshot:v5",
        ),
        quality_rules=QualityRuleSet(
            version="quality-v4",
            auto_inspection_levels=frozenset({"standard"}),
            blocked_feature_codes=frozenset({"thin-wall"}),
            evidence_ref="quality-manual:v4",
        ),
        published_at=NOW - timedelta(days=1),
    )


def _machine(*, record_id: str, version: int = 1) -> MachineView:
    return MachineView(
        id=record_id,
        record_key="VMC850-01",
        machine_code="VMC850-01",
        model="VMC850",
        process="3-axis-milling",
        axis_count=3,
        x_travel_mm=800,
        y_travel_mm=500,
        z_travel_mm=500,
        accuracy_mm=0.008,
        source_document_id="document-machines",
        source=SourceLocator(sheet="machines", cell_range="A2:I2"),
        version=version,
    )


def _process_capability() -> ProcessCapabilityView:
    return ProcessCapabilityView(
        id="process-1",
        record_key="3-axis-milling-aluminum",
        capability_code="3-axis-milling-aluminum",
        process="3-axis-milling",
        material_grade="6061-T6",
        min_dimension_mm=1,
        max_dimension_mm=750,
        tolerance_mm=0.05,
        roughness_ra_um=1.6,
        source_document_id="document-processes",
        source=SourceLocator(sheet="processes", cell_range="A2:H2"),
        version=1,
    )


def _quality_boundary() -> QualityBoundaryView:
    return QualityBoundaryView(
        id="quality-1",
        record_key="flatness-manual-review",
        boundary_code="flatness-manual-review",
        characteristic="flatness",
        operator="less_than",
        limit_value=0.02,
        upper_value=None,
        unit="mm",
        process="3-axis-milling",
        material_grade="6061-T6",
        decision="manual_review",
        source_document_id="document-quality",
        source=SourceLocator(sheet="quality", cell_range="A2:J2"),
        version=1,
    )


class LiveFactoryInquiryToolTests(unittest.TestCase):
    def test_exact_structured_lookup_distinguishes_available_not_found_and_ambiguous(self) -> None:
        request = ReferenceLookupRequest(
            inquiry_id="inquiry-001",
            inquiry_version=3,
            kind=FactoryQueryKind.MATERIAL,
            lookup_key="6061-T6",
            as_of=NOW,
        )

        available = LiveFactoryInquiryTool(
            reference_data=cast(
                ReferenceDataModule,
                FakeReferenceData(materials=(_material(record_id="material-1"),)),
            ),
        ).execute(request)
        missing = LiveFactoryInquiryTool(
            reference_data=cast(ReferenceDataModule, FakeReferenceData()),
        ).execute(request)
        ambiguous = LiveFactoryInquiryTool(
            reference_data=cast(
                ReferenceDataModule,
                FakeReferenceData(
                    materials=(
                        _material(record_id="material-2", version=2),
                        _material(record_id="material-1"),
                    )
                ),
            ),
        ).execute(request)

        self.assertEqual(available.status, FactoryDataStatus.AVAILABLE)
        self.assertEqual(available.record_count, 1)
        self.assertEqual(
            available.evidence_refs,
            ("factory-record:material:material-1@1",),
        )
        self.assertEqual(missing.status, FactoryDataStatus.NOT_FOUND)
        self.assertEqual(missing.record_count, 0)
        self.assertEqual(ambiguous.status, FactoryDataStatus.AMBIGUOUS)
        self.assertEqual(ambiguous.record_count, 2)
        self.assertEqual(
            ambiguous.evidence_refs,
            (
                "factory-record:material:material-1@1",
                "factory-record:material:material-2@2",
            ),
        )

    def test_machine_process_and_quality_use_their_exact_lookup_keys(self) -> None:
        tool = LiveFactoryInquiryTool(
            reference_data=cast(
                ReferenceDataModule,
                FakeReferenceData(
                    machines=(_machine(record_id="machine-1"),),
                    process_capabilities=(_process_capability(),),
                    quality_boundaries=(_quality_boundary(),),
                ),
            )
        )
        cases = (
            (FactoryQueryKind.MACHINE, "VMC850-01"),
            (FactoryQueryKind.PROCESS_CAPABILITY, "3-axis-milling"),
            (FactoryQueryKind.QUALITY_BOUNDARY, "flatness"),
        )

        for kind, key in cases:
            with self.subTest(kind=kind):
                result = tool.execute(
                    ReferenceLookupRequest(
                        inquiry_id="inquiry-001",
                        inquiry_version=3,
                        kind=kind,
                        lookup_key=key,
                        as_of=NOW,
                    )
                )
                self.assertEqual(result.status, FactoryDataStatus.AVAILABLE)
                self.assertEqual(result.record_count, 1)

    def test_structured_evidence_is_stable_and_capped_at_twenty_refs(self) -> None:
        records = tuple(
            _machine(record_id=f"machine-{index:02d}", version=index) for index in range(1, 26)
        )
        result = LiveFactoryInquiryTool(
            reference_data=cast(
                ReferenceDataModule,
                FakeReferenceData(machines=records),
            )
        ).execute(
            ReferenceLookupRequest(
                inquiry_id="inquiry-001",
                inquiry_version=3,
                kind=FactoryQueryKind.MACHINE,
                lookup_key="VMC850-01",
                as_of=NOW,
            )
        )

        self.assertEqual(result.status, FactoryDataStatus.AMBIGUOUS)
        self.assertEqual(result.record_count, 25)
        self.assertEqual(len(result.evidence_refs), 20)
        self.assertEqual(result.evidence_refs, tuple(sorted(result.evidence_refs)))
        self.assertTrue(result.truncated)

    def test_material_price_uses_as_of_and_reports_stale_when_only_inactive_dates_exist(
        self,
    ) -> None:
        request = ReferenceLookupRequest(
            inquiry_id="inquiry-001",
            inquiry_version=3,
            kind=FactoryQueryKind.MATERIAL_PRICE,
            lookup_key="6061-T6",
            as_of=NOW,
        )
        current = _material_price(
            record_id="price-current",
            effective_from="2026-07-01",
            effective_to="2026-07-31",
        )
        expired = _material_price(
            record_id="price-expired",
            effective_from="2026-06-01",
            effective_to="2026-06-30",
        )

        available = LiveFactoryInquiryTool(
            reference_data=cast(
                ReferenceDataModule,
                FakeReferenceData(material_prices=(expired, current)),
            ),
        ).execute(request)
        stale = LiveFactoryInquiryTool(
            reference_data=cast(
                ReferenceDataModule,
                FakeReferenceData(material_prices=(expired,)),
            ),
        ).execute(request)

        self.assertEqual(available.status, FactoryDataStatus.AVAILABLE)
        self.assertEqual(available.record_count, 1)
        self.assertEqual(
            available.evidence_refs,
            ("factory-record:material_price:price-current@1",),
        )
        self.assertEqual(stale.status, FactoryDataStatus.STALE)
        self.assertEqual(stale.record_count, 1)
        self.assertEqual(
            stale.evidence_refs,
            ("factory-record:material_price:price-expired@1",),
        )

    def test_knowledge_lookup_distinguishes_unavailable_refused_and_cited_answer(self) -> None:
        request = KnowledgeLookupRequest(
            inquiry_id="inquiry-001",
            inquiry_version=3,
            question="VMC850 的 X 轴行程是多少？",
        )
        refused_preview = KnowledgeAnswerPreview(
            answer="当前已发布知识库中没有足够证据回答这个问题。",
            refused=True,
            citations=(),
        )
        cited_preview = KnowledgeAnswerPreview(
            answer="经审核资料显示，X 轴行程为 800 mm。",
            refused=False,
            citations=(
                KnowledgeCitation(
                    chunk_id="chunk-2",
                    document_id="document-1",
                    document_title="设备能力",
                    document_version=2,
                    source=SourceLocator(sheet="machines", cell_range="A2:H2"),
                    similarity=0.91,
                ),
            ),
        )
        references = cast(ReferenceDataModule, FakeReferenceData())

        unavailable = LiveFactoryInquiryTool(reference_data=references).execute(request)
        refused = LiveFactoryInquiryTool(
            reference_data=references,
            knowledge_search=cast(KnowledgeSearchModule, FakeKnowledgeSearch(refused_preview)),
        ).execute(request)
        available = LiveFactoryInquiryTool(
            reference_data=references,
            knowledge_search=cast(KnowledgeSearchModule, FakeKnowledgeSearch(cited_preview)),
        ).execute(request)

        self.assertEqual(unavailable.status, FactoryDataStatus.UNAVAILABLE)
        self.assertEqual(refused.status, FactoryDataStatus.REFUSED)
        self.assertEqual(refused.answer, refused_preview.answer)
        self.assertEqual(available.status, FactoryDataStatus.AVAILABLE)
        self.assertEqual(available.answer, cited_preview.answer)
        self.assertEqual(available.record_count, 1)
        self.assertEqual(
            available.evidence_refs,
            (
                "knowledge-chunk:chunk-2",
                "knowledge-document:document-1@2",
            ),
        )

    def test_cost_capacity_and_delivery_report_explicit_provider_availability(self) -> None:
        references = cast(ReferenceDataModule, FakeReferenceData())
        cost_request = ServiceAvailabilityRequest(
            inquiry_id="inquiry-001",
            inquiry_version=3,
            kind=FactoryQueryKind.COST,
            as_of=NOW,
        )
        capacity_request = ServiceAvailabilityRequest(
            inquiry_id="inquiry-001",
            inquiry_version=3,
            kind=FactoryQueryKind.CAPACITY,
            as_of=NOW,
        )
        delivery_request = ServiceAvailabilityRequest(
            inquiry_id="inquiry-001",
            inquiry_version=3,
            kind=FactoryQueryKind.DELIVERY,
            as_of=NOW,
        )
        unavailable_tool = LiveFactoryInquiryTool(reference_data=references)
        live_tool = LiveFactoryInquiryTool(
            reference_data=references,
            catalog_provider=cast(
                FactoryCatalogProvider,
                StaticCatalogProvider(_catalog(capacity_valid_until=NOW - timedelta(seconds=1))),
            ),
        )

        missing_cost = unavailable_tool.execute(cost_request)
        missing_capacity = unavailable_tool.execute(capacity_request)
        cost = live_tool.execute(cost_request)
        capacity = live_tool.execute(capacity_request)
        delivery = live_tool.execute(delivery_request)

        self.assertEqual(missing_cost.status, FactoryDataStatus.UNAVAILABLE)
        self.assertEqual(
            missing_cost.reason_codes,
            ("cost_provider_unavailable",),
        )
        self.assertEqual(missing_capacity.status, FactoryDataStatus.UNAVAILABLE)
        self.assertEqual(
            missing_capacity.reason_codes,
            ("capacity_provider_unavailable",),
        )
        self.assertEqual(cost.status, FactoryDataStatus.AVAILABLE)
        self.assertEqual(cost.evidence_refs, ("approved-cost-sheet:v2",))
        self.assertIn(("cost_rules", "cost-v2"), cost.versions)
        self.assertEqual(capacity.status, FactoryDataStatus.STALE)
        self.assertEqual(capacity.evidence_refs, ("capacity-snapshot:v5",))
        self.assertIn(("capacity_snapshot", "capacity-v5"), capacity.versions)
        self.assertEqual(delivery.status, FactoryDataStatus.UNAVAILABLE)
        self.assertEqual(delivery.reason_codes, ("delivery_provider_unavailable",))

        failed = LiveFactoryInquiryTool(
            reference_data=references,
            catalog_provider=cast(FactoryCatalogProvider, FailingCatalogProvider()),
        ).execute(cost_request)
        self.assertEqual(failed.status, FactoryDataStatus.FAILED)
        self.assertEqual(failed.reason_codes, ("factory_catalog_provider_failed",))
        self.assertNotIn("secret", repr(failed))

    def test_auto_quote_readiness_requires_catalog_and_returns_evidenced_decision(self) -> None:
        request = AutoQuoteReadinessRequest(
            inquiry_id="inquiry-001",
            inquiry_version=3,
            material_code="6061-T6",
            quantity=100,
            process="3-axis-milling",
            tolerance_mm=Decimal("0.05"),
            estimated_machine_minutes=500,
            inspection_level="standard",
            feature_codes=frozenset(),
            requires_certificate=False,
            as_of=NOW,
        )
        references = cast(ReferenceDataModule, FakeReferenceData())

        unavailable = LiveFactoryInquiryTool(reference_data=references).execute(request)
        available = LiveFactoryInquiryTool(
            reference_data=references,
            catalog_provider=cast(
                FactoryCatalogProvider,
                StaticCatalogProvider(_catalog(capacity_valid_until=NOW + timedelta(hours=1))),
            ),
        ).execute(request)
        blocked = LiveFactoryInquiryTool(
            reference_data=references,
            catalog_provider=cast(
                FactoryCatalogProvider,
                StaticCatalogProvider(_catalog(capacity_valid_until=NOW + timedelta(hours=1))),
            ),
        ).execute(
            AutoQuoteReadinessRequest(
                inquiry_id=request.inquiry_id,
                inquiry_version=request.inquiry_version,
                material_code=request.material_code,
                quantity=request.quantity,
                process=request.process,
                tolerance_mm=request.tolerance_mm,
                estimated_machine_minutes=request.estimated_machine_minutes,
                inspection_level=request.inspection_level,
                feature_codes=frozenset({"thin-wall"}),
                requires_certificate=True,
                as_of=request.as_of,
            )
        )
        failed = LiveFactoryInquiryTool(
            reference_data=references,
            catalog_provider=cast(FactoryCatalogProvider, FailingCatalogProvider()),
        ).execute(request)

        self.assertEqual(unavailable.status, FactoryDataStatus.UNAVAILABLE)
        self.assertEqual(
            unavailable.reason_codes,
            (
                "factory_catalog_provider_unavailable",
                "cost_provider_unavailable",
                "capacity_provider_unavailable",
            ),
        )
        self.assertFalse(unavailable.auto_quote_allowed)
        self.assertEqual(available.status, FactoryDataStatus.AVAILABLE)
        self.assertTrue(available.auto_quote_allowed)
        self.assertEqual(available.blocker_codes, ())
        self.assertEqual(
            available.versions,
            (
                ("factory_catalog", "factory-v3"),
                ("cost_rules", "cost-v2"),
                ("capacity_snapshot", "capacity-v5"),
                ("quality_rules", "quality-v4"),
            ),
        )
        self.assertEqual(
            available.evidence_refs,
            (
                "approved-cost-sheet:v2",
                "capability-study:vmc-001",
                "capacity-snapshot:v5",
                "material-sheet:v3",
                "quality-manual:v4",
            ),
        )
        self.assertEqual(blocked.status, FactoryDataStatus.AVAILABLE)
        self.assertFalse(blocked.auto_quote_allowed)
        self.assertEqual(
            set(blocked.blocker_codes),
            {"quality_feature_requires_manual_review", "certificate_requires_manual_review"},
        )
        self.assertEqual(failed.status, FactoryDataStatus.FAILED)
        self.assertFalse(failed.auto_quote_allowed)
        self.assertEqual(failed.reason_codes, ("factory_catalog_provider_failed",))
        self.assertNotIn("secret", repr(failed))

    def test_present_provider_without_an_approved_catalog_is_not_treated_as_unconfigured(
        self,
    ) -> None:
        references = cast(ReferenceDataModule, FakeReferenceData())
        provider = cast(FactoryCatalogProvider, EmptyCatalogProvider())
        service = LiveFactoryInquiryTool(
            reference_data=references,
            catalog_provider=provider,
        ).execute(
            ServiceAvailabilityRequest(
                inquiry_id="inquiry-001",
                inquiry_version=3,
                kind=FactoryQueryKind.COST,
                as_of=NOW,
            )
        )
        readiness = LiveFactoryInquiryTool(
            reference_data=references,
            catalog_provider=provider,
        ).execute(
            AutoQuoteReadinessRequest(
                inquiry_id="inquiry-001",
                inquiry_version=3,
                material_code="6061-T6",
                quantity=100,
                process="3-axis-milling",
                tolerance_mm=Decimal("0.05"),
                estimated_machine_minutes=500,
                inspection_level="standard",
                feature_codes=frozenset(),
                requires_certificate=False,
                as_of=NOW,
            )
        )

        self.assertEqual(service.status, FactoryDataStatus.NOT_FOUND)
        self.assertEqual(service.reason_codes, ("approved_catalog_not_found",))
        self.assertEqual(readiness.status, FactoryDataStatus.NOT_FOUND)
        self.assertEqual(readiness.reason_codes, ("approved_catalog_not_found",))
        self.assertFalse(readiness.auto_quote_allowed)


if __name__ == "__main__":
    unittest.main()
