from __future__ import annotations

from datetime import datetime
from typing import Any

from factory_rfq.domain.model import (
    ActorRole,
    ArchivedAttachmentRef,
    AuditEvent,
    CustomerAcceptance,
    FormalQuote,
    Inquiry,
    InquiryStatus,
    OperatingMode,
    ProductionRelease,
    QuoteDraft,
    QuoteMode,
    RequirementSet,
    ReviewDecision,
    ReviewKind,
    ReviewRecord,
    RiskAssessment,
    RiskLevel,
)
from factory_rfq.domain.process import ProductionReleaseRevocation

from .models import AuditEventRecord


def _datetime(value: datetime) -> str:
    return value.isoformat()


def _quote_to_dict(quote: QuoteDraft) -> dict[str, Any]:
    return {
        "id": quote.id,
        "version": quote.version,
        "total_minor": quote.total_minor,
        "currency": quote.currency,
        "mode": quote.mode.value,
        "pricing_rule_version": quote.pricing_rule_version,
        "based_on_inquiry_version": quote.based_on_inquiry_version,
        "created_at": _datetime(quote.created_at),
        "note": quote.note,
    }


def _quote_from_dict(data: dict[str, Any]) -> QuoteDraft:
    return QuoteDraft(
        id=data["id"],
        version=data["version"],
        total_minor=data["total_minor"],
        currency=data["currency"],
        mode=QuoteMode(data["mode"]),
        pricing_rule_version=data["pricing_rule_version"],
        based_on_inquiry_version=data["based_on_inquiry_version"],
        created_at=datetime.fromisoformat(data["created_at"]),
        note=str(data.get("note", "")),
    )


_RETIRED_REQUIREMENT_FIELDS = frozenset(
    {
        "customer_clarifications",
        "inspection_requirement",
    }
)


def _requirements_from_dict(data: dict[str, Any]) -> RequirementSet:
    current_fields = RequirementSet.__dataclass_fields__.keys()
    unexpected_fields = set(data).difference(current_fields, _RETIRED_REQUIREMENT_FIELDS)
    if unexpected_fields:
        names = ", ".join(sorted(unexpected_fields))
        raise TypeError(f"Persisted requirements contain unknown fields: {names}")
    return RequirementSet(**{name: data[name] for name in current_fields if name in data})


def inquiry_to_snapshot(inquiry: Inquiry) -> dict[str, Any]:
    requirements = (
        None
        if inquiry.requirements is None
        else {
            "part_name_or_use": inquiry.requirements.part_name_or_use,
            "material": inquiry.requirements.material,
            "quantity": inquiry.requirements.quantity,
            "process": inquiry.requirements.process,
            "tolerance": inquiry.requirements.tolerance,
            "surface_treatment": inquiry.requirements.surface_treatment,
            "requested_delivery_date": inquiry.requirements.requested_delivery_date,
            "drawing_unit": inquiry.requirements.drawing_unit,
            "weight_unit": inquiry.requirements.weight_unit,
            "thread_spec": inquiry.requirements.thread_spec,
        }
    )
    risk = (
        None
        if inquiry.risk_assessment is None
        else {
            "level": inquiry.risk_assessment.level.value,
            "reasons": list(inquiry.risk_assessment.reasons),
            "ruleset_version": inquiry.risk_assessment.ruleset_version,
            "inquiry_version": inquiry.risk_assessment.inquiry_version,
            "assessed_at": _datetime(inquiry.risk_assessment.assessed_at),
        }
    )
    return {
        "id": inquiry.id,
        "customer_ref": inquiry.customer_ref,
        "source_ref": inquiry.source_ref,
        "initial_message": inquiry.initial_message,
        "status": inquiry.status.value,
        "version": inquiry.version,
        "created_at": _datetime(inquiry.created_at),
        "updated_at": _datetime(inquiry.updated_at),
        "operating_mode": inquiry.operating_mode.value,
        "attachments": [
            {
                "id": item.id,
                "filename": item.filename,
                "media_type": item.media_type,
                "size_bytes": item.size_bytes,
                "sha256": item.sha256,
                "storage_key": item.storage_key,
            }
            for item in inquiry.attachments
        ],
        "requirements": requirements,
        "missing_fields": list(inquiry.missing_fields),
        "risk_assessment": risk,
        "quote_draft": None if inquiry.quote_draft is None else _quote_to_dict(inquiry.quote_draft),
        "quote_history": [_quote_to_dict(item) for item in inquiry.quote_history],
        "formal_quote": (
            None
            if inquiry.formal_quote is None
            else {
                "quote_draft": _quote_to_dict(inquiry.formal_quote.quote_draft),
                "approved_review_id": inquiry.formal_quote.approved_review_id,
                "approved_at": _datetime(inquiry.formal_quote.approved_at),
            }
        ),
        "formal_quote_version": inquiry.formal_quote_version,
        "sent_quote_version": inquiry.sent_quote_version,
        "sent_quote_delivery_ref": inquiry.sent_quote_delivery_ref,
        "simulated_quote_version": inquiry.simulated_quote_version,
        "simulated_quote_presentation_ref": inquiry.simulated_quote_presentation_ref,
        "customer_acceptance": (
            None
            if inquiry.customer_acceptance is None
            else {
                "quote_version": inquiry.customer_acceptance.quote_version,
                "evidence_ref": inquiry.customer_acceptance.evidence_ref,
                "recorded_by": inquiry.customer_acceptance.recorded_by,
                "accepted_at": _datetime(inquiry.customer_acceptance.accepted_at),
            }
        ),
        "production_release": (
            None
            if inquiry.production_release is None
            else {
                "id": inquiry.production_release.id,
                "quote_version": inquiry.production_release.quote_version,
                "authorized_by": inquiry.production_release.authorized_by,
                "released_at": _datetime(inquiry.production_release.released_at),
            }
        ),
        "production_release_revocations": [
            {
                "id": item.id,
                "inquiry_id": item.inquiry_id,
                "production_release_id": item.production_release_id,
                "quote_version": item.quote_version,
                "revoked_by": item.revoked_by,
                "reason_code": item.reason_code,
                "evidence_ref": item.evidence_ref,
                "revoked_at": _datetime(item.revoked_at),
            }
            for item in inquiry.production_release_revocations
        ],
        "reviews": [
            {
                "id": item.id,
                "kind": item.kind.value,
                "decision": item.decision.value,
                "quote_version": item.quote_version,
                "reviewer_id": item.reviewer_id,
                "note": item.note,
                "decided_at": _datetime(item.decided_at),
            }
            for item in inquiry.reviews
        ],
    }


