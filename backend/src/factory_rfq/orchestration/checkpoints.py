"""Lifecycle-managed LangGraph checkpointers for local and production runtimes."""

from __future__ import annotations

import sqlite3
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.sqlite import SqliteSaver


@dataclass(slots=True)
class CheckpointerHandle:
    saver: BaseCheckpointSaver[Any]
    _connection: sqlite3.Connection | None = None
    _postgres_context: AbstractContextManager[PostgresSaver] | None = None

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None
        if self._postgres_context is not None:
            self._postgres_context.__exit__(None, None, None)
            self._postgres_context = None


def open_checkpointer(url: str) -> CheckpointerHandle:
    """Open and initialize one supported durable checkpointer."""

    normalized = url.strip()
    if normalized.startswith("sqlite:///"):
        path = Path(normalized.removeprefix("sqlite:///"))
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path, check_same_thread=False)
        sqlite_saver = SqliteSaver(connection)
        sqlite_saver.setup()
        return CheckpointerHandle(saver=sqlite_saver, _connection=connection)
    if normalized.startswith(("postgresql://", "postgresql+psycopg://")):
        psycopg_url = normalized.replace("postgresql+psycopg://", "postgresql://", 1)
        context = cast(
            AbstractContextManager[PostgresSaver],
            PostgresSaver.from_conn_string(psycopg_url),
        )
        postgres_saver = context.__enter__()
        try:
            postgres_saver.setup()
        except Exception:
            context.__exit__(None, None, None)
            raise
        return CheckpointerHandle(
            saver=postgres_saver,
            _postgres_context=context,
        )
    raise ValueError("LangGraph checkpoint URL must use sqlite:/// or postgresql://")
