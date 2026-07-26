"""Pure policy for turning immutable drawing reviews into an effective quote gate."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from hashlib import sha256

from factory_rfq.drawing.fact_coordination import (
    canonical_fact_value,
    normalize_thread_callout,
    thread_callout_stem,
)
from factory_rfq.drawing.model import DrawingFactKind

from .contracts import (
    AcceptedDrawingReviewCandidate,
    AgentResponse,
    CustomerMessage,
    DrawingAnalysisSnapshot,
    DrawingCustomerConfirmation,
    DrawingFactSnapshot,
    DrawingQuoteBasis,
    DrawingQuoteSnapshot,
    DrawingReviewCandidateSnapshot,
    DrawingReviewDecision,
    DrawingReviewDecisionAction,
    DrawingReviewItemSnapshot,
    DrawingReviewType,
)

_BARE_CUSTOMER_AFFIRMATION = re.compile(
    r"^\s*(?:是(?:的)?|对(?:的)?|没错|正确|确认)[。！!，,]?\s*$"
)
_WEIGHT_UNIT_PROPOSAL = re.compile(
    r"(?:重量|质量)[^。！？]{0,160}?"
    r"单位(?:应为|为|是)\s*(kg|g)(?=[^a-zA-Z]|$)"
    r"[^。！？]{0,60}?请确认",
    re.IGNORECASE,
)
_DRAWING_UNIT_PROPOSAL = re.compile(
    r"图纸[^。！？]{0,200}?(?:尺寸|标注)[^。！？]{0,160}?"
    r"单位(?:应为|为|是)\s*(mm|inch)(?=[^a-zA-Z]|$)"
    r"[^。！？]{0,60}?请确认",
    re.IGNORECASE,
)


class DrawingReviewState(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"
    UNABLE_TO_DETERMINE = "unable_to_determine"


class DrawingReviewCarryForwardDisposition(StrEnum):
    """Whether one immutable owner decision is safe on the next revision."""

    INHERIT = "inherit"
    INVALIDATE = "invalidate"


@dataclass(frozen=True, slots=True)
class DrawingReviewCarryForwardPlan:
    """Pure carry-forward result; persistence identity and time stay with callers."""

    source_decision: DrawingReviewDecision
    disposition: DrawingReviewCarryForwardDisposition
    reason_code: str
    target_review_item: DrawingReviewItemSnapshot | None = None
    candidate_id: str | None = None
    resolved_value: str | None = None
    accepted_candidates: tuple[AcceptedDrawingReviewCandidate, ...] = ()


def plan_drawing_review_carry_forward(
    source_decisions: Sequence[DrawingReviewDecision],
    target_review_items: Sequence[DrawingReviewItemSnapshot],
) -> tuple[DrawingReviewCarryForwardPlan, ...]:
    """Carry only an exact item/candidate/canonical-value match to the next revision.

    Manual values, ignores and unable-to-determine decisions express judgment about
    the old analysis, so a new analysis always asks the owner to confirm them again.
    """

    target_by_id: dict[str, DrawingReviewItemSnapshot] = {}
    for item in target_review_items:
        if item.id in target_by_id:
            raise ValueError("drawing review identity must be unique on the revision")
        target_by_id[item.id] = item

    plans: list[DrawingReviewCarryForwardPlan] = []
    inheritable_actions = {
        DrawingReviewDecisionAction.ACCEPT_CANDIDATES,
        DrawingReviewDecisionAction.CHOOSE,
        DrawingReviewDecisionAction.ASSIGN_SCOPE,
    }
    for decision in source_decisions:
        target = target_by_id.get(decision.review_item_id)
        if target is None:
            plans.append(
                DrawingReviewCarryForwardPlan(
                    source_decision=decision,
                    disposition=DrawingReviewCarryForwardDisposition.INVALIDATE,
                    reason_code="review_item_changed",
                )
            )
            continue
        if decision.action not in inheritable_actions:
            plans.append(
                DrawingReviewCarryForwardPlan(
                    source_decision=decision,
                    disposition=DrawingReviewCarryForwardDisposition.INVALIDATE,
                    reason_code="action_requires_reconfirmation",
                    target_review_item=target,
                )
            )
            continue
        if decision.action is DrawingReviewDecisionAction.ACCEPT_CANDIDATES:
            target_candidates = {item.id: item for item in target.candidates}
            accepted_by_id = {
                item.candidate_id: item for item in decision.accepted_candidates
            }
            exact_bulk_match = (
                drawing_review_accepts_candidates(target)
                and set(accepted_by_id) == set(target_candidates)
                and all(
                    assignment.candidate_value is not None
                    and _bulk_candidate_values_match(
                        target.affected_field,
                        assignment.candidate_value,
                        target_candidates[candidate_id].value,
                    )
                    for candidate_id, assignment in accepted_by_id.items()
                )
            )
            if not exact_bulk_match:
                plans.append(
                    DrawingReviewCarryForwardPlan(
                        source_decision=decision,
                        disposition=DrawingReviewCarryForwardDisposition.INVALIDATE,
                        reason_code="accepted_candidates_changed",
                        target_review_item=target,
                    )
                )
                continue
            plans.append(
                DrawingReviewCarryForwardPlan(
                    source_decision=decision,
                    disposition=DrawingReviewCarryForwardDisposition.INHERIT,
                    reason_code="exact_review_item_candidates_and_values",
                    target_review_item=target,
                    accepted_candidates=tuple(
                        AcceptedDrawingReviewCandidate(
                            candidate_id=candidate_id,
                            subject_ref=accepted_by_id[candidate_id].subject_ref,
                            subject_label=accepted_by_id[candidate_id].subject_label,
                            candidate_value=(
                                accepted_by_id[candidate_id].candidate_value
                                if target.affected_field
                                == DrawingFactKind.THREAD.value
                                else target_candidates[candidate_id].value
                            ),
                        )
                        for candidate_id in sorted(target_candidates)
                    ),
                )
            )
            continue
        candidate = next(
            (
                item
                for item in target.candidates
                if item.id == decision.candidate_id
            ),
            None,
        )
        if (
            candidate is None
            or decision.resolved_value is None
            or _canonical_value(candidate.value)
            != _canonical_value(decision.resolved_value)
        ):
            plans.append(
                DrawingReviewCarryForwardPlan(
                    source_decision=decision,
                    disposition=DrawingReviewCarryForwardDisposition.INVALIDATE,
                    reason_code="candidate_changed",
                    target_review_item=target,
                )
            )
            continue
        plans.append(
            DrawingReviewCarryForwardPlan(
                source_decision=decision,
                disposition=DrawingReviewCarryForwardDisposition.INHERIT,
                reason_code="exact_review_item_candidate_and_value",
                target_review_item=target,
                candidate_id=candidate.id,
                resolved_value=(
                    decision.resolved_value
                    if target.affected_field == DrawingFactKind.THREAD.value
                    else candidate.value
                ),
            )
        )
    return tuple(plans)


_QUOTE_AFFECTING_FIELDS = frozenset(
    {
        "material",
        "declared_unit",
        "cad_unit",
        "general_tolerance",
        "dimensional_tolerance",
        "geometric_tolerance",
        "surface_roughness",
        "thread",
        "surface_treatment",
        "heat_treatment",
        "inspection_requirement",
    }
)
_CUSTOMER_OR_SYSTEM_REVIEW_CODES = frozenset(
    {
        "drawing_annotation_requires_visual_review",
        "drawing_instruction_text_detected",
        "drawing_requires_3d_model",
        "drawing_unit_not_declared",
        "possible_geometric_tolerance_graphics_require_visual_review",
    }
)
_AUTO_RESOLVE_CANDIDATE_FIELDS = frozenset(
    {
        "thread",
        "dimensional_tolerance",
        "geometric_tolerance",
        "surface_treatment",
    }
)
_AUTO_RESOLVE_MIN_CONFIDENCE = 0.95
_SUPPORTED_GENERAL_TOLERANCE = re.compile(
    r"(?:\bISO\s*2768\b|"
    r"\bH\d+\s*;\s*h\d+\s*;\s*IT\d+(?:\s*/\s*\d+)?\b|"
    r"(?:±|\+/-)\s*\d)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class EffectiveDrawingReview:
    message_id: str
    attachment_id: str
    review_item_id: str
    review_item: DrawingReviewItemSnapshot
    state: DrawingReviewState
    affects_quote: bool
    blocks_quote: bool
    current_decision: DrawingReviewDecision | None
    decision_history: tuple[DrawingReviewDecision, ...]
    customer_confirmation: DrawingCustomerConfirmation | None = None


@dataclass(frozen=True, slots=True)
class DrawingQuoteGate:
    """One revision-consistent manual/automatic quote decision over a drawing package."""

    snapshot: DrawingQuoteSnapshot
    effective_reviews: tuple[EffectiveDrawingReview, ...]
    strict_blocker_ids: tuple[str, ...]
    manual_blocker_ids: tuple[str, ...]
    attachment_fingerprint: str
    fact_digest: str
    decision_ids: tuple[str, ...]


def evaluate_drawing_quote_snapshot(
    snapshot: DrawingQuoteSnapshot,
) -> DrawingQuoteGate:
    """Derive every quote-gate value from one immutable workspace snapshot."""

    if snapshot.active_message_id is None:
        effective: tuple[EffectiveDrawingReview, ...] = ()
    elif snapshot.pending:
        effective = ()
    else:
        effective = resolve_drawing_reviews(
            tuple(
                (snapshot.active_message_id, analysis)
                for analysis in snapshot.analyses
            ),
            snapshot.decisions,
            snapshot.customer_confirmations,
        )
    pending_blocker = (
        (f"drawing_analysis_pending:{snapshot.active_message_id}",)
        if snapshot.pending and snapshot.active_message_id is not None
        else ()
    )
    strict_blockers = (
        *pending_blocker,
        *(item.review_item_id for item in effective if item.blocks_quote),
    )
    manual_blockers = (
        *pending_blocker,
        *(
            item.review_item_id
            for item in effective
            if item.blocks_quote
            and item.state is not DrawingReviewState.UNABLE_TO_DETERMINE
        ),
    )
    quote_decisions: list[DrawingReviewDecision] = []
    fact_rows: list[tuple[str, ...]] = []
    for analysis in snapshot.analyses:
        for fact in analysis.facts:
            if fact.requires_owner_confirmation or not drawing_field_affects_quote(
                fact.kind
            ):
                continue
            fact_rows.append(
                (
                    "verified",
                    analysis.attachment_sha256,
                    fact.kind,
                    _canonical_value(fact.value),
                    fact.subject_ref or "",
                    fact.evidence_ref,
                )
            )
    for effective_review in effective:
        decision = effective_review.current_decision
        customer_confirmation = effective_review.customer_confirmation
        if not effective_review.affects_quote:
            continue
        if decision is None and customer_confirmation is not None:
            fact_rows.append(
                (
                    "customer_confirmation",
                    effective_review.review_item_id,
                    effective_review.review_item.affected_field or "unknown",
                    _canonical_value(customer_confirmation.value),
                    customer_confirmation.source_message_id,
                    customer_confirmation.response_id,
                )
            )
            continue
        if (
            decision is None
            and customer_confirmation is None
            and _automatically_resolves_candidates(
                effective_review.review_item
            )
        ):
            fact_rows.extend(
                (
                    "automatic_candidate",
                    effective_review.review_item_id,
                    effective_review.review_item.affected_field or "unknown",
                    _canonical_value(candidate.value),
                    candidate.id,
                )
                for candidate in effective_review.review_item.candidates
            )
            continue
        if decision is None:
            continue
        quote_decisions.append(decision)
        if decision.action is DrawingReviewDecisionAction.ACCEPT_CANDIDATES:
            candidates = {
                item.id: item for item in effective_review.review_item.candidates
            }
            for assignment in decision.accepted_candidates:
                candidate = candidates.get(assignment.candidate_id)
                fact_rows.append(
                    (
                        "decision_candidate",
                        effective_review.review_item_id,
                        effective_review.review_item.affected_field or "unknown",
                        decision.action.value,
                        _canonical_value(candidate.value if candidate is not None else ""),
                        assignment.subject_ref or "",
                        assignment.candidate_id,
                        decision.id,
                    )
                )
            continue
        fact_rows.append(
            (
                "decision",
                effective_review.review_item_id,
                effective_review.review_item.affected_field or "unknown",
                decision.action.value,
                _canonical_value(decision.resolved_value or ""),
                decision.subject_ref or "",
                decision.candidate_id or "",
                decision.id,
            )
        )
    decision_ids = tuple(sorted(item.id for item in quote_decisions))
    return DrawingQuoteGate(
        snapshot=snapshot,
        effective_reviews=effective,
        strict_blocker_ids=tuple(strict_blockers),
        manual_blocker_ids=tuple(manual_blockers),
        attachment_fingerprint=_canonical_digest(snapshot.attachment_sha256s),
        fact_digest=_canonical_digest(tuple(sorted(fact_rows))),
        decision_ids=decision_ids,
    )


def drawing_quote_basis_matches(
    gate: DrawingQuoteGate,
    basis: DrawingQuoteBasis,
) -> bool:
    """Compare only quote-bearing identity; workspace revision remains audit evidence."""

    return (
        gate.snapshot.conversation_id == basis.conversation_id
        and gate.snapshot.active_message_id == basis.active_drawing_message_id
        and gate.snapshot.active_analysis_revision_id
        == basis.active_analysis_revision_id
        and gate.attachment_fingerprint == basis.attachment_fingerprint
        and gate.fact_digest == basis.fact_digest
        and gate.decision_ids == basis.decision_ids
    )


def drawing_review_items(
    analysis: DrawingAnalysisSnapshot,
) -> tuple[DrawingReviewItemSnapshot, ...]:
    """Expose current review items and safely adapt legacy confirmation facts."""

    items = [
        _normalize_general_tolerance_review_item(
            _normalize_thread_review_item(item)
        )
        for item in analysis.review_items
    ]
    for fact in analysis.facts:
        if not fact.requires_owner_confirmation or _legacy_fact_is_covered(fact, items):
            continue
        value_key = _canonical_value(fact.value)
        candidate_id = _legacy_id(
            "drawing-review-candidate",
            analysis.attachment_sha256,
            fact.kind,
            value_key,
            fact.evidence_ref,
        )
        items.append(
            DrawingReviewItemSnapshot(
                id=_legacy_id(
                    "drawing-review-item",
                    analysis.attachment_sha256,
                    fact.kind,
                    value_key,
                    fact.evidence_ref,
                ),
                review_type=DrawingReviewType.UNCERTAIN,
                code="legacy_fact_requires_owner_confirmation",
                severity="warning",
                affected_field=fact.kind,
                candidates=(
                    DrawingReviewCandidateSnapshot(
                        id=candidate_id,
                        value=fact.value,
                        confidence=fact.confidence,
                        evidence=((fact.evidence,) if fact.evidence is not None else ()),
                        subject_ref=fact.subject_ref,
                        subject_label=fact.subject_label,
                        subject_status=(
                            "confirmed"
                            if fact.subject_ref is not None
                            else "hint"
                            if fact.subject_label is not None
                            else "unknown"
                        ),
                    ),
                ),
                evidence_refs=(fact.evidence_ref,),
                reason_codes=("legacy_snapshot_requires_confirmation",),
            )
        )
    represented_codes = {item.code for item in items}
    for code in analysis.blocker_codes:
        if _blocker_code_is_covered(code, represented_codes):
            continue
        if code.startswith("drawing_technical_status_") and any(
            _affects_quote(item) for item in items
        ):
            continue
        if code == "no_machining_facts_detected" and any(
            item.candidates for item in items
        ):
            # Detection succeeded but everything is pending confirmation; the
            # honest review items are the candidates, not a "nothing found" blocker.
            continue
        items.append(_analysis_blocker_review(analysis, code))
        represented_codes.add(code)
    if (
        analysis.disposition != "analyzed"
        and not any(_affects_quote(item) for item in items)
        and (analysis.disposition != "review_required" or not items)
    ):
        items.append(
            _analysis_blocker_review(
                analysis,
                f"drawing_disposition_{analysis.disposition}",
            )
        )
    return tuple(_merge_part_scoped_items(analysis, items))


def _normalize_thread_review_item(
    item: DrawingReviewItemSnapshot,
) -> DrawingReviewItemSnapshot:
    if item.affected_field != DrawingFactKind.THREAD.value or not item.candidates:
        return item
    normalized_by_id = {
        candidate.id: normalize_thread_callout(candidate.value)
        for candidate in item.candidates
    }
    valid_stems = {
        stem
        for candidate in item.candidates
        if normalized_by_id[candidate.id] is not None
        if (stem := thread_callout_stem(candidate.value)) is not None
    }
    candidates_by_value: dict[str, DrawingReviewCandidateSnapshot] = {}
    for candidate in item.candidates:
        normalized = normalized_by_id[candidate.id]
        stem = thread_callout_stem(candidate.value)
        if normalized is None and stem is not None and stem in valid_stems:
            continue
        display_value = normalized or candidate.value.strip()
        canonical = canonical_fact_value(DrawingFactKind.THREAD, display_value)
        prepared = replace(candidate, value=display_value)
        existing = candidates_by_value.get(canonical)
        candidates_by_value[canonical] = (
            prepared
            if existing is None
            else _merge_review_candidates(existing, prepared)
        )
    candidates = tuple(candidates_by_value.values())
    resolution_mode = item.resolution_mode
    if len(candidates) == 1 and resolution_mode in {
        "accept_candidates",
        "choose_one",
    }:
        resolution_mode = "confirm_candidate"
    return replace(
        item,
        candidates=candidates,
        resolution_mode=resolution_mode,
    )


def _normalize_general_tolerance_review_item(
    item: DrawingReviewItemSnapshot,
) -> DrawingReviewItemSnapshot:
    """Remove title-block labels that older analyzers misclassified as tolerances."""

    if item.affected_field != DrawingFactKind.GENERAL_TOLERANCE.value:
        return item
    candidates = tuple(
        candidate
        for candidate in item.candidates
        if _SUPPORTED_GENERAL_TOLERANCE.search(candidate.value) is not None
    )
    return replace(item, candidates=candidates)


def _merge_review_candidates(
    first: DrawingReviewCandidateSnapshot,
    second: DrawingReviewCandidateSnapshot,
) -> DrawingReviewCandidateSnapshot:
    evidence = tuple(
        {
            item.ref: item
            for item in (*first.evidence, *second.evidence)
        }.values()
    )
    confidence_values = tuple(
        value
        for value in (first.confidence, second.confidence)
        if value is not None
    )
    subject_rank = {"unknown": 0, "hint": 1, "confirmed": 2}
    subject_source = (
        second
        if subject_rank[second.subject_status] > subject_rank[first.subject_status]
        else first
    )
    return replace(
        first,
        confidence=max(confidence_values) if confidence_values else None,
        evidence=evidence,
        subject_ref=subject_source.subject_ref,
        subject_label=subject_source.subject_label,
        subject_status=subject_source.subject_status,
    )


def _merge_part_scoped_items(
    analysis: DrawingAnalysisSnapshot,
    items: list[DrawingReviewItemSnapshot],
) -> list[DrawingReviewItemSnapshot]:
    """Collapse single-fact confirmations into one accept-all item per part+field.

    Uncertain single-candidate items for quote-affecting bulk fields (thread,
    tolerances, surface treatment) describe one part as a whole; the owner
    reviews them together. True conflicts, blockers and multi-candidate items
    keep their individual review items.
    """

    groups: dict[tuple[str, str], list[DrawingReviewItemSnapshot]] = {}
    for item in items:
        key = _part_group_key(item)
        if key is not None:
            groups.setdefault(key, []).append(item)
    if not any(len(members) > 1 for members in groups.values()):
        return items
    merged_by_member_id: dict[str, DrawingReviewItemSnapshot] = {}
    for (field, subject_ref), members in groups.items():
        if len(members) < 2:
            continue
        merged_item = _merged_part_item(analysis, field, subject_ref, members)
        for member in members:
            merged_by_member_id[member.id] = merged_item
    result: list[DrawingReviewItemSnapshot] = []
    emitted: set[str] = set()
    for item in items:
        selected_merged = merged_by_member_id.get(item.id)
        if selected_merged is None:
            result.append(item)
        elif selected_merged.id not in emitted:
            emitted.add(selected_merged.id)
            result.append(selected_merged)
    return result


def _part_group_key(item: DrawingReviewItemSnapshot) -> tuple[str, str] | None:
    if item.affected_field not in _BULK_ACCEPT_FIELDS:
        return None
    if item.review_type is not DrawingReviewType.UNCERTAIN or item.severity != "warning":
        return None
    relation = item.relation or (
        "true_conflict"
        if item.code == "drawing_fact_conflict"
        else "scope_uncertain"
        if item.code == "drawing_fact_scope_uncertain"
        else None
    )
    if relation == "true_conflict":
        return None
    if len(item.candidates) != 1:
        return None
    if drawing_review_resolution_mode(item) != "confirm_candidate":
        return None
    candidate = item.candidates[0]
    return (item.affected_field or "", candidate.subject_ref or "")


def _merged_part_item(
    analysis: DrawingAnalysisSnapshot,
    field: str,
    subject_ref: str,
    members: Sequence[DrawingReviewItemSnapshot],
) -> DrawingReviewItemSnapshot:
    candidates = sorted(
        (member.candidates[0] for member in members),
        key=lambda candidate: (_canonical_value(candidate.value), candidate.id),
    )
    return DrawingReviewItemSnapshot(
        id=_legacy_id(
            "drawing-review-item-grouped",
            analysis.attachment_sha256,
            field,
            subject_ref,
            *(candidate.id for candidate in candidates),
        ),
        review_type=DrawingReviewType.UNCERTAIN,
        code="drawing_fact_part_group_uncertain",
        severity="warning",
        affected_field=field,
        candidates=tuple(candidates),
        evidence_refs=tuple(
            dict.fromkeys(ref for member in members for ref in member.evidence_refs)
        ),
        reason_codes=tuple(
            dict.fromkeys(
                (
                    "grouped_part_review",
                    *(code for member in members for code in member.reason_codes),
                )
            )
        ),
        relation="scope_uncertain",
        resolution_mode="accept_candidates",
    )


def resolve_drawing_reviews(
    analyses: Sequence[tuple[str, DrawingAnalysisSnapshot]],
    decisions: Sequence[DrawingReviewDecision],
    customer_confirmations: Sequence[DrawingCustomerConfirmation] = (),
) -> tuple[EffectiveDrawingReview, ...]:
    """Resolve append-only decisions without mutating the frozen analysis reports."""

    history_by_key: dict[tuple[str, str], list[DrawingReviewDecision]] = {}
    for decision in decisions:
        history_by_key.setdefault(
            (decision.message_id, decision.review_item_id),
            [],
        ).append(decision)

    seen: set[tuple[str, str]] = set()
    resolved: list[EffectiveDrawingReview] = []
    for message_id, analysis in analyses:
        if not message_id.strip():
            raise ValueError("drawing review message id must not be empty")
        for item in drawing_review_items(analysis):
            key = (message_id, item.id)
            if key in seen:
                raise ValueError("drawing review identity must be unique within a message")
            seen.add(key)
            history = tuple(history_by_key.get(key, ()))
            current = history[-1] if history else None
            customer_confirmation = (
                None
                if current is not None
                else _matching_customer_confirmation(
                    item,
                    customer_confirmations,
                )
            )
            automatically_resolved = (
                current is None
                and customer_confirmation is None
                and _automatically_resolves_candidates(item)
            )
            state = (
                DrawingReviewState.RESOLVED
                if customer_confirmation is not None or automatically_resolved
                else _effective_state(current)
            )
            affects_quote = _affects_quote(item)
            resolved.append(
                EffectiveDrawingReview(
                    message_id=message_id,
                    attachment_id=analysis.attachment_id,
                    review_item_id=item.id,
                    review_item=item,
                    state=state,
                    affects_quote=affects_quote,
                    blocks_quote=(
                        affects_quote and state is not DrawingReviewState.RESOLVED
                    ),
                    current_decision=current,
                    decision_history=history,
                    customer_confirmation=customer_confirmation,
                )
            )
    return tuple(resolved)


def effective_drawing_facts(
    analysis: DrawingAnalysisSnapshot,
    *,
    message_id: str,
    decisions: Sequence[DrawingReviewDecision],
    customer_confirmations: Sequence[DrawingCustomerConfirmation] = (),
) -> tuple[DrawingFactSnapshot, ...]:
    """Project immutable drawing facts together with the latest owner decisions.

    The source analysis remains untouched for replay. Resolved review candidates
    replace the uncertain observations they cover, ignored observations disappear
    from the effective view, and unresolved reviews stay pending.
    """

    reviews = {
        item.review_item_id: item
        for item in resolve_drawing_reviews(
            ((message_id, analysis),),
            decisions,
            customer_confirmations,
        )
    }
    resolved_items: list[DrawingReviewItemSnapshot] = []
    owner_facts: list[DrawingFactSnapshot] = []
    for review_item in drawing_review_items(analysis):
        effective = reviews[review_item.id]
        if effective.customer_confirmation is not None:
            resolved_items.append(review_item)
            owner_facts.append(
                DrawingFactSnapshot(
                    kind=review_item.affected_field or review_item.code,
                    value=effective.customer_confirmation.value,
                    confidence=1.0,
                    evidence_ref=(
                        f"message:{effective.customer_confirmation.source_message_id}"
                    ),
                    requires_owner_confirmation=False,
                )
            )
            continue
        if (
            effective.state is DrawingReviewState.RESOLVED
            and effective.current_decision is None
            and _automatically_resolves_candidates(review_item)
        ):
            resolved_items.append(review_item)
            for candidate in review_item.candidates:
                evidence = candidate.evidence[0] if candidate.evidence else None
                owner_facts.append(
                    DrawingFactSnapshot(
                        kind=review_item.affected_field or review_item.code,
                        value=candidate.value,
                        confidence=(
                            candidate.confidence
                            if candidate.confidence is not None
                            else 1.0
                        ),
                        evidence_ref=(
                            evidence.ref
                            if evidence is not None
                            else next(
                                iter(review_item.evidence_refs),
                                f"drawing-review:{review_item.id}",
                            )
                        ),
                        requires_owner_confirmation=False,
                        evidence=evidence,
                        subject_ref=candidate.subject_ref,
                        subject_label=candidate.subject_label,
                    )
                )
            continue
        if (
            effective.state is not DrawingReviewState.RESOLVED
            or effective.current_decision is None
        ):
            continue
        resolved_items.append(review_item)
        decision = effective.current_decision
        candidates = {candidate.id: candidate for candidate in review_item.candidates}
        if decision.action is DrawingReviewDecisionAction.ACCEPT_CANDIDATES:
            for assignment in decision.accepted_candidates:
                selected_candidate = candidates.get(assignment.candidate_id)
                if selected_candidate is None or review_item.affected_field is None:
                    continue
                owner_facts.append(
                    _owner_confirmed_fact(
                        kind=review_item.affected_field,
                        value=selected_candidate.value,
                        confidence=selected_candidate.confidence,
                        candidate=selected_candidate,
                        decision=decision,
                        subject_ref=assignment.subject_ref,
                        subject_label=(
                            assignment.subject_label
                            or selected_candidate.subject_label
                        ),
                    )
                )
            continue
        if decision.action not in {
            DrawingReviewDecisionAction.CHOOSE,
            DrawingReviewDecisionAction.MANUAL_VALUE,
            DrawingReviewDecisionAction.ASSIGN_SCOPE,
        }:
            continue
        if review_item.affected_field is None or decision.resolved_value is None:
            continue
        selected = candidates.get(decision.candidate_id or "")
        owner_facts.append(
            _owner_confirmed_fact(
                kind=review_item.affected_field,
                value=decision.resolved_value,
                confidence=(selected.confidence if selected is not None else None),
                candidate=selected,
                decision=decision,
                subject_ref=decision.subject_ref,
                subject_label=(selected.subject_label if selected is not None else None),
            )
        )

    retained = tuple(
        fact
        for fact in analysis.facts
        if not (
            fact.requires_owner_confirmation
            and any(
                _review_item_covers_fact(review_item, fact)
                for review_item in resolved_items
            )
        )
    )
    effective_facts: list[DrawingFactSnapshot] = []
    seen_facts: set[tuple[str, str, str]] = set()
    known_kinds = {kind.value for kind in DrawingFactKind}
    for fact in (*retained, *owner_facts):
        canonical = (
            canonical_fact_value(DrawingFactKind(fact.kind), fact.value)
            if fact.kind in known_kinds
            else _canonical_value(fact.value)
        )
        identity = (fact.kind, canonical, fact.subject_ref or "")
        if identity in seen_facts:
            continue
        seen_facts.add(identity)
        effective_facts.append(fact)
    return tuple(effective_facts)


def _matching_customer_confirmation(
    item: DrawingReviewItemSnapshot,
    confirmations: Sequence[DrawingCustomerConfirmation],
) -> DrawingCustomerConfirmation | None:
    affected = (item.affected_field or item.code).casefold()
    accepted_fields = (
        {"drawing_unit"}
        if affected
        in {"drawing_unit_not_declared", "declared_unit", "cad_unit", "drawing_unit"}
        else {"thread_spec"}
        if affected == "thread"
        else {"weight_unit"}
        if affected == "weight"
        else set()
    )
    if not accepted_fields:
        return None
    return next(
        (
            confirmation
            for confirmation in reversed(tuple(confirmations))
            if confirmation.field in accepted_fields
        ),
        None,
    )


def contextual_unit_confirmations(
    *,
    messages: Sequence[CustomerMessage],
    responses: Sequence[AgentResponse],
) -> tuple[DrawingCustomerConfirmation, ...]:
    """Recover unit facts from legacy bare affirmations conservatively.

    Older event streams persisted the customer's ``是的`` but did not persist the
    proposed unit as a candidate.  Recovery is limited to an immediately preceding
    Agent response that explicitly proposes the unit and asks for confirmation.
    It therefore restores existing customer intent without treating a generic
    affirmation elsewhere in the conversation as a unit answer.
    """

    accepted_messages = tuple(
        sorted(
            (item for item in messages if item.accepted_for_processing),
            key=lambda item: (item.received_at, item.id),
        )
    )
    agent_responses = tuple(
        sorted(
            responses,
            key=lambda item: (item.created_at, item.id),
        )
    )
    latest_by_field: dict[str, DrawingCustomerConfirmation] = {}
    for answer in accepted_messages:
        if not _BARE_CUSTOMER_AFFIRMATION.fullmatch(answer.redacted_text):
            continue
        prior = next(
            (
                response
                for response in reversed(agent_responses)
                if response.created_at <= answer.received_at
            ),
            None,
        )
        if prior is None:
            continue
        if any(
            prior.created_at < message.received_at < answer.received_at
            for message in accepted_messages
            if message.id != answer.id
        ):
            continue

        proposals = (
            ("weight_unit", _WEIGHT_UNIT_PROPOSAL.search(prior.redacted_text)),
            ("drawing_unit", _DRAWING_UNIT_PROPOSAL.search(prior.redacted_text)),
        )
        for field, match in proposals:
            if match is None:
                continue
            confirmation = DrawingCustomerConfirmation(
                field=field,
                value=match.group(1).casefold(),
                source_message_id=answer.id,
                response_id=prior.id,
            )
            latest_by_field[field] = confirmation

    return tuple(
        latest_by_field[field]
        for field in ("weight_unit", "drawing_unit")
        if field in latest_by_field
    )


def _owner_confirmed_fact(
    *,
    kind: str,
    value: str,
    confidence: float | None,
    candidate: DrawingReviewCandidateSnapshot | None,
    decision: DrawingReviewDecision,
    subject_ref: str | None,
    subject_label: str | None,
) -> DrawingFactSnapshot:
    evidence = candidate.evidence[0] if candidate and candidate.evidence else None
    return DrawingFactSnapshot(
        kind=kind,
        value=value,
        confidence=confidence if confidence is not None else 1.0,
        evidence_ref=(
            evidence.ref
            if evidence is not None
            else f"drawing-review-decision:{decision.id}"
        ),
        requires_owner_confirmation=False,
        evidence=evidence,
        subject_ref=subject_ref,
        subject_label=subject_label,
    )


def _review_item_covers_fact(
    item: DrawingReviewItemSnapshot,
    fact: DrawingFactSnapshot,
) -> bool:
    if item.affected_field != fact.kind:
        return False
    if not item.candidates or fact.evidence_ref in item.evidence_refs:
        return True
    try:
        kind = DrawingFactKind(fact.kind)
    except ValueError:
        canonical_fact = _canonical_value(fact.value)
        return any(
            _canonical_value(candidate.value) == canonical_fact
            for candidate in item.candidates
        )
    canonical_fact = canonical_fact_value(kind, fact.value)
    return any(
        canonical_fact_value(kind, candidate.value) == canonical_fact
        for candidate in item.candidates
    )


def drawing_analysis_requires_owner_review(
    analysis: DrawingAnalysisSnapshot,
    effective_reviews: Sequence[EffectiveDrawingReview],
) -> bool:
    """Return the current review state without mutating the immutable snapshot."""

    review_items = drawing_review_items(analysis)
    review_ids = {item.id for item in review_items}
    matching = tuple(
        item for item in effective_reviews if item.review_item_id in review_ids
    )
    if any(
        item.affects_quote and item.state is not DrawingReviewState.RESOLVED
        for item in matching
    ):
        return True
    if not review_items:
        return analysis.requires_owner_review

    represented_codes = {item.code for item in review_items}
    return any(
        not any(
            code == represented or code.startswith(f"{represented}:")
            for represented in represented_codes
        )
        and not code.startswith("drawing_technical_status_")
        for code in analysis.blocker_codes
    )


def _effective_state(
    decision: DrawingReviewDecision | None,
) -> DrawingReviewState:
    if decision is None:
        return DrawingReviewState.OPEN
    if decision.action is DrawingReviewDecisionAction.UNABLE_TO_DETERMINE:
        return DrawingReviewState.UNABLE_TO_DETERMINE
    return DrawingReviewState.RESOLVED


def _affects_quote(item: DrawingReviewItemSnapshot) -> bool:
    if item.code in _CUSTOMER_OR_SYSTEM_REVIEW_CODES:
        return False
    return drawing_field_affects_quote(
        item.affected_field,
        severity=item.severity,
    )


def _automatically_resolves_candidates(
    item: DrawingReviewItemSnapshot,
) -> bool:
    if (
        item.code != "drawing_fact_scope_uncertain"
        or item.relation != "scope_uncertain"
        or not item.candidates
        or any(
            candidate.confidence is None
            or candidate.confidence < _AUTO_RESOLVE_MIN_CONFIDENCE
            for candidate in item.candidates
        )
    ):
        return False
    if item.affected_field == "general_tolerance":
        return len(item.candidates) == 1
    return (
        item.affected_field in _AUTO_RESOLVE_CANDIDATE_FIELDS
        and drawing_review_resolution_mode(item) == "accept_candidates"
    )


def drawing_field_affects_quote(
    affected_field: str | None,
    *,
    severity: str = "warning",
) -> bool:
    """Single whitelist used by snapshot creation, owner UI, and quote gates."""

    if affected_field == DrawingFactKind.UNRESOLVED_ANNOTATION.value:
        return False
    return (
        severity.casefold() == "blocker"
        or affected_field in _QUOTE_AFFECTING_FIELDS
    )


_BULK_ACCEPT_FIELDS = frozenset(
    {
        "thread",
        "dimensional_tolerance",
        "geometric_tolerance",
        "surface_treatment",
    }
)


def drawing_review_resolution_mode(item: DrawingReviewItemSnapshot) -> str:
    if item.resolution_mode is not None:
        return item.resolution_mode
    relation = item.relation or (
        "true_conflict"
        if item.code == "drawing_fact_conflict"
        else "scope_uncertain"
        if item.code == "drawing_fact_scope_uncertain"
        else None
    )
    if (
        relation == "scope_uncertain"
        and len(item.candidates) > 1
        and item.affected_field in _BULK_ACCEPT_FIELDS
    ):
        return "accept_candidates"
    if len(item.candidates) > 1:
        return "choose_one"
    if len(item.candidates) == 1:
        return "confirm_candidate"
    return "manual_only"


def drawing_review_accepts_candidates(item: DrawingReviewItemSnapshot) -> bool:
    relation = item.relation or (
        "true_conflict"
        if item.code == "drawing_fact_conflict"
        else "scope_uncertain"
        if item.code == "drawing_fact_scope_uncertain"
        else None
    )
    return (
        relation == "scope_uncertain"
        and drawing_review_resolution_mode(item) == "accept_candidates"
        and len(item.candidates) > 1
        and item.affected_field in _BULK_ACCEPT_FIELDS
    )


def _canonical_bulk_candidate_value(
    affected_field: str | None,
    value: str,
) -> str | None:
    try:
        kind = DrawingFactKind(affected_field or "")
    except ValueError:
        return None
    return canonical_fact_value(kind, value)


def _bulk_candidate_values_match(
    affected_field: str | None,
    left: str,
    right: str,
) -> bool:
    canonical_left = _canonical_bulk_candidate_value(affected_field, left)
    canonical_right = _canonical_bulk_candidate_value(affected_field, right)
    return (
        canonical_left is not None
        and canonical_right is not None
        and canonical_left == canonical_right
    )


def _legacy_fact_is_covered(
    fact: DrawingFactSnapshot,
    items: Sequence[DrawingReviewItemSnapshot],
) -> bool:
    value_key = _canonical_value(fact.value)
    return any(
        item.affected_field == fact.kind
        and (
            not item.candidates
            or fact.evidence_ref in item.evidence_refs
            or any(
                _canonical_value(candidate.value) == value_key
                for candidate in item.candidates
            )
        )
        for item in items
    )


def _blocker_code_is_covered(code: str, represented_codes: set[str]) -> bool:
    return any(
        code == represented or code.startswith(f"{represented}:")
        for represented in represented_codes
    )


def _analysis_blocker_review(
    analysis: DrawingAnalysisSnapshot,
    code: str,
) -> DrawingReviewItemSnapshot:
    return DrawingReviewItemSnapshot(
        id=_legacy_id(
            "drawing-review-item",
            analysis.attachment_sha256,
            "analysis-blocker",
            code,
        ),
        review_type=DrawingReviewType.UNSUPPORTED,
        code=code,
        severity="blocker",
        affected_field="drawing_analysis",
        reason_codes=("analysis_blocker_without_candidate",),
    )


def _legacy_id(namespace: str, *parts: str) -> str:
    digest = sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:32]
    return f"{namespace}:legacy-{digest}"


def _canonical_value(value: str) -> str:
    return " ".join(value.casefold().split())


def _canonical_digest(value: object) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return sha256(payload.encode("utf-8")).hexdigest()
