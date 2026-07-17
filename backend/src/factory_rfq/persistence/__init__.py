"""SQLAlchemy persistence Adapter for the authoritative inquiry Module."""

from factory_rfq.application.ports import CommandIdConflict

from .attachment_registry import SqlAlchemyAttachmentRegistry
from .drawing_repository import SqlAlchemyDrawingAnalysisRepository
from .knowledge_repository import SqlAlchemyKnowledgeRepository
from .models import Base
from .persistence import SqlAlchemyPersistence
from .process_records import ProcessSnapshot, ProcessVersionConflict
from .repositories import (
    AppendOnlyAuditViolation,
    CommandClaim,
    OutboxMessage,
    OutboxMessageConflict,
)
from .unit_of_work import SqlAlchemyUnitOfWork

__all__ = [
    "AppendOnlyAuditViolation",
    "Base",
    "CommandClaim",
    "CommandIdConflict",
    "OutboxMessage",
    "OutboxMessageConflict",
    "ProcessSnapshot",
    "ProcessVersionConflict",
    "SqlAlchemyPersistence",
    "SqlAlchemyAttachmentRegistry",
    "SqlAlchemyDrawingAnalysisRepository",
    "SqlAlchemyKnowledgeRepository",
    "SqlAlchemyUnitOfWork",
]
