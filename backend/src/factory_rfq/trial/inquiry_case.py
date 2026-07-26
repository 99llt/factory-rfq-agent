"""Versioned, bounded inquiry state shared by asynchronous Agent work.

The snapshot joins customer observations, owner decisions and the active drawing
revision without copying raw files or OCR text.  It is a read model: authority
remains in the append-only trial workspace and the inquiry aggregate.
"""

from __future__ import annotations

import json
import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from hashlib import sha256

from factory_rfq.domain.model import InquiryView

from .contracts import ConversationView, DrawingAnalysisSnapshot, DrawingPackageSnapshot
from .drawing_review_policy import drawing_review_items, resolve_drawing_reviews


class InquiryFieldSource(StrEnum):
    CUSTOMER = "customer"
    DRAWING = "drawing"
    OWNER = "owner"
    SYSTEM = "system"


class InquiryFieldStatus(StrEnum):
    OBSERVED = "observed"
    CONFIRMED = "confirmed"
    UNCERTAIN = "uncertain"
    CONFLICT = "conflict"
    MISSING = "missing"


@dataclass(frozen=True, slots=True)
class InquiryFieldSnapshot:
    field: str
    value: str | None
    source: InquiryFieldSource
    status: InquiryFieldStatus
    evidence_refs: tuple[str, ...]
    updated_at: datetime
    observation_kind: str | None = None
    confidence: float | None = None
    subject_ref: str | None = None


@dataclass(frozen=True, slots=True)
class InquiryAttachmentSnapshot:
    filename: str
    media_type: str
    sha256: str


@dataclass(frozen=True, slots=True)
class InquiryCaseSnapshot:
    conversation_id: str
    inquiry_id: str | None
    latest_message_id: str
    latest_message_text: str
    fields: tuple[InquiryFieldSnapshot, ...]
    drawing_message_id: str | None
    analysis_revision_id: str | None
    drawing_analyses: tuple[DrawingAnalysisSnapshot, ...]
    decision_ids: tuple[str, ...]
    knowledge_version: str
    rule_version: str
    model_version: str
    input_fingerprint: str
    captured_at: datetime
    attachments: tuple[InquiryAttachmentSnapshot, ...] = ()
    open_quote_review_ids: tuple[str, ...] = ()
    inquiry_version: int | None = None
    inquiry_input_fingerprint: str | None = None
    analysis_context_fingerprint: str | None = None
    drawing_analysis_version: int | None = None

    def __post_init__(self) -> None:
        if len(self.input_fingerprint) != 64 or any(
            char not in "0123456789abcdef" for char in self.input_fingerprint
        ):
            raise ValueError("inquiry case fingerprint must be lowercase sha256")
        if self.inquiry_version is not None and self.inquiry_version < 0:
            raise ValueError("inquiry version must not be negative")
        if self.inquiry_input_fingerprint is not None and (
            len(self.inquiry_input_fingerprint) != 64
            or any(
                char not in "0123456789abcdef"
                for char in self.inquiry_input_fingerprint
            )
        ):
            raise ValueError("inquiry input fingerprint must be lowercase sha256")
        if self.analysis_context_fingerprint is not None and (
            len(self.analysis_context_fingerprint) != 64
            or any(
                char not in "0123456789abcdef"
                for char in self.analysis_context_fingerprint
            )
        ):
            raise ValueError("analysis context fingerprint must be lowercase sha256")
        if self.drawing_analysis_version is not None and self.drawing_analysis_version < 1:
            raise ValueError("drawing analysis version must be positive")


def is_authoritative_inquiry_requirement(field: InquiryFieldSnapshot) -> bool:
    """Return whether a field is the current Inquiry aggregate requirement.

    Owner drawing decisions and confirmed chat candidates remain valuable facts,
    but only the versioned ``inquiry:...:requirements:v...`` evidence marker is
    emitted from the authoritative InquiryView merge below.
    """

    return (
        field.source is InquiryFieldSource.OWNER
        and field.status is InquiryFieldStatus.CONFIRMED
        and any(
            ref.startswith("inquiry:") and ":requirements:v" in ref
            for ref in field.evidence_refs
        )
    )


_DRAWING_FIELD_MAP = {
    "part_name": "part_name_or_use",
    "material": "material",
    "process": "process",
    "dimensional_tolerance": "tolerance",
    "geometric_tolerance": "tolerance",
    "surface_treatment": "surface_treatment",
}
_REQUIRED_FIELDS = (
    "part_name_or_use",
    "material",
    "quantity",
    "tolerance",
    "surface_treatment",
    "requested_delivery_date",
)


