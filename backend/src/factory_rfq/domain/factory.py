from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class MaterialCapability:
    code: str
    stocked: bool
    max_auto_quantity: int
    evidence_ref: str


@dataclass(frozen=True, slots=True)
class MachineCapability:
    id: str
    process: str
    minimum_tolerance_mm: Decimal
    available_for_auto_quote: bool
    evidence_ref: str


@dataclass(frozen=True, slots=True)
class CostRuleSet:
    version: str
    currency: str
    machine_rate_minor_per_hour: Mapping[str, int]
    setup_fee_minor: int
    minimum_quote_minor: int
    margin_basis_points: int
    evidence_ref: str


@dataclass(frozen=True, slots=True)
class CapacitySnapshot:
    version: str
    available_minutes_by_process: Mapping[str, int]
    captured_at: datetime
    valid_until: datetime
    evidence_ref: str


@dataclass(frozen=True, slots=True)
class QualityRuleSet:
    version: str
    auto_inspection_levels: frozenset[str]
    blocked_feature_codes: frozenset[str]
    evidence_ref: str


@dataclass(frozen=True, slots=True)
class AutoQuoteRequest:
    material_code: str
    quantity: int
    process: str
    tolerance_mm: Decimal
    estimated_machine_minutes: int
    inspection_level: str
    feature_codes: frozenset[str]
    requires_certificate: bool

    def __post_init__(self) -> None:
        if self.quantity <= 0:
            raise ValueError("Auto quote quantity must be positive.")
        if self.tolerance_mm <= 0:
            raise ValueError("Auto quote tolerance must be positive.")
        if self.estimated_machine_minutes < 0:
            raise ValueError("Estimated machine minutes cannot be negative.")


@dataclass(frozen=True, slots=True)
class FactoryCatalogDecision:
    auto_quote_allowed: bool
    blocker_codes: tuple[str, ...]
    factory_catalog_version: str
    cost_rule_version: str
    capacity_snapshot_version: str
    quality_rule_version: str


@dataclass(frozen=True, slots=True)
class FactoryCatalog:
    version: str
    materials: tuple[MaterialCapability, ...]
    machines: tuple[MachineCapability, ...]
    cost_rules: CostRuleSet
    capacity: CapacitySnapshot
    quality_rules: QualityRuleSet
    published_at: datetime

    def evaluate(self, request: AutoQuoteRequest, *, now: datetime) -> FactoryCatalogDecision:
        blockers: list[str] = []
        material = next(
            (item for item in self.materials if item.code == request.material_code),
            None,
        )
        if material is None or not material.stocked:
            blockers.append("material_not_auto_quotable")

        maximum_verified_quantity = max(
            (item.max_auto_quantity for item in self.materials),
            default=0,
        )
        quantity_limit = (
            maximum_verified_quantity if material is None else material.max_auto_quantity
        )
        if request.quantity > quantity_limit:
            blockers.append("quantity_outside_verified_range")

        eligible_machines = tuple(
            machine
            for machine in self.machines
            if machine.process == request.process and machine.available_for_auto_quote
        )
        if not eligible_machines:
            blockers.append("process_not_auto_quotable")
        elif not any(
            request.tolerance_mm >= machine.minimum_tolerance_mm for machine in eligible_machines
        ):
            blockers.append("tolerance_outside_machine_capability")

        if request.process not in self.cost_rules.machine_rate_minor_per_hour:
            blockers.append("cost_rule_missing")

        if now > self.capacity.valid_until:
            blockers.append("capacity_snapshot_stale")
        elif (
            self.capacity.available_minutes_by_process.get(request.process, 0)
            < request.estimated_machine_minutes
        ):
            blockers.append("insufficient_verified_capacity")

        if request.inspection_level not in self.quality_rules.auto_inspection_levels:
            blockers.append("inspection_requires_manual_review")
        if request.feature_codes & self.quality_rules.blocked_feature_codes:
            blockers.append("quality_feature_requires_manual_review")
        if request.requires_certificate:
            blockers.append("certificate_requires_manual_review")

        unique_blockers = tuple(dict.fromkeys(blockers))
        return FactoryCatalogDecision(
            auto_quote_allowed=not unique_blockers,
            blocker_codes=unique_blockers,
            factory_catalog_version=self.version,
            cost_rule_version=self.cost_rules.version,
            capacity_snapshot_version=self.capacity.version,
            quality_rule_version=self.quality_rules.version,
        )
