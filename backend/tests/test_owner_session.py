from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta

from factory_rfq.domain.model import Actor, ActorRole
from factory_rfq.security import AuthenticationError, OwnerSessionManager


class OwnerSessionManagerTests(unittest.TestCase):
    def test_single_owner_password_creates_a_short_lived_owner_session(self) -> None:
        now = datetime(2026, 7, 14, 10, 0, tzinfo=UTC)
        sessions = OwnerSessionManager(
            owner_id="owner-001",
            password="correct horse battery staple",
            signing_key="a-long-local-signing-key-for-tests",
            clock=lambda: now,
            lifetime=timedelta(hours=8),
        )

        token = sessions.create("correct horse battery staple")

        self.assertEqual(
            sessions.authenticate(token),
            Actor(id="owner-001", role=ActorRole.OWNER),
        )
        self.assertNotIn("correct horse battery staple", token)

    def test_wrong_password_and_expired_session_fail_closed(self) -> None:
        current = [datetime(2026, 7, 14, 10, 0, tzinfo=UTC)]
        sessions = OwnerSessionManager(
            owner_id="owner-001",
            password="owner-password",
            signing_key="a-long-local-signing-key-for-tests",
            clock=lambda: current[0],
            lifetime=timedelta(minutes=30),
        )

        with self.assertRaises(AuthenticationError):
            sessions.create("wrong-password")

        token = sessions.create("owner-password")
        current[0] += timedelta(minutes=31)
        with self.assertRaises(AuthenticationError):
            sessions.authenticate(token)


if __name__ == "__main__":
    unittest.main()
