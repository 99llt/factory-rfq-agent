"""Deterministic per-part quoting summary assembled from drawing facts.

The card is a read-only presentation artifact: verified facts carry their
evidence, uncertain values stay marked, and inference fields (blank, process
route, complex features) remain empty here so an optional AI composer can fill
them as clearly-labeled suggestions.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Protocol

from .fact_coordination import canonical_fact_value, normalize_thread_callout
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


@dataclass(frozen=True, slots=True)
class PartSummaryCandidate:
    """One uncertain review candidate allowed to inform a compact quote brief."""

    kind: str
    value: str
    confidence: float
    evidence_ref: str


@dataclass(frozen=True, slots=True)
class _CandidateFact:
    kind: str
    value: str
    confidence: float
    evidence_ref: str
    requires_owner_confirmation: bool = True


@dataclass(frozen=True, slots=True)
class _DimensionCandidate:
    nominal_text: str
    nominal: float
    sign: str | None
    deviation: float | None
    evidence_ref: str


@dataclass(frozen=True, slots=True)
class _ControlFrameCandidate:
    value: float
    datum: str
    evidence_ref: str


_DIMENSION_CLUSTER = re.compile(
    r"^dimension text cluster\s*\|\s*nominal\s+(?P<nominal>[^|]+?)\s*\|\s*"
    r"(?:(?:sign\s+(?P<sign>[+\-±])\s*\|\s*deviation\s+"
    r"(?P<deviation>\d+(?:[.,]\d+)?))|(?:adjacent\s+"
    r"(?P<adjacent>\d+(?:[.,]\d+)?)))$",
    re.IGNORECASE,
)
_CONTROL_FRAME_CLUSTER = re.compile(
    r"^possible control-frame text cluster\s*\|\s*value\s+"
    r"(?P<value>\d+(?:[.,]\d+)?)\s*\|\s*datum-like\s+(?P<datum>[A-Z])$",
    re.IGNORECASE,
)
_WEIGHT_CANDIDATE = re.compile(r"^weight\s*:\s*(?P<value>.+)$", re.IGNORECASE)
_OVERALL_SIZE_CANDIDATE = re.compile(
    r"^overall size\s*\|\s*(?P<dimensions>"
    r"\d+(?:[.,]\d+)?(?:\s*[x×X*]\s*\d+(?:[.,]\d+)?){1,2})"
    r"\s*(?P<unit>mm)$",
    re.IGNORECASE,
)
_QUOTE_FEATURE_CANDIDATE = re.compile(
    r"^quote feature\s*\|\s*(?P<value>.+)$",
    re.IGNORECASE,
)
_THREAD_VALUE = re.compile(
    r"(?<!\w)(?:\d+\s*[x×X*]\s*)?M\d+(?:[.,]\d+)?"
    r"(?:\s*[x×X*]\s*\d+(?:[.,]\d+)?)?"
    r"(?:\s*\(\s*P\s*\d+(?:[.,]\d+)?\s*\))?\s*-\s*\d+[HhGg]"
)
_SCAN_THREAD_CANDIDATE = re.compile(
    r"^scan thread\s*\|\s*(?P<value>"
    r"(?:\d+\s*[x×X*]\s*)?M\d+(?:[.,]\d+)?"
    r"(?:\s*[x×X*]\s*\d+(?:[.,]\d+)?)?"
    r"(?:\s*\(\s*P\s*\d+(?:[.,]\d+)?\s*\))?"
    r"(?:\s*-\s*\d+[HhGg])?)$",
    re.IGNORECASE,
)
_DIRECT_QUOTE_CANDIDATE_KINDS = frozenset(
    {
        DrawingFactKind.MATERIAL,
        DrawingFactKind.WEIGHT,
        DrawingFactKind.GENERAL_TOLERANCE,
        DrawingFactKind.DIMENSIONAL_TOLERANCE,
        DrawingFactKind.GEOMETRIC_TOLERANCE,
        DrawingFactKind.SURFACE_ROUGHNESS,
        DrawingFactKind.THREAD,
        DrawingFactKind.SURFACE_TREATMENT,
        DrawingFactKind.INSPECTION_REQUIREMENT,
        DrawingFactKind.TECHNICAL_NOTE,
    }
)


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


def build_quote_part_summary(
    facts: Sequence[SummaryFact],
    candidates: Sequence[PartSummaryCandidate],
) -> PartSummaryCard:
    """Build a quote-first card without exposing raw OCR/review payloads."""

    candidate_facts: list[_CandidateFact] = []
    dimensions: list[_DimensionCandidate] = []
    control_frames: list[_ControlFrameCandidate] = []
    scan_overall_sizes: list[tuple[str, str]] = []
    quote_features: list[tuple[str, str]] = []
    for candidate in candidates:
        try:
            kind = DrawingFactKind(candidate.kind)
        except ValueError:
            continue
        if kind is DrawingFactKind.UNRESOLVED_ANNOTATION:
            overall_size_match = _OVERALL_SIZE_CANDIDATE.fullmatch(
                candidate.value.strip()
            )
            if overall_size_match is not None:
                dimensions_text = re.sub(
                    r"\s*[xX*]\s*",
                    " × ",
                    overall_size_match.group("dimensions").replace(",", "."),
                )
                scan_overall_sizes.append(
                    (
                        f"约 {dimensions_text} {overall_size_match.group('unit').lower()}"
                        "（扫描图视觉候选，待确认）",
                        candidate.evidence_ref,
                    )
                )
                continue
            feature_match = _QUOTE_FEATURE_CANDIDATE.fullmatch(
                candidate.value.strip()
            )
            if feature_match is not None:
                quote_features.append(
                    (feature_match.group("value").strip(), candidate.evidence_ref)
                )
                continue
            scan_thread_match = _SCAN_THREAD_CANDIDATE.fullmatch(
                candidate.value.strip()
            )
            if scan_thread_match is not None:
                candidate_facts.append(
                    _CandidateFact(
                        kind=DrawingFactKind.THREAD.value,
                        value=_normalize_thread_value(
                            scan_thread_match.group("value")
                        ),
                        confidence=candidate.confidence,
                        evidence_ref=candidate.evidence_ref,
                    )
                )
                continue
            weight_match = _WEIGHT_CANDIDATE.fullmatch(candidate.value.strip())
            if weight_match is not None:
                candidate_facts.append(
                    _CandidateFact(
                        kind=DrawingFactKind.WEIGHT.value,
                        value=weight_match.group("value").strip(),
                        confidence=candidate.confidence,
                        evidence_ref=candidate.evidence_ref,
                    )
                )
                continue
            dimension = _dimension_candidate(candidate)
            if dimension is not None:
                dimensions.append(dimension)
                continue
            control_frame = _control_frame_candidate(candidate)
            if control_frame is not None:
                control_frames.append(control_frame)
            continue
        if kind not in _DIRECT_QUOTE_CANDIDATE_KINDS:
            continue
        value = candidate.value.strip()
        if kind is DrawingFactKind.THREAD:
            scan_thread_match = _SCAN_THREAD_CANDIDATE.fullmatch(value)
            value = (
                _normalize_thread_value(scan_thread_match.group("value"))
                if scan_thread_match is not None
                else _quote_thread_value(value)
            )
        if not value:
            continue
        candidate_facts.append(
            _CandidateFact(
                kind=kind.value,
                value=value,
                confidence=candidate.confidence,
                evidence_ref=candidate.evidence_ref,
            )
        )

    combined: tuple[SummaryFact, ...] = (*facts, *candidate_facts)
    card = build_part_summary(combined)
    sections = list(card.sections)
    overall_index = next(
        index for index, section in enumerate(sections) if section.key == "overall_size"
    )
    verified_overall_size = _overall_size_section(facts)
    if verified_overall_size.lines:
        sections[overall_index] = verified_overall_size
    elif scan_overall_sizes:
        sections[overall_index] = PartSummarySection(
            key="overall_size",
            title="成品尺寸",
            lines=tuple(dict.fromkeys(line for line, _ in scan_overall_sizes)),
            evidence_refs=tuple(
                dict.fromkeys(reference for _, reference in scan_overall_sizes)
            ),
        )
    elif not sections[overall_index].lines and dimensions:
        sections[overall_index] = _candidate_overall_size_section(dimensions)
    feature_index = next(
        index for index, section in enumerate(sections) if section.key == "features"
    )
    if quote_features:
        sections[feature_index] = PartSummarySection(
            key="features",
            title="复杂特征",
            lines=tuple(
                dict.fromkeys(f"{line}（待确认）" for line, _ in quote_features)
            ),
            suggested=True,
            evidence_refs=tuple(
                dict.fromkeys(reference for _, reference in quote_features)
            ),
        )
    tolerance_index = next(
        index for index, section in enumerate(sections) if section.key == "tolerances"
    )
    sections[tolerance_index] = _quote_tolerance_section(
        combined,
        dimensions=dimensions,
        control_frames=control_frames,
    )
    special_index = next(
        index
        for index, section in enumerate(sections)
        if section.key == "special_requirements"
    )
    sections[special_index] = _quote_special_requirements_section(combined)
    sections.insert(special_index, _surface_requirements_section(combined))
    return replace(card, sections=tuple(sections))


def _dimension_candidate(candidate: PartSummaryCandidate) -> _DimensionCandidate | None:
    match = _DIMENSION_CLUSTER.fullmatch(candidate.value.strip())
    if match is None:
        return None
    nominal_text = " ".join(match.group("nominal").strip().split()).replace(",", ".")
    number = re.search(r"\d+(?:\.\d+)?", nominal_text)
    if number is None:
        return None
    raw_deviation = match.group("deviation") or match.group("adjacent")
    return _DimensionCandidate(
        nominal_text=nominal_text,
        nominal=float(number.group()),
        sign=match.group("sign"),
        deviation=(
            float(raw_deviation.replace(",", "."))
            if raw_deviation is not None
            else None
        ),
        evidence_ref=candidate.evidence_ref,
    )


def _control_frame_candidate(
    candidate: PartSummaryCandidate,
) -> _ControlFrameCandidate | None:
    match = _CONTROL_FRAME_CLUSTER.fullmatch(candidate.value.strip())
    if match is None:
        return None
    return _ControlFrameCandidate(
        value=float(match.group("value").replace(",", ".")),
        datum=match.group("datum").upper(),
        evidence_ref=candidate.evidence_ref,
    )


def _quote_thread_value(value: str) -> str:
    normalized = normalize_thread_callout(value)
    if normalized is not None:
        return normalized
    match = _THREAD_VALUE.search(value)
    if match is None:
        return ""
    return _normalize_thread_value(match.group())


def _normalize_thread_value(value: str) -> str:
    strict = normalize_thread_callout(value)
    if strict is not None:
        return strict
    normalized = " ".join(value.split()).replace(",", ".")
    normalized = re.sub(r"(?<=\d)\s*[xX*]\s*(?=M|\d)", "×", normalized)
    normalized = re.sub(r"\s*-\s*", "-", normalized)
    normalized = re.sub(r"\s*\(\s*P\s*", "(P", normalized, flags=re.IGNORECASE)
    return re.sub(r"\s*\)", ")", normalized)


def _candidate_overall_size_section(
    candidates: Sequence[_DimensionCandidate],
) -> PartSummarySection:
    diameters = sorted(
        {item.nominal for item in candidates if re.match(r"^[Ø⌀]", item.nominal_text)},
        reverse=True,
    )
    lengths = sorted(
        {
            item.nominal
            for item in candidates
            if not re.match(r"^[Ø⌀R]", item.nominal_text)
        },
        reverse=True,
    )
    line: str | None = None
    if diameters and lengths:
        line = f"约 Ø{diameters[0]:g} × {lengths[0]:g} mm（图纸尺寸候选，待确认）"
    elif len(lengths) >= 2:
        line = f"约 {lengths[0]:g} × {lengths[1]:g} mm（图纸尺寸候选，待确认）"
    elif diameters:
        line = f"约 Ø{diameters[0]:g} mm（图纸尺寸候选，待确认）"
    elif lengths:
        line = f"约 {lengths[0]:g} mm（图纸尺寸候选，待确认）"
    return PartSummarySection(
        key="overall_size",
        title="成品尺寸",
        lines=(line,) if line is not None else (),
        evidence_refs=tuple(dict.fromkeys(item.evidence_ref for item in candidates)),
    )


def _quote_tolerance_section(
    facts: Sequence[SummaryFact],
    *,
    dimensions: Sequence[_DimensionCandidate],
    control_frames: Sequence[_ControlFrameCandidate],
) -> PartSummarySection:
    base = _key_tolerance_section(facts)
    lines = list(base.lines)
    refs = list(base.evidence_refs)
    for fact in _facts_of(facts, DrawingFactKind.GENERAL_TOLERANCE):
        line = fact.value.strip()
        if fact.requires_owner_confirmation:
            line += "（待确认）"
        if line not in lines:
            lines.append(line)
        refs.append(fact.evidence_ref)
    for item in dimensions:
        if re.search(r"[A-Za-z]\d+", item.nominal_text) is None:
            continue
        detail = (
            f"{item.sign or '±'}{item.deviation:g} mm"
            if item.deviation is not None
            else "公差待确认"
        )
        line = f"{item.nominal_text}（{detail}，待确认）"
        if line not in lines:
            lines.append(line)
        refs.append(item.evidence_ref)
    precise = sorted(
        {
            item.deviation
            for item in dimensions
            if item.deviation is not None and 0 < item.deviation <= _KEY_TOLERANCE_LIMIT_MM
        }
    )
    if precise:
        lines.append(f"最高尺寸精度候选：{precise[0]:g} mm 级（待确认）")
        refs.extend(
            item.evidence_ref for item in dimensions if item.deviation == precise[0]
        )
    if control_frames:
        values = " / ".join(
            f"{value:g}" for value in sorted({item.value for item in control_frames})
        )
        datums = " / ".join(sorted({item.datum for item in control_frames}))
        lines.append(f"形位公差候选：{values} mm，相对基准 {datums}（待确认）")
        refs.extend(item.evidence_ref for item in control_frames)
    return PartSummarySection(
        key="tolerances",
        title="关键精度",
        lines=tuple(dict.fromkeys(lines)),
        evidence_refs=tuple(dict.fromkeys(refs)),
    )


def _surface_requirements_section(facts: Sequence[SummaryFact]) -> PartSummarySection:
    surface_facts = (
        *_facts_of(facts, DrawingFactKind.SURFACE_TREATMENT),
        *_facts_of(facts, DrawingFactKind.SURFACE_ROUGHNESS),
    )
    lines: list[str] = []
    refs: list[str] = []

    def add(line: str, matching: Sequence[SummaryFact]) -> None:
        if not matching:
            return
        if any(item.requires_owner_confirmation for item in matching):
            line += "（待确认）"
        if line not in lines:
            lines.append(line)
        refs.extend(item.evidence_ref for item in matching)

    sandblast = tuple(
        item
        for item in surface_facts
        if re.search(r"sandblast|喷砂", item.value, re.IGNORECASE)
    )
    if sandblast:
        grades = [
            match.group()
            for item in sandblast
            if (match := re.search(r"#\s*\d+", item.value)) is not None
        ]
        add(f"{grades[0].replace(' ', '') if grades else ''} 喷砂".strip(), sandblast)
    hard_anodized = tuple(
        item
        for item in surface_facts
        if re.search(r"hard.{0,12}anodiz|硬质.{0,6}阳极", item.value, re.IGNORECASE)
    )
    if hard_anodized:
        black = any(re.search(r"black|黑", item.value, re.IGNORECASE) for item in hard_anodized)
        add(("黑色" if black else "") + "硬质阳极氧化", hard_anodized)
    no_contact = tuple(
        item
        for item in surface_facts
        if re.search(
            r"contact spots?.{0,20}not allowed|不允许.{0,12}(?:接触|夹具)",
            item.value,
            re.IGNORECASE,
        )
    )
    add("A 面不允许夹具接触痕", no_contact)
    roughness = _facts_of(facts, DrawingFactKind.SURFACE_ROUGHNESS)
    for item in roughness:
        add(f"表面粗糙度 {item.value.strip()}", (item,))
    return PartSummarySection(
        key="surface_requirements",
        title="表面与外观",
        lines=tuple(lines),
        evidence_refs=tuple(dict.fromkeys(refs)),
    )


def _quote_special_requirements_section(
    facts: Sequence[SummaryFact],
) -> PartSummarySection:
    """Compress recognized technical notes into quote-relevant Chinese facts."""

    note_facts = (
        *_facts_of(facts, DrawingFactKind.TECHNICAL_NOTE),
        *_facts_of(facts, DrawingFactKind.INSPECTION_REQUIREMENT),
    )
    patterns = (
        (r"sharp edges?.{0,20}blunted|锐边.{0,8}(?:倒钝|去毛刺)", "锐边倒钝"),
        (r"\bdeburr\b|去毛刺", "去毛刺要求"),
        (
            r"cover all m2[,.]?5 threads?.{0,24}(?:coating|anodiz)|"
            r"m2[,.]?5.{0,20}(?:遮蔽|保护)",
            "M2.5螺纹氧化前遮蔽",
        ),
        (
            r"not indicated sizes?.{0,40}(?:volumetric|3d).{0,12}model|"
            r"未标注尺寸.{0,12}(?:三维|3d).{0,6}模型",
            "未标注尺寸按3D模型制作",
        ),
        (r"first article|\bfai\b|首件(?:检验|报告)", "需要首件检验（FAI）"),
        (r"full dimensional|全尺寸(?:检验|报告)", "需要全尺寸检验报告"),
        (r"\bcmm\b|coordinate measuring|三坐标", "需要三坐标检测"),
        (r"material cert|材质证明|材料证明", "需要材料证明"),
    )
    lines: list[str] = []
    refs: list[str] = []
    for pattern, label in patterns:
        matching = tuple(
            item for item in note_facts if re.search(pattern, item.value, re.IGNORECASE)
        )
        if not matching:
            continue
        line = label
        if any(item.requires_owner_confirmation for item in matching):
            line += "（待确认）"
        if line not in lines:
            lines.append(line)
        refs.extend(item.evidence_ref for item in matching)
    return PartSummarySection(
        key="special_requirements",
        title="特殊要求",
        lines=tuple(lines),
        evidence_refs=tuple(dict.fromkeys(refs)),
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
        unit_missing = re.search(r"(?:kg|g|克|千克|公斤)", line, re.IGNORECASE) is None
        if unit_missing:
            line = f"{line}（单位待确认）"
        if fact.requires_owner_confirmation and not unit_missing:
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
