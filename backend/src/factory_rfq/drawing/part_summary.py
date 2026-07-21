"""Deterministic per-part quoting summary assembled from drawing facts.

The card is a read-only presentation artifact: verified facts carry their
evidence, uncertain values stay marked, and inference fields (blank, process
route, complex features) remain empty here so an optional AI composer can fill
them as clearly-labeled suggestions.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from .fact_coordination import canonical_fact_value
from .model import DrawingFactKind

_KEY_TOLERANCE_LIMIT_MM = 0.1


class SummaryFact(Protocol):
    """Structural input accepted from any drawing-fact snapshot."""

    @property
    def kind(self) -> str: ...

    @property
    def value(self) -> str: ...

    @property
    def confidence(self) -> float: ...

    @property
    def evidence_ref(self) -> str: ...

    @property
    def requires_owner_confirmation(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class PartSummarySection:
    key: str
    title: str
    lines: tuple[str, ...]
    suggested: bool = False
    evidence_refs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PartSummaryCard:
    part_name: str | None
    drawing_number: str | None
    revision: str | None
    sections: tuple[PartSummarySection, ...]

    def section(self, key: str) -> PartSummarySection | None:
        return next((item for item in self.sections if item.key == key), None)


def build_part_summary(facts: Sequence[SummaryFact]) -> PartSummaryCard:
    """Aggregate flat drawing facts into one owner-facing part card."""

    return PartSummaryCard(
        part_name=_best_value(facts, DrawingFactKind.PART_NAME),
        drawing_number=_best_value(facts, DrawingFactKind.DRAWING_NUMBER),
        revision=_best_value(facts, DrawingFactKind.REVISION),
        sections=(
            _material_section(facts),
            _overall_size_section(facts),
            _weight_section(facts),
            PartSummarySection(
                key="blank",
                title="预计毛坯",
                lines=(),
                suggested=True,
            ),
            PartSummarySection(
                key="process_route",
                title="工艺路线",
                lines=(),
                suggested=True,
            ),
            _thread_section(facts),
            _key_tolerance_section(facts),
            PartSummarySection(
                key="features",
                title="复杂特征",
                lines=(),
                suggested=True,
            ),
            _special_requirements_section(facts),
        ),
    )


def _facts_of(
    facts: Sequence[SummaryFact],
    kind: DrawingFactKind,
) -> tuple[SummaryFact, ...]:
    return tuple(fact for fact in facts if _kind_of(fact) is kind)


def _kind_of(fact: SummaryFact) -> DrawingFactKind | None:
    try:
        return DrawingFactKind(fact.kind)
    except ValueError:
        return None


def _best_value(facts: Sequence[SummaryFact], kind: DrawingFactKind) -> str | None:
    candidates = _facts_of(facts, kind)
    if not candidates:
        return None
    return max(candidates, key=lambda fact: fact.confidence).value


def _dedupe_lines(
    facts: Sequence[SummaryFact],
    kind: DrawingFactKind,
    *,
    mark_unconfirmed: bool = True,
) -> tuple[tuple[str, str], ...]:
    """Return (canonical, display line) pairs sorted by canonical value."""

    seen: dict[str, str] = {}
    for fact in facts:
        canonical = canonical_fact_value(kind, fact.value)
        line = fact.value.strip()
        if mark_unconfirmed and fact.requires_owner_confirmation:
            line = f"{line}（待确认）"
        seen.setdefault(canonical, line)
    return tuple(sorted(seen.items()))


def _evidence_refs(facts: Sequence[SummaryFact]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(fact.evidence_ref for fact in facts))


def _material_section(facts: Sequence[SummaryFact]) -> PartSummarySection:
    material_facts = _facts_of(facts, DrawingFactKind.MATERIAL)
    return PartSummarySection(
        key="material",
        title="材料",
        lines=tuple(line for _, line in _dedupe_lines(material_facts, DrawingFactKind.MATERIAL)),
        evidence_refs=_evidence_refs(material_facts),
    )


def _weight_section(facts: Sequence[SummaryFact]) -> PartSummarySection:
    weight_facts = _facts_of(facts, DrawingFactKind.WEIGHT)
    lines = []
    for fact in weight_facts:
        line = fact.value.strip()
        if re.search(r"(?:kg|g|克|千克|公斤)", line, re.IGNORECASE) is None:
            line = f"{line}（单位待确认）"
        if fact.requires_owner_confirmation:
            line = f"{line}（待确认）"
        lines.append(line)
    return PartSummarySection(
        key="weight",
        title="重量",
        lines=tuple(dict.fromkeys(lines)),
        evidence_refs=_evidence_refs(weight_facts),
    )


def _numbers(value: str) -> tuple[float, ...]:
    normalized = value.replace(",", ".")
    return tuple(float(item) for item in re.findall(r"\d+(?:\.\d+)?", normalized))


def _diameters(value: str) -> tuple[float, ...]:
    normalized = value.replace(",", ".")
    return tuple(
        float(item)
        for item in re.findall(r"[øØ⌀]\s*(\d+(?:\.\d+)?)", normalized, re.IGNORECASE)
    )


def _overall_size_section(facts: Sequence[SummaryFact]) -> PartSummarySection:
    dimension_facts = _facts_of(facts, DrawingFactKind.DIMENSIONAL_TOLERANCE)
    diameters: list[float] = []
    lengths: list[float] = []
    for fact in dimension_facts:
        fact_diameters = _diameters(fact.value)
        numbers = _numbers(fact.value)
        nominal = max(numbers) if numbers else None
        if fact_diameters:
            diameters.append(max(fact_diameters))
        elif nominal is not None and nominal > _KEY_TOLERANCE_LIMIT_MM:
            lengths.append(nominal)
    lines: list[str] = []
    if diameters and lengths:
        lines.append(f"约Ø{max(diameters):g} × {max(lengths):g} mm")
    elif diameters:
        lines.append(f"约Ø{max(diameters):g} mm")
    elif lengths:
        lines.append(f"约{max(lengths):g} mm")
    return PartSummarySection(
        key="overall_size",
        title="成品尺寸",
        lines=tuple(lines),
        evidence_refs=_evidence_refs(dimension_facts),
    )


def _thread_section(facts: Sequence[SummaryFact]) -> PartSummarySection:
    thread_facts = _facts_of(facts, DrawingFactKind.THREAD)
    return PartSummarySection(
        key="threads",
        title="关键螺纹",
        lines=tuple(line for _, line in _dedupe_lines(thread_facts, DrawingFactKind.THREAD)),
        evidence_refs=_evidence_refs(thread_facts),
    )


def _key_tolerance_section(facts: Sequence[SummaryFact]) -> PartSummarySection:
    key_facts: list[SummaryFact] = []
    for fact in _facts_of(facts, DrawingFactKind.DIMENSIONAL_TOLERANCE):
        numbers = _numbers(fact.value)
        if len(numbers) < 2:
            key_facts.append(fact)
            continue
        tolerance = min(numbers)
        if tolerance <= _KEY_TOLERANCE_LIMIT_MM:
            key_facts.append(fact)
    key_facts.extend(_facts_of(facts, DrawingFactKind.GEOMETRIC_TOLERANCE))

    def _canonical(fact: SummaryFact) -> str:
        kind = _kind_of(fact) or DrawingFactKind.DIMENSIONAL_TOLERANCE
        return canonical_fact_value(kind, fact.value)

    lines: list[str] = []
    seen: set[str] = set()
    for fact in sorted(key_facts, key=_canonical):
        canonical = _canonical(fact)
        if canonical in seen:
            continue
        seen.add(canonical)
        line = fact.value.strip()
        if fact.requires_owner_confirmation:
            line = f"{line}（待确认）"
        lines.append(line)
    return PartSummarySection(
        key="tolerances",
        title="关键精度",
        lines=tuple(lines),
        evidence_refs=_evidence_refs(key_facts),
    )


def _special_requirements_section(facts: Sequence[SummaryFact]) -> PartSummarySection:
    note_facts = (
        *_facts_of(facts, DrawingFactKind.TECHNICAL_NOTE),
        *_facts_of(facts, DrawingFactKind.INSPECTION_REQUIREMENT),
    )
    lines: list[str] = []
    seen: set[str] = set()
    for fact in note_facts:
        canonical = " ".join(fact.value.casefold().split())
        if canonical in seen:
            continue
        seen.add(canonical)
        line = fact.value.strip()
        if fact.requires_owner_confirmation:
            line = f"{line}（待确认）"
        lines.append(line)
    return PartSummarySection(
        key="special_requirements",
        title="特殊要求",
        lines=tuple(lines),
        evidence_refs=_evidence_refs(note_facts),
    )
