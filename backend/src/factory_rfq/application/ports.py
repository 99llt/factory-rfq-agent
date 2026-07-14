from __future__ import annotations

from typing import Protocol

from factory_rfq.domain.model import Inquiry


class RepositoryVersionConflict(RuntimeError):
    pass


class CommandIdConflict(RuntimeError):
    pass


class InquiryRepository(Protocol):
    def add(self, inquiry: Inquiry) -> None: ...

    def get(self, inquiry_id: str) -> Inquiry | None: ...

    def save(self, inquiry: Inquiry, *, expected_version: int) -> None: ...

    def find_by_source_ref(self, source_ref: str) -> Inquiry | None: ...
