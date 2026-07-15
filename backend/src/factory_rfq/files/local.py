"""Filesystem object store used only by the single-machine internal trial."""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
from typing import BinaryIO
from uuid import uuid4

from .ports import ReadableStream


class LocalObjectStore:
    """Stores opaque archive keys below one fixed root with atomic local writes."""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()

    def put_stream(self, key: str, stream: ReadableStream, *, media_type: str) -> None:
        del media_type
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
        try:
            with temporary.open("xb") as destination:
                while chunk := stream.read(1024 * 1024):
                    destination.write(chunk)
            if target.exists():
                raise FileExistsError(key)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)

    def open_read(self, key: str) -> BinaryIO:
        return self._path(key).open("rb")

    def move(self, source_key: str, destination_key: str) -> None:
        source = self._path(source_key)
        destination = self._path(destination_key)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            raise FileExistsError(destination_key)
        os.replace(source, destination)

    def _path(self, key: str) -> Path:
        normalized = PurePosixPath(key)
        if (
            not key.strip()
            or normalized.is_absolute()
            or any(part in {"", ".", ".."} for part in normalized.parts)
            or "\\" in key
        ):
            raise ValueError("Local object keys must be normalized relative paths.")
        candidate = self._root.joinpath(*normalized.parts).resolve()
        if not candidate.is_relative_to(self._root):
            raise ValueError("Local object key escapes the configured archive root.")
        return candidate
