from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from factory_rfq.domain.factory import (
    AutoQuoteRequest,
    CapacitySnapshot,
    CostRuleSet,
    FactoryCatalog,
    MachineCapability,
    MaterialCapability,
    QualityRuleSet,
)

NOW = datetime(2026, 7, 13, 10, 0, tzinfo=UTC)


class FactoryCatalogTests(unittest.TestCase):
    @staticmethod
    def _catalog(*, capacity_valid_until: datetime | None = None) -> FactoryCatalog:
        return FactoryCatalog(
            version="factory-2026-07",
            materials=(
                MaterialCapability(
                    code="6061-T6",
                    stocked=True,
                    max_auto_quantity=1_000,
                    evidence_ref="material-sheet:2026-07",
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
                version="cost-v1",
                currency="CNY",
                machine_rate_minor_per_hour={"3-axis-milling": 12_000},
                setup_fee_minor=20_000,
                minimum_quote_minor=50_000,
                margin_basis_points=2_000,
                evidence_ref="owner-approved-cost-sheet:v1",
            ),
            capacity=CapacitySnapshot(
                version="capacity-2026-07-13T10",
                available_minutes_by_process={"3-axis-milling": 10_000},
                captured_at=NOW,
                valid_until=capacity_valid_until or NOW + timedelta(hours=4),
                evidence_ref="mes:snapshot-001",
            ),
            quality_rules=QualityRuleSet(
                version="quality-v1",
                auto_inspection_levels=frozenset({"standard"}),
                blocked_feature_codes=frozenset({"gdt", "deep-hole", "thin-wall"}),
                evidence_ref="quality-manual:v1",
            ),
            published_at=NOW,
        )

    @staticmethod
    def _request(**overrides):
        values = {
            "material_code": "6061-T6",
            "quantity": 100,
            "process": "3-axis-milling",
            "tolerance_mm": Decimal("0.05"),
            "estimated_machine_minutes": 500,
            "inspection_level": "standard",
            "feature_codes": frozenset(),
            "requires_certificate": False,
        }
        values.update(overrides)
        return AutoQuoteRequest(**values)

    def test_verified_catalog_allows_a_normal_auto_quote_candidate(self) -> None:
        decision = self._catalog().evaluate(self._request(), now=NOW)

        self.assertTrue(decision.auto_quote_allowed)
        self.assertEqual(decision.blocker_codes, ())
        self.assertEqual(decision.factory_catalog_version, "factory-2026-07")
        self.assertEqual(decision.cost_rule_version, "cost-v1")

    def test_unknown_or_out_of_range_inputs_fail_closed_to_manual_handling(self) -> None:
        decision = self._catalog().evaluate(
            self._request(
                material_code="unknown-alloy",
                quantity=10_000_000,
                tolerance_mm=Decimal("0.005"),
                feature_codes=frozenset({"gdt"}),
            ),
            now=NOW,
        )

        self.assertFalse(decision.auto_quote_allowed)
        self.assertEqual(
            set(decision.blocker_codes),
            {
                "material_not_auto_quotable",
                "quantity_outside_verified_range",
                "tolerance_outside_machine_capability",
                "quality_feature_requires_manual_review",
            },
        )

    def test_stale_capacity_snapshot_blocks_automatic_commitment(self) -> None:
        decision = self._catalog(capacity_valid_until=NOW - timedelta(seconds=1)).evaluate(
            self._request(), now=NOW
        )

        self.assertFalse(decision.auto_quote_allowed)
        self.assertIn("capacity_snapshot_stale", decision.blocker_codes)


if __name__ == "__main__":
    unittest.main()
