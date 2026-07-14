from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Protocol

from factory_rfq.domain.model import RequirementSet, RiskLevel


@dataclass(frozen=True, slots=True)
class RiskPolicyResult:
    level: RiskLevel
    reasons: tuple[str, ...]
    ruleset_version: str


class RiskPolicy(Protocol):
    def evaluate(self, requirements: RequirementSet, now: datetime) -> RiskPolicyResult: ...


@dataclass(frozen=True, slots=True)
class ManualOnlyRiskPolicy:
    """Fail closed until a verified FactoryCatalog is configured."""

    ruleset_version: str = "manual-only-v1"

    def evaluate(self, requirements: RequirementSet, now: datetime) -> RiskPolicyResult:
        return RiskPolicyResult(
            RiskLevel.UNKNOWN,
            ("factory_catalog_not_configured",),
            self.ruleset_version,
        )


@dataclass(frozen=True, slots=True)
class ConservativeRiskPolicy:
    """Versioned starter rules; unknown inputs always fall back to manual handling."""

    ruleset_version: str = "risk-v1"
    tight_tolerance_mm: Decimal = Decimal("0.01")
    urgent_delivery_days: int = 14
    auto_processes: frozenset[str] = frozenset({"3-axis-milling", "turning"})

    def evaluate(self, requirements: RequirementSet, now: datetime) -> RiskPolicyResult:
        reasons: list[str] = []
        tolerance = self._parse_tolerance_mm(requirements.tolerance)
        delivery_date = self._parse_delivery_date(requirements.requested_delivery_date)

        if not requirements.material or not requirements.material.strip():
            reasons.append("missing_material")
        if requirements.quantity is None or requirements.quantity <= 0:
            reasons.append("invalid_quantity")

        if tolerance is None:
            reasons.append("unparseable_tolerance")
        elif tolerance <= self.tight_tolerance_mm:
            reasons.append("tight_tolerance")

        if delivery_date is None:
            reasons.append("unparseable_delivery_date")
        elif delivery_date <= now.date() + timedelta(days=self.urgent_delivery_days):
            reasons.append("urgent_delivery")

        if requirements.process not in self.auto_processes:
            reasons.append("non_standard_process")

        if "tight_tolerance" in reasons or "urgent_delivery" in reasons:
            level = RiskLevel.HIGH
        elif reasons:
            level = RiskLevel.UNKNOWN
        else:
            level = RiskLevel.LOW
            reasons.append("standard_requirements")

        return RiskPolicyResult(level, tuple(reasons), self.ruleset_version)

    @staticmethod
    def _parse_tolerance_mm(value: str | None) -> Decimal | None:
        if value is None:
            return None
        match = re.search(r"\d+(?:\.\d+)?", value)
        if match is None:
            return None
        try:
            return Decimal(match.group(0))
        except InvalidOperation:
            return None

    @staticmethod
    def _parse_delivery_date(value: str | None) -> date | None:
        if value is None:
            return None
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
