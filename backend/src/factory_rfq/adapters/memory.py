from __future__ import annotations

from copy import deepcopy
from threading import RLock

from factory_rfq.application.ports import RepositoryVersionConflict
from factory_rfq.domain.model import Inquiry


class InMemoryInquiryRepository:
    def __init__(self) -> None:
        self._inquiries: dict[str, Inquiry] = {}
        self._lock = RLock()

    def add(self, inquiry: Inquiry) -> None:
        with self._lock:
            if self.find_by_source_ref(inquiry.source_ref) is not None:
                raise ValueError(f"Duplicate source_ref: {inquiry.source_ref}")
            self._inquiries[inquiry.id] = deepcopy(inquiry)

    def get(self, inquiry_id: str) -> Inquiry | None:
        with self._lock:
            inquiry = self._inquiries.get(inquiry_id)
            return deepcopy(inquiry) if inquiry is not None else None

    def save(self, inquiry: Inquiry, *, expected_version: int) -> None:
        with self._lock:
            stored = self._inquiries.get(inquiry.id)
            if stored is None:
                raise KeyError(inquiry.id)
            if stored.version != expected_version:
                raise RepositoryVersionConflict(
                    f"Expected version {expected_version}, found {stored.version}."
                )
            self._inquiries[inquiry.id] = deepcopy(inquiry)

    def find_by_source_ref(self, source_ref: str) -> Inquiry | None:
        with self._lock:
            for inquiry in self._inquiries.values():
                if inquiry.source_ref == source_ref:
                    return deepcopy(inquiry)
            return None
