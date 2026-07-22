from __future__ import annotations

from dataclasses import fields, is_dataclass
from datetime import datetime
from enum import Enum
from typing import Any

from factory_rfq.domain.model import (
    ActorRole,
    Applied,
    ArchivedAttachmentRef,
    AuditEvent,
    CommandError,
    CustomerAcceptance,
    FormalQuote,
    InquiryStatus,
    InquiryView,
    OperatingMode,
    ProductionRelease,
    QuoteDraft,
    QuoteMode,
    Rejected,
    RequirementSet,
    ReviewDecision,
    ReviewKind,
    ReviewRecord,
    RiskAssessment,
    RiskLevel,
)
from factory_rfq.domain.process import ProductionReleaseRevocation


def encode_command(command: object) -> dict[str, Any]:
    value = _json_value(command)
    if not isinstance(value, dict):
        raise TypeError("Inquiry commands must encode to a JSON object.")
    return value


def encode_result(result: Applied | Rejected) -> dict[str, Any]:
    if isinstance(result, Applied):
        return {"kind": "applied", "inquiry": _json_value(result.inquiry)}
    return {
        "kind": "rejected",
        "error": {"code": result.error.code, "message": result.error.message},
        "inquiry": None if result.inquiry is None else _json_value(result.inquiry),
    }


def decode_result(payload: dict[str, Any]) -> Applied | Rejected:
    kind = payload.get("kind")
    if kind == "applied":
        return Applied(_view_from_dict(_object(payload, "inquiry")))
    if kind == "rejected":
        error = _object(payload, "error")
        inquiry_payload = payload.get("inquiry")
        return Rejected(
            CommandError(code=str(error["code"]), message=str(error["message"])),
            None
            if inquiry_payload is None
            else _view_from_dict(_expect_dict(inquiry_payload, "inquiry")),
        )
    raise ValueError("Persisted command result has an unknown kind.")


def _json_value(value: object) -> Any:
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _json_value(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, tuple | list):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    raise TypeError(f"Unsupported persisted value: {type(value).__name__}")


def _quote_from_dict(data: dict[str, Any]) -> QuoteDraft:
    return QuoteDraft(
        id=str(data["id"]),
        version=int(data["version"]),
        total_minor=int(data["total_minor"]),
        currency=str(data["currency"]),
        mode=QuoteMode(data["mode"]),
        pricing_rule_version=str(data["pricing_rule_version"]),
        based_on_inquiry_version=int(data["based_on_inquiry_version"]),
        created_at=datetime.fromisoformat(str(data["created_at"])),
        note=str(data.get("note", "")),
    )


