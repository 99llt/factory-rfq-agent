from __future__ import annotations

import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from factory_rfq.trial.contracts import StoredTrialEvent
from factory_rfq.trial.jsonl import JsonlTrialEventStore, TrialEventLogCorrupted

NOW = datetime(2026, 7, 26, 8, 0, tzinfo=UTC)


def _event(kind: str, offset: int = 0) -> StoredTrialEvent:
    return StoredTrialEvent(
        kind=kind,
        occurred_at=datetime.fromtimestamp(NOW.timestamp() + offset, UTC),
        payload_json=f'{{"seq":{offset}}}',
    )


class JsonlTrialEventStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "events.jsonl"
        self.store = JsonlTrialEventStore(self.path)

    def test_incremental_reads_match_full_reads_after_appends(self) -> None:
        self.store.append((_event("a", 1), _event("b", 2)))
        first = self.store.read_all()
        self.store.append((_event("c", 3),))
        second = self.store.read_all()
        self.assertEqual(len(first), 2)
        self.assertEqual(len(second), 3)
        self.assertEqual([event.kind for event in second], ["a", "b", "c"])
        fresh = JsonlTrialEventStore(self.path)
        self.assertEqual(fresh.read_all(), second)

    def test_revision_appends_see_the_same_incremental_state(self) -> None:
        self.store.append((_event("a", 1),))
        self.assertTrue(
            self.store.append_if_revision((_event("b", 2),), expected_revision=1)
        )
        self.assertTrue(
            self.store.append_if_revision((_event("c", 3),), expected_revision=2)
        )
        self.assertEqual(len(self.store.read_all()), 3)
        fresh = JsonlTrialEventStore(self.path)
        self.assertEqual(len(fresh.read_all()), 3)

    def test_external_truncate_forces_a_full_reload(self) -> None:
        self.store.append((_event("a", 1), _event("b", 2), _event("c", 3)))
        self.assertEqual(len(self.store.read_all()), 3)
        replacement = JsonlTrialEventStore(self.path.with_name("replacement.jsonl"))
        replacement.append((_event("x", 9),))
        self.path.write_text(self.path.with_name("replacement.jsonl").read_text())
        events = self.store.read_all()
        self.assertEqual([event.kind for event in events], ["x"])

    def test_appends_from_another_instance_become_visible(self) -> None:
        other = JsonlTrialEventStore(self.path)
        self.store.append((_event("a", 1),))
        self.assertEqual(len(other.read_all()), 1)
        other.append((_event("b", 2),))
        self.assertEqual(len(self.store.read_all()), 2)

    def test_corrupted_new_line_still_raises(self) -> None:
        self.store.append((_event("a", 1),))
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write("not-json\n")
        with self.assertRaises(TrialEventLogCorrupted):
            self.store.read_all()


if __name__ == "__main__":
    unittest.main()