def build_inquiry_case_snapshot(
    *,
    conversation: ConversationView,
    drawing_package: DrawingPackageSnapshot | None,
    model_version: str,
    rule_version: str,
    knowledge_version: str,
    captured_at: datetime,
    through_message_id: str | None = None,
    inquiry_version: int | None = None,
    inquiry_input_fingerprint: str | None = None,
    authoritative_inquiry: InquiryView | None = None,
) -> InquiryCaseSnapshot:
    """Build one deterministic Agent input identity from already persisted facts."""

    accepted_messages = tuple(
        message for message in conversation.messages if message.accepted_for_processing
    )
    if not accepted_messages:
        raise ValueError("inquiry case requires an accepted customer message")
    if through_message_id is None:
        latest = accepted_messages[-1]
    else:
        boundary = next(
            (message for message in accepted_messages if message.id == through_message_id),
            None,
        )
        if boundary is None:
            raise ValueError("inquiry case boundary must be an accepted customer message")
        latest = boundary

    allowed_message_ids = {
        message.id
        for message in accepted_messages[: accepted_messages.index(latest) + 1]
    }
    fields: list[InquiryFieldSnapshot] = []
    for requirement in conversation.requirements:
        for entry in requirement.history:
            if entry.source_message_id not in allowed_message_ids:
                continue
            fields.append(
                InquiryFieldSnapshot(
                    field=requirement.field,
                    value=entry.value,
                    source=(
                        InquiryFieldSource.OWNER
                        if entry.confirmed
                        else InquiryFieldSource.CUSTOMER
                    ),
                    status=(
                        InquiryFieldStatus.CONFLICT
                        if requirement.has_conflict
                        else InquiryFieldStatus.CONFIRMED
                        if entry.confirmed
                        else InquiryFieldStatus.OBSERVED
                    ),
                    evidence_refs=tuple(
                        ref
                        for ref in (
                            f"message:{entry.source_message_id}",
                            entry.evidence_ref,
                        )
                        if ref is not None
                    ),
                    updated_at=entry.recorded_at,
                )
            )

    if drawing_package is not None and not drawing_package.pending:
        drawing_updated_at = (
            drawing_package.revision_history[-1].recorded_at
            if drawing_package.revision_history
            else captured_at
        )
        for analysis in drawing_package.analyses:
            for fact in analysis.facts:
                fields.append(
                    InquiryFieldSnapshot(
                        field=_quote_field_for_drawing_kind(fact.kind),
                        value=fact.value,
                        source=InquiryFieldSource.DRAWING,
                        status=(
                            InquiryFieldStatus.UNCERTAIN
                            if fact.requires_owner_confirmation
                            else InquiryFieldStatus.OBSERVED
                        ),
                        evidence_refs=(fact.evidence_ref,),
                        updated_at=drawing_updated_at,
                        observation_kind=fact.kind,
                        confidence=fact.confidence,
                        subject_ref=fact.subject_ref,
                    )
                )
        review_fields = {
            item.id: item.affected_field
            for analysis in drawing_package.analyses
            for item in drawing_review_items(analysis)
        }
        for analysis in drawing_package.analyses:
            for review in drawing_review_items(analysis):
                for candidate in review.candidates:
                    fields.append(
                        InquiryFieldSnapshot(
                            field=_quote_field_for_drawing_kind(
                                review.affected_field or review.code
                            ),
                            value=candidate.value,
                            source=InquiryFieldSource.DRAWING,
                            status=(
                                InquiryFieldStatus.CONFLICT
                                if review.review_type.value == "conflict"
                                else InquiryFieldStatus.UNCERTAIN
                            ),
                            evidence_refs=tuple(
                                evidence.ref for evidence in candidate.evidence
                            ),
                            updated_at=drawing_updated_at,
                            observation_kind=review.affected_field,
                            confidence=candidate.confidence,
                            subject_ref=candidate.subject_ref,
                        )
                    )
        for decision in drawing_package.decisions:
            affected_field = review_fields.get(decision.review_item_id)
            resolved_values = tuple(
                value
                for value in (
                    decision.resolved_value,
                    *(item.candidate_value for item in decision.accepted_candidates),
                )
                if value is not None
            )
            for value in resolved_values:
                fields.append(
                    InquiryFieldSnapshot(
                        field=_quote_field_for_drawing_kind(
                            affected_field or decision.review_item_id
                        ),
                        value=value,
                        source=InquiryFieldSource.OWNER,
                        status=InquiryFieldStatus.CONFIRMED,
                        evidence_refs=(f"drawing-review-decision:{decision.id}",),
                        updated_at=decision.decided_at,
                    )
                )
        messages_by_id = {
            message.id: message
            for message in conversation.messages
            if message.id in allowed_message_ids
        }
        for confirmation in drawing_package.customer_confirmations:
            source_message = messages_by_id.get(confirmation.source_message_id)
            if source_message is None:
                continue
            fields.append(
                InquiryFieldSnapshot(
                    field=confirmation.field,
                    value=confirmation.value,
                    source=InquiryFieldSource.CUSTOMER,
                    status=InquiryFieldStatus.CONFIRMED,
                    evidence_refs=(
                        f"message:{confirmation.source_message_id}",
                        f"response:{confirmation.response_id}",
                    ),
                    updated_at=source_message.received_at,
                )
            )

    if authoritative_inquiry is not None and authoritative_inquiry.requirements is not None:
        authoritative_values: dict[str, object | None] = {
            "part_name_or_use": authoritative_inquiry.requirements.part_name_or_use,
            "material": authoritative_inquiry.requirements.material,
            "quantity": authoritative_inquiry.requirements.quantity,
            "process": authoritative_inquiry.requirements.process,
            "tolerance": authoritative_inquiry.requirements.tolerance,
            "surface_treatment": (
                authoritative_inquiry.requirements.surface_treatment
            ),
            "requested_delivery_date": (
                authoritative_inquiry.requirements.requested_delivery_date
            ),
            "drawing_unit": authoritative_inquiry.requirements.drawing_unit,
            "weight_unit": authoritative_inquiry.requirements.weight_unit,
            "thread_spec": authoritative_inquiry.requirements.thread_spec,
        }
        for field_name, raw_value in authoritative_values.items():
            if raw_value is None:
                continue
            authoritative_value = str(raw_value)
            fields = [
                (
                    replace(field, status=InquiryFieldStatus.CONFLICT)
                    if field.field == field_name
                    and field.value is not None
                    and _is_drawing_derived(field)
                    and _normalized_field_value(field.value)
                    != _normalized_field_value(authoritative_value)
                    else field
                )
                for field in fields
                if not (
                    field.field == field_name
                    and field.source
                    in {InquiryFieldSource.CUSTOMER, InquiryFieldSource.OWNER}
                    and any(
                        ref.startswith("message:") for ref in field.evidence_refs
                    )
                )
            ]
            fields.append(
                InquiryFieldSnapshot(
                    field=field_name,
                    value=authoritative_value,
                    source=InquiryFieldSource.OWNER,
                    status=InquiryFieldStatus.CONFIRMED,
                    evidence_refs=(
                        f"inquiry:{authoritative_inquiry.id}:requirements:"
                        f"v{authoritative_inquiry.version}",
                    ),
                    updated_at=authoritative_inquiry.updated_at,
                )
            )

    known_fields = {
        field.field
        for field in fields
        if field.value is not None
        and field.status in {InquiryFieldStatus.OBSERVED, InquiryFieldStatus.CONFIRMED}
    }
    fields.extend(
        InquiryFieldSnapshot(
            field=field,
            value=None,
            source=InquiryFieldSource.SYSTEM,
            status=InquiryFieldStatus.MISSING,
            evidence_refs=(),
            updated_at=captured_at,
        )
        for field in _REQUIRED_FIELDS
        if field not in known_fields
    )
    normalized_fields = tuple(
        sorted(
            fields,
            key=lambda item: (
                item.field,
                item.source.value,
                item.status.value,
                item.value or "",
                item.evidence_refs,
            ),
        )
    )
    attachments = tuple(
        InquiryAttachmentSnapshot(
            filename=attachment.filename,
            media_type=attachment.media_type,
            sha256=attachment.sha256,
        )
        for message in accepted_messages[: accepted_messages.index(latest) + 1]
        for attachment in message.attachments
    )
    drawing_message_id = drawing_package.message_id if drawing_package is not None else None
    analysis_revision_id = (
        drawing_package.analysis_revision_id if drawing_package is not None else None
    )
    drawing_analysis_version = (
        next(
            (
                revision.version
                for revision in drawing_package.revision_history
                if revision.id == analysis_revision_id
            ),
            None,
        )
        if drawing_package is not None and analysis_revision_id is not None
        else None
    )
    decision_ids = (
        tuple(decision.id for decision in drawing_package.decisions)
        if drawing_package is not None
        else ()
    )
    effective_reviews = (
        resolve_drawing_reviews(
            tuple(
                (drawing_package.message_id, analysis)
                for analysis in drawing_package.analyses
            ),
            drawing_package.decisions,
            drawing_package.customer_confirmations,
        )
        if drawing_package is not None
        else ()
    )
    open_quote_review_ids = tuple(
        review.review_item_id for review in effective_reviews if review.blocks_quote
    )
    fingerprint_payload = {
        "latest_message_id": latest.id,
        "latest_message_text": latest.redacted_text,
        "drawing_message_id": drawing_message_id,
        "analysis_revision_id": analysis_revision_id,
        "drawing_analysis_version": drawing_analysis_version,
        "decision_ids": decision_ids,
        "open_quote_review_ids": open_quote_review_ids,
        "knowledge_version": knowledge_version,
        "rule_version": rule_version,
        "model_version": model_version,
        "inquiry_version": inquiry_version,
        "inquiry_input_fingerprint": inquiry_input_fingerprint,
        "attachments": [
            {
                "filename": item.filename,
                "media_type": item.media_type,
                "sha256": item.sha256,
            }
            for item in attachments
        ],
        "fields": [
            {
                "field": item.field,
                "value": item.value,
                "source": item.source.value,
                "status": item.status.value,
                "evidence_refs": item.evidence_refs,
                "observation_kind": item.observation_kind,
                "confidence": item.confidence,
                "subject_ref": item.subject_ref,
            }
            for item in normalized_fields
        ],
    }
    fingerprint = sha256(
        json.dumps(
            fingerprint_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return InquiryCaseSnapshot(
        conversation_id=conversation.id,
        inquiry_id=conversation.inquiry_id,
        latest_message_id=latest.id,
        latest_message_text=latest.redacted_text,
        fields=normalized_fields,
        drawing_message_id=drawing_message_id,
        analysis_revision_id=analysis_revision_id,
        drawing_analyses=(
            drawing_package.analyses if drawing_package is not None else ()
        ),
        decision_ids=decision_ids,
        knowledge_version=knowledge_version,
        rule_version=rule_version,
        model_version=model_version,
        input_fingerprint=fingerprint,
        captured_at=captured_at,
        attachments=attachments,
        open_quote_review_ids=open_quote_review_ids,
        inquiry_version=inquiry_version,
        inquiry_input_fingerprint=inquiry_input_fingerprint,
        drawing_analysis_version=drawing_analysis_version,
    )


def _is_drawing_derived(field: InquiryFieldSnapshot) -> bool:
    return field.source is InquiryFieldSource.DRAWING or any(
        ref.startswith("drawing-review-decision:") for ref in field.evidence_refs
    )


def _quote_field_for_drawing_kind(kind: str) -> str:
    return _DRAWING_FIELD_MAP.get(kind, kind)


def _normalized_field_value(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def authoritative_inquiry_input_fingerprint(inquiry: InquiryView) -> str:
    """Identify only authoritative inputs that may change manufacturing/price.

    Workflow-only changes such as creating or approving a quote deliberately do
    not invalidate a manufacturing analysis. Requirement, missing-field, or
    attachment changes do.
    """

    requirements = inquiry.requirements
    payload = {
        "requirements": (
            None
            if requirements is None
            else {
                "part_name_or_use": requirements.part_name_or_use,
                "material": requirements.material,
                "quantity": requirements.quantity,
                "process": requirements.process,
                "tolerance": requirements.tolerance,
                "surface_treatment": requirements.surface_treatment,
                "requested_delivery_date": requirements.requested_delivery_date,
                "drawing_unit": requirements.drawing_unit,
                "weight_unit": requirements.weight_unit,
                "thread_spec": requirements.thread_spec,
            }
        ),
        "missing_fields": sorted(inquiry.missing_fields),
        "attachments": sorted(
            (
                attachment.id,
                attachment.filename,
                attachment.sha256,
            )
            for attachment in inquiry.attachments
        ),
    }
    return sha256(
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