def _view_from_dict(data: dict[str, Any]) -> InquiryView:
    requirements_data = _optional_object(data.get("requirements"), "requirements")
    risk_data = _optional_object(data.get("risk_assessment"), "risk_assessment")
    quote_data = _optional_object(data.get("quote_draft"), "quote_draft")
    formal_data = _optional_object(data.get("formal_quote"), "formal_quote")
    acceptance_data = _optional_object(data.get("customer_acceptance"), "customer_acceptance")
    release_data = _optional_object(data.get("production_release"), "production_release")
    return InquiryView(
        id=str(data["id"]),
        customer_ref=str(data["customer_ref"]),
        source_ref=str(data["source_ref"]),
        initial_message=str(data["initial_message"]),
        status=InquiryStatus(data["status"]),
        version=int(data["version"]),
        created_at=datetime.fromisoformat(str(data["created_at"])),
        updated_at=datetime.fromisoformat(str(data["updated_at"])),
        operating_mode=OperatingMode(data.get("operating_mode", OperatingMode.LIVE.value)),
        attachments=tuple(
            ArchivedAttachmentRef(**_expect_dict(item, "attachment"))
            for item in _expect_list(data.get("attachments"), "attachments")
        ),
        requirements=(None if requirements_data is None else RequirementSet(**requirements_data)),
        missing_fields=tuple(
            str(item) for item in _expect_list(data.get("missing_fields"), "missing_fields")
        ),
        risk_assessment=(
            None
            if risk_data is None
            else RiskAssessment(
                level=RiskLevel(risk_data["level"]),
                reasons=tuple(str(item) for item in risk_data["reasons"]),
                ruleset_version=str(risk_data["ruleset_version"]),
                inquiry_version=int(risk_data["inquiry_version"]),
                assessed_at=datetime.fromisoformat(str(risk_data["assessed_at"])),
            )
        ),
        quote_draft=None if quote_data is None else _quote_from_dict(quote_data),
        quote_history=tuple(
            _quote_from_dict(_expect_dict(item, "quote_history"))
            for item in _expect_list(data.get("quote_history"), "quote_history")
        ),
        formal_quote=(
            None
            if formal_data is None
            else FormalQuote(
                quote_draft=_quote_from_dict(_object(formal_data, "quote_draft")),
                approved_review_id=str(formal_data["approved_review_id"]),
                approved_at=datetime.fromisoformat(str(formal_data["approved_at"])),
            )
        ),
        formal_quote_version=_optional_int(data.get("formal_quote_version")),
        sent_quote_version=_optional_int(data.get("sent_quote_version")),
        sent_quote_delivery_ref=_optional_str(data.get("sent_quote_delivery_ref")),
        simulated_quote_version=_optional_int(data.get("simulated_quote_version")),
        simulated_quote_presentation_ref=_optional_str(
            data.get("simulated_quote_presentation_ref")
        ),
        customer_acceptance=(
            None
            if acceptance_data is None
            else CustomerAcceptance(
                quote_version=int(acceptance_data["quote_version"]),
                evidence_ref=str(acceptance_data["evidence_ref"]),
                recorded_by=str(acceptance_data["recorded_by"]),
                accepted_at=datetime.fromisoformat(str(acceptance_data["accepted_at"])),
            )
        ),
        production_release=(
            None
            if release_data is None
            else ProductionRelease(
                id=str(release_data["id"]),
                quote_version=int(release_data["quote_version"]),
                authorized_by=str(release_data["authorized_by"]),
                released_at=datetime.fromisoformat(str(release_data["released_at"])),
            )
        ),
        production_release_revocations=tuple(
            _release_revocation_from_dict(_expect_dict(item, "production_release_revocation"))
            for item in _expect_list(
                data.get("production_release_revocations", []),
                "production_release_revocations",
            )
        ),
        reviews=tuple(
            _review_from_dict(_expect_dict(item, "review"))
            for item in _expect_list(data.get("reviews"), "reviews")
        ),
        audit_events=tuple(
            _audit_from_dict(_expect_dict(item, "audit_event"))
            for item in _expect_list(data.get("audit_events"), "audit_events")
        ),
    )


def _review_from_dict(data: dict[str, Any]) -> ReviewRecord:
    return ReviewRecord(
        id=str(data["id"]),
        kind=ReviewKind(data["kind"]),
        decision=ReviewDecision(data["decision"]),
        quote_version=int(data["quote_version"]),
        reviewer_id=str(data["reviewer_id"]),
        note=str(data["note"]),
        decided_at=datetime.fromisoformat(str(data["decided_at"])),
    )


def _release_revocation_from_dict(data: dict[str, Any]) -> ProductionReleaseRevocation:
    return ProductionReleaseRevocation(
        id=str(data["id"]),
        inquiry_id=str(data["inquiry_id"]),
        production_release_id=str(data["production_release_id"]),
        quote_version=int(data["quote_version"]),
        revoked_by=str(data["revoked_by"]),
        reason_code=str(data["reason_code"]),
        evidence_ref=str(data["evidence_ref"]),
        revoked_at=datetime.fromisoformat(str(data["revoked_at"])),
    )


def _audit_from_dict(data: dict[str, Any]) -> AuditEvent:
    return AuditEvent(
        id=str(data["id"]),
        action=str(data["action"]),
        actor_id=str(data["actor_id"]),
        actor_role=ActorRole(data["actor_role"]),
        occurred_at=datetime.fromisoformat(str(data["occurred_at"])),
        inquiry_version=int(data["inquiry_version"]),
        outcome=str(data["outcome"]),
        error_code=_optional_str(data.get("error_code")),
    )


def _expect_dict(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"Persisted {name} must be an object.")
    return value


def _object(data: dict[str, Any], name: str) -> dict[str, Any]:
    return _expect_dict(data.get(name), name)


def _optional_object(value: object, name: str) -> dict[str, Any] | None:
    return None if value is None else _expect_dict(value, name)


def _expect_list(value: object, name: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"Persisted {name} must be an array.")
    return value


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, int | str | bytes | bytearray):
        return int(value)
    raise ValueError("Persisted optional integer has an invalid type.")


def _optional_str(value: object) -> str | None:
    return None if value is None else str(value)
