from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import sessionmaker

from factory_rfq.domain.model import Actor, ActorRole, ArchivedAttachmentRef
from factory_rfq.files import ArchiveResult, ArchiveStatus, AttachmentForbidden
from factory_rfq.persistence import SqlAlchemyAttachmentRegistry


class AttachmentRegistryPersistenceTests(unittest.TestCase):
    def test_registered_receipt_is_shared_across_registry_instances_and_is_immutable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "registry.db"
            database_url = f"sqlite+pysqlite:///{database.as_posix()}"
            self._upgrade_database(database_url)
            engine = create_engine(database_url)
            sessions = sessionmaker(bind=engine, expire_on_commit=False)
            now = datetime(2026, 7, 13, 10, 0, tzinfo=UTC)
            first = SqlAlchemyAttachmentRegistry(sessions, clock=lambda: now)
            second = SqlAlchemyAttachmentRegistry(sessions, clock=lambda: now)
            try:
                first.register(
                    ArchiveResult(
                        id="attachment-persisted",
                        filename="part.step",
                        media_type="application/step",
                        size_bytes=5,
                        sha256=("2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"),
                        storage_key="accepted/attachment-persisted",
                        status=ArchiveStatus.ACCEPTED,
                    ),
                    uploaded_by=Actor("customer-001", ActorRole.CUSTOMER),
                    customer_ref="customer-001",
                )

                expected = (
                    ArchivedAttachmentRef(
                        id="attachment-persisted",
                        filename="part.step",
                        media_type="application/step",
                        size_bytes=5,
                        sha256=("2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"),
                        storage_key="accepted/attachment-persisted",
                    ),
                )
                for role in (ActorRole.STAFF, ActorRole.OWNER, ActorRole.SYSTEM):
                    with self.subTest(role=role):
                        resolved = second.resolve_accepted(
                            ("attachment-persisted",),
                            actor=Actor(f"{role.value}-001", role),
                            customer_ref="customer-001",
                        )
                        self.assertEqual(resolved, expected)
                with engine.begin() as connection, self.assertRaises(DatabaseError):
                    connection.execute(
                        text(
                            "UPDATE archived_attachments "
                            "SET filename = 'forged.step' "
                            "WHERE id = 'attachment-persisted'"
                        )
                    )
            finally:
                engine.dispose()

    def test_0004_safely_upgrades_an_existing_0003_registry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "legacy-registry.db"
            database_url = f"sqlite+pysqlite:///{database.as_posix()}"
            config = self._alembic_config(database_url)
            command.upgrade(config, "0003_attachment_registry")
            engine = create_engine(database_url)
            insert = text(
                """
                INSERT INTO archived_attachments (
                    id, filename, media_type, size_bytes, sha256, storage_key,
                    status, rejection_reason, threat, uploaded_by_id,
                    uploaded_by_role, registered_at
                ) VALUES (
                    :id, :filename, 'application/step', 5, :sha256, :storage_key,
                    'accepted', NULL, NULL, :uploaded_by_id,
                    :uploaded_by_role, :registered_at
                )
                """
            )
            now = datetime(2026, 7, 13, 10, 0, tzinfo=UTC)
            sha256 = "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
            try:
                with engine.begin() as connection:
                    connection.execute(
                        insert,
                        [
                            {
                                "id": "legacy-customer",
                                "filename": "customer.step",
                                "sha256": sha256,
                                "storage_key": "accepted/legacy-customer",
                                "uploaded_by_id": "customer-001",
                                "uploaded_by_role": "customer",
                                "registered_at": now,
                            },
                            {
                                "id": "legacy-staff",
                                "filename": "staff.step",
                                "sha256": sha256,
                                "storage_key": "accepted/legacy-staff",
                                "uploaded_by_id": "staff-001",
                                "uploaded_by_role": "staff",
                                "registered_at": now,
                            },
                        ],
                    )
                command.upgrade(config, "head")

                with engine.connect() as connection:
                    rows = dict(
                        connection.execute(
                            text("SELECT id, customer_ref FROM archived_attachments ORDER BY id")
                        ).all()
                    )
                    head = connection.scalar(text("SELECT version_num FROM alembic_version"))
                self.assertEqual(head, "0004_attachment_customer_binding")
                self.assertEqual(rows["legacy-customer"], "customer-001")
                self.assertEqual(
                    rows["legacy-staff"],
                    "__legacy_unassigned__:legacy-staff",
                )

                sessions = sessionmaker(bind=engine, expire_on_commit=False)
                registry = SqlAlchemyAttachmentRegistry(sessions, clock=lambda: now)
                resolved = registry.resolve_accepted(
                    ("legacy-customer",),
                    actor=Actor("customer-001", ActorRole.CUSTOMER),
                    customer_ref="customer-001",
                )
                self.assertEqual(resolved[0].id, "legacy-customer")
                with self.assertRaises(AttachmentForbidden):
                    registry.resolve_accepted(
                        ("legacy-staff",),
                        actor=Actor("staff-001", ActorRole.STAFF),
                        customer_ref="customer-001",
                    )
                with engine.begin() as connection, self.assertRaises(DatabaseError):
                    connection.execute(
                        text(
                            "UPDATE archived_attachments "
                            "SET filename = 'forged.step' "
                            "WHERE id = 'legacy-customer'"
                        )
                    )
            finally:
                engine.dispose()

    @staticmethod
    def _upgrade_database(database_url: str) -> None:
        config = AttachmentRegistryPersistenceTests._alembic_config(database_url)
        command.upgrade(config, "head")

    @staticmethod
    def _alembic_config(database_url: str) -> Config:
        backend_dir = Path(__file__).resolve().parents[1]
        config = Config(str(backend_dir / "alembic.ini"))
        config.set_main_option("sqlalchemy.url", database_url)
        return config


if __name__ == "__main__":
    unittest.main()
