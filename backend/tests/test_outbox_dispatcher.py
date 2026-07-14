from __future__ import annotations

import unittest
from datetime import UTC, datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from factory_rfq.application.outbox_dispatcher import OutboxDispatcher
from factory_rfq.persistence import Base, SqlAlchemyPersistence


class RecordingPublisher:
    def __init__(self) -> None:
        self.published: list[tuple[str, str, dict[str, object]]] = []

    def publish(self, *, message_id: str, topic: str, payload: dict[str, object]) -> None:
        self.published.append((message_id, topic, payload))


class FailingPublisher:
    def publish(self, *, message_id: str, topic: str, payload: dict[str, object]) -> None:
        raise RuntimeError("channel unavailable")


class OutboxDispatcherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine("sqlite+pysqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        sessions = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.persistence = SqlAlchemyPersistence(sessions)
        self.now = datetime(2026, 7, 13, 10, 0, tzinfo=UTC)
        with self.persistence.transaction():
            self.persistence.enqueue_outbox(
                message_id="message-001",
                topic="quote.delivery.requested",
                payload={"inquiry_id": "inquiry-001", "quote_version": 1},
                occurred_at=self.now,
            )

    def tearDown(self) -> None:
        self.engine.dispose()

    def test_successful_message_is_published_once_and_marked_complete(self) -> None:
        publisher = RecordingPublisher()
        dispatcher = OutboxDispatcher(
            persistence=self.persistence,
            publisher=publisher,
            clock=lambda: self.now,
        )

        first = dispatcher.dispatch_batch(limit=10)
        second = dispatcher.dispatch_batch(limit=10)

        self.assertEqual(first.published, 1)
        self.assertEqual(second.published, 0)
        self.assertEqual(
            publisher.published,
            [
                (
                    "message-001",
                    "quote.delivery.requested",
                    {"inquiry_id": "inquiry-001", "quote_version": 1},
                )
            ],
        )

    def test_failed_publish_remains_pending_for_a_later_retry(self) -> None:
        failing = OutboxDispatcher(
            persistence=self.persistence,
            publisher=FailingPublisher(),
            clock=lambda: self.now,
        )
        with self.assertRaisesRegex(RuntimeError, "channel unavailable"):
            failing.dispatch_batch(limit=10)

        publisher = RecordingPublisher()
        recovered = OutboxDispatcher(
            persistence=self.persistence,
            publisher=publisher,
            clock=lambda: self.now,
        )

        self.assertEqual(recovered.dispatch_batch(limit=10).published, 1)
        self.assertEqual(len(publisher.published), 1)


if __name__ == "__main__":
    unittest.main()