def inquiry_from_snapshot(data: dict[str, Any], audit_events: tuple[AuditEvent, ...]) -> Inquiry:
    requirements_data = data["requirements"]
    risk_data = data["risk_assessment"]
    formal_data = data["formal_quote"]
    acceptance_data = data["customer_acceptance"]
    release_data = data["production_release"]
    quote_data = data["quote_draft"]
    return Inquiry(
        id=data["id"],
        customer_ref=data["customer_ref"],
        source_ref=data["source_ref"],
        initial_message=data["initial_message"],
        status=InquiryStatus(data["status"]),
        version=data["version"],
        created_at=datetime.fromisoformat(data["created_at"]),
        updated_at=datetime.fromisoformat(data["updated_at"]),
        operating_mode=OperatingMode(data.get("operating_mode", OperatingMode.LIVE.value)),
        attachments=tuple(ArchivedAttachmentRef(**item) for item in data["attachments"]),
        requirements=(
            None if requirements_data is None else _requirements_from_dict(requirements_data)
        ),
        missing_fields=tuple(data["missing_fields"]),
        risk_assessment=(
            None
            if risk_data is None
            else RiskAssessment(
                level=RiskLevel(risk_data["level"]),
                reasons=tuple(risk_data["reasons"]),
                ruleset_version=risk_data["ruleset_version"],
                inquiry_version=risk_data["inquiry_version"],
                assessed_at=datetime.fromisoformat(risk_data["assessed_at"]),
            )
        ),
        quote_draft=None if quote_data is None else _quote_from_dict(quote_data),
        quote_history=[_quote_from_dict(item) for item in data["quote_history"]],
        formal_quote=(
            None
            if formal_data is None
            else FormalQuote(
                quote_draft=_quote_from_dict(formal_data["quote_draft"]),
                approved_review_id=formal_data["approved_review_id"],
                approved_at=datetime.fromisoformat(formal_data["approved_at"]),
            )
        ),
        formal_quote_version=data["formal_quote_version"],
        sent_quote_version=data["sent_quote_version"],
        sent_quote_delivery_ref=data["sent_quote_delivery_ref"],
        simulated_quote_version=data.get("simulated_quote_version"),
        simulated_quote_presentation_ref=data.get("simulated_quote_presentation_ref"),
        customer_acceptance=(
            None
            if acceptance_data is None
            else CustomerAcceptance(
                quote_version=acceptance_data["quote_version"],
                evidence_ref=acceptance_data["evidence_ref"],
                recorded_by=acceptance_data["recorded_by"],
                accepted_at=datetime.fromisoformat(acceptance_data["accepted_at"]),
            )
        ),
        production_release=(
            None
            if release_data is None
            else ProductionRelease(
                id=release_data["id"],
                quote_version=release_data["quote_version"],
                authorized_by=release_data["authorized_by"],
                released_at=datetime.fromisoformat(release_data["released_at"]),
            )
        ),
        production_release_revocations=[
            ProductionReleaseRevocation(
                id=item["id"],
                inquiry_id=item["inquiry_id"],
                production_release_id=item["production_release_id"],
                quote_version=item["quote_version"],
                revoked_by=item["revoked_by"],
                reason_code=item["reason_code"],
                evidence_ref=item["evidence_ref"],
                revoked_at=datetime.fromisoformat(item["revoked_at"]),
            )
            for item in data.get("production_release_revocations", [])
        ],
        reviews=[
            ReviewRecord(
                id=item["id"],
                kind=ReviewKind(item["kind"]),
                decision=ReviewDecision(item["decision"]),
                quote_version=item["quote_version"],
                reviewer_id=item["reviewer_id"],
                note=item["note"],
                decided_at=datetime.fromisoformat(item["decided_at"]),
            )
            for item in data["reviews"]
        ],
        audit_events=list(audit_events),
    )


def audit_from_record(record: AuditEventRecord) -> AuditEvent:
    return AuditEvent(
        id=record.event_id,
        action=record.action,
        actor_id=record.actor_id,
        actor_role=ActorRole(record.actor_role),
        occurred_at=record.occurred_at,
        inquiry_version=record.inquiry_version,
        outcome=record.outcome,
        error_code=record.error_code,
    )
