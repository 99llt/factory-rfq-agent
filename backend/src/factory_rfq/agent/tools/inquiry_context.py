from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from factory_rfq.agent.contracts import InquiryContext
from factory_rfq.domain.model import InquiryView


class InquiryViewReader(Protocol):
    def get(self, inquiry_id: str) -> InquiryView: ...


@dataclass(frozen=True, slots=True)
class InquiryViewContextTool:
    """Maps the authoritative internal view to the minimal context exposed to skills."""

    reader: InquiryViewReader

    def load(self, inquiry_id: str) -> InquiryContext:
        inquiry = self.reader.get(inquiry_id)
        assessment = inquiry.risk_assessment
        return InquiryContext(
            inquiry_id=inquiry.id,
            inquiry_version=inquiry.version,
            missing_fields=inquiry.missing_fields,
            manual_reason_codes=() if assessment is None else assessment.reasons,
        )
