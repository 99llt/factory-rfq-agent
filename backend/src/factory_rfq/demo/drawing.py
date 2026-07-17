from __future__ import annotations

import importlib
import os
import shutil
from collections.abc import Callable
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from hmac import compare_digest
from io import BufferedReader, BytesIO
from pathlib import Path
from threading import RLock
from typing import Any, BinaryIO, Protocol
from uuid import uuid4

from factory_rfq.domain.model import ArchivedAttachmentRef
from factory_rfq.files import Scanner, ScannerUnavailable, ScanVerdict


class DemoUploadError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class DemoDrawingFact:
    kind: str
    value: str
    requirement_field: str | None
    confidence: float
    evidence_ref: str
    requires_owner_confirmation: bool = True


@dataclass(frozen=True, slots=True)
class DemoDrawingAnalysis:
    disposition: str
    facts: tuple[DemoDrawingFact, ...]
    blocker_codes: tuple[str, ...]
    warnings: tuple[str, ...]
    parser_version: str
    pages_processed: int

    @property
    def requires_owner_review(self) -> bool:
        return (
            self.disposition != "analyzed"
            or bool(self.blocker_codes)
            or any(fact.requires_owner_confirmation for fact in self.facts)
        )


@dataclass(slots=True)
class DemoAttachment:
    id: str
    session_id: str
    filename: str
    media_type: str
    size_bytes: int
    sha256: str
    storage_key: str
    stored_at: datetime
    analysis: DemoDrawingAnalysis | None = None
    authoritative_ref: ArchivedAttachmentRef | None = None


class DemoDrawingAnalyzer(Protocol):
    def analyze(self, attachment: DemoAttachment) -> DemoDrawingAnalysis: ...


_ALLOWED_DRAWING_EXTENSIONS = frozenset(
    {
        ".pdf",
        ".png",
        ".jpg",
        ".jpeg",
        ".bmp",
        ".tif",
        ".tiff",
        ".step",
        ".stp",
        ".igs",
        ".iges",
        ".dxf",
        ".dwg",
        ".stl",
    }
)


class DemoUploadStore:
    def __init__(
        self,
        *,
        root: Path,
        clock: Callable[[], datetime],
        scanner: Scanner,
        max_file_bytes: int = 20 * 1024 * 1024,
        max_session_files: int = 12,
        max_session_bytes: int = 60 * 1024 * 1024,
        max_total_bytes: int = 512 * 1024 * 1024,
    ) -> None:
        if min(
            max_file_bytes,
            max_session_files,
            max_session_bytes,
            max_total_bytes,
        ) < 1:
            raise ValueError("Demo upload limits must be positive.")
        self._root = root / "uploads"
        self._root.mkdir(parents=True, exist_ok=True)
        self._remove_orphaned_uploads()
        self._clock = clock
        self._scanner = scanner
        self.max_file_bytes = max_file_bytes
        self._max_session_files = max_session_files
        self._max_session_bytes = max_session_bytes
        self._max_total_bytes = max_total_bytes
        self._attachments: dict[str, DemoAttachment] = {}
        self._paths: dict[str, Path] = {}
        self._lock = RLock()

    def add(
        self,
        *,
        session_id: str,
        filename: str,
        media_type: str,
        content: bytes,
        declared_sha256: str,
    ) -> DemoAttachment:
        with self._lock:
            if not content:
                raise DemoUploadError("图纸文件不能为空。")
            if len(content) > self.max_file_bytes:
                raise DemoUploadError("单个演示文件不能超过 20 MB。")
            safe_name = Path(filename).name
            extension = Path(safe_name).suffix.casefold()
            if extension not in _ALLOWED_DRAWING_EXTENSIONS:
                raise DemoUploadError("演示页仅接收 PDF、图片和常见 CAD 图纸格式。")
            if not _has_expected_signature(extension, content):
                raise DemoUploadError("文件内容与图纸格式不匹配，请重新导出后上传。")
            digest = sha256(content).hexdigest()
            if not compare_digest(digest, declared_sha256.casefold()):
                raise DemoUploadError("文件校验失败，请重新选择图纸。")
            try:
                scan = self._scanner.scan(BytesIO(content))
            except ScannerUnavailable as error:
                raise DemoUploadError("文件安全扫描暂不可用，请稍后再试。") from error
            if scan.verdict is not ScanVerdict.CLEAN:
                raise DemoUploadError("文件未通过安全扫描，已拒绝接收。")
            session_attachments = [
                item for item in self._attachments.values() if item.session_id == session_id
            ]
            if len(session_attachments) >= self._max_session_files:
                raise DemoUploadError("本次演示上传的文件数量已达到上限。")
            session_bytes = sum(item.size_bytes for item in session_attachments)
            if session_bytes + len(content) > self._max_session_bytes:
                raise DemoUploadError("本次演示上传的文件总量已达到 60 MB 上限。")
            total_bytes = sum(item.size_bytes for item in self._attachments.values())
            if total_bytes + len(content) > self._max_total_bytes:
                raise DemoUploadError("演示文件存储预算已满，请稍后再试。")

            attachment_id = str(uuid4())
            directory = self._root / session_id
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"{attachment_id}.bin"
            path.write_bytes(content)
            attachment = DemoAttachment(
                id=attachment_id,
                session_id=session_id,
                filename=safe_name,
                media_type=media_type or "application/octet-stream",
                size_bytes=len(content),
                sha256=digest,
                storage_key=f"accepted/demo/{session_id}/{attachment_id}",
                stored_at=self._clock(),
            )
            self._attachments[attachment_id] = attachment
            self._paths[attachment.storage_key] = path
            return attachment

    def resolve(
        self,
        *,
        session_id: str,
        attachment_ids: tuple[str, ...],
    ) -> tuple[DemoAttachment, ...]:
        with self._lock:
            attachments: list[DemoAttachment] = []
            for attachment_id in attachment_ids:
                attachment = self._attachments.get(attachment_id)
                if attachment is None or attachment.session_id != session_id:
                    raise DemoUploadError("演示图纸不存在或不属于当前会话。")
                attachments.append(attachment)
            return tuple(attachments)

    def delete_attachment(self, *, session_id: str, attachment_id: str) -> None:
        with self._lock:
            attachment = self._attachments.get(attachment_id)
            if attachment is None or attachment.session_id != session_id:
                raise DemoUploadError("演示图纸不存在或不属于当前会话。")
            self._attachments.pop(attachment_id)
            path = self._paths.pop(attachment.storage_key, None)
            if path is not None:
                path.unlink(missing_ok=True)

    def open_read(self, storage_key: str) -> AbstractContextManager[BinaryIO]:
        with self._lock:
            path = self._paths.get(storage_key)
            if path is None:
                raise FileNotFoundError(storage_key)
            return BufferedReader(path.open("rb"))

    def delete_session(self, session_id: str) -> None:
        with self._lock:
            removed = [
                attachment_id
                for attachment_id, attachment in self._attachments.items()
                if attachment.session_id == session_id
            ]
            for attachment_id in removed:
                attachment = self._attachments.pop(attachment_id)
                path = self._paths.pop(attachment.storage_key, None)
                if path is not None:
                    path.unlink(missing_ok=True)
            directory = self._root / session_id
            if directory.exists():
                with suppress(OSError):
                    directory.rmdir()

    def _remove_orphaned_uploads(self) -> None:
        """A process restart invalidates every in-memory token, so old files are orphaned."""
        root = self._root.resolve()
        for child in root.iterdir():
            resolved = child.resolve()
            if not resolved.is_relative_to(root):
                continue
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink(missing_ok=True)


class CurrentDrawingAnalyzer:
    """Adapts the optional current drawing module to the expiring demo store."""

    def __init__(self, files: DemoUploadStore) -> None:
        self._module: Any | None = None
        self._application: Any | None = None
        try:
            module = importlib.import_module("factory_rfq.drawing")
            ocr = module.WindowsMediaOcrAdapter() if os.name == "nt" else None
            self._application = module.DrawingUnderstandingApplication(
                files=files,
                parser=module.UniversalDrawingParser(ocr=ocr),
                max_bytes=files.max_file_bytes,
            )
            self._module = module
        except (AttributeError, ImportError):
            self._module = None
            self._application = None

    def analyze(self, attachment: DemoAttachment) -> DemoDrawingAnalysis:
        if self._module is None or self._application is None:
            return DemoDrawingAnalysis(
                disposition="unsupported",
                facts=(),
                blocker_codes=("drawing_analyzer_unavailable",),
                warnings=(),
                parser_version="none",
                pages_processed=0,
            )
        module = self._module
        request = module.DrawingAnalysisRequest(
            attachment_id=attachment.id,
            filename=attachment.filename,
            media_type=attachment.media_type,
            size_bytes=attachment.size_bytes,
            sha256=attachment.sha256,
            storage_key=attachment.storage_key,
        )
        result = self._application.analyze(request)
        return DemoDrawingAnalysis(
            disposition=result.disposition.value,
            facts=tuple(
                DemoDrawingFact(
                    kind=fact.kind.value,
                    value=fact.value,
                    requirement_field=_requirement_field(fact.kind.value),
                    confidence=fact.confidence,
                    evidence_ref=fact.evidence.ref,
                    requires_owner_confirmation=fact.requires_owner_confirmation,
                )
                for fact in result.facts
            ),
            blocker_codes=tuple(result.blocker_codes),
            warnings=tuple(result.warnings),
            parser_version=result.parser_version,
            pages_processed=result.pages_processed,
        )


def _requirement_field(kind: str) -> str | None:
    return {
        "part_name": "part_name_or_use",
        "material": "material",
        "general_tolerance": "tolerance",
        "dimensional_tolerance": "tolerance",
        "geometric_tolerance": "tolerance",
        "surface_roughness": "tolerance",
        "thread": "tolerance",
        "surface_treatment": "surface_treatment",
    }.get(kind)


def _has_expected_signature(extension: str, content: bytes) -> bool:
    head = content[:1024]
    stripped = head.lstrip()
    if extension == ".pdf":
        return stripped.startswith(b"%PDF-")
    if extension == ".png":
        return content.startswith(b"\x89PNG\r\n\x1a\n")
    if extension in {".jpg", ".jpeg"}:
        return content.startswith(b"\xff\xd8\xff")
    if extension == ".bmp":
        return content.startswith(b"BM")
    if extension in {".tif", ".tiff"}:
        return content.startswith((b"II*\x00", b"MM\x00*"))
    if extension in {".step", ".stp"}:
        return stripped.upper().startswith(b"ISO-10303-21;")
    if extension in {".igs", ".iges"}:
        return len(head) >= 73 and head[72:73] == b"S"
    if extension == ".dxf":
        upper = head.upper()
        return upper.startswith(b"AUTOCAD BINARY DXF") or b"SECTION" in upper
    if extension == ".dwg":
        return content.startswith(b"AC10")
    if extension == ".stl":
        if stripped.lower().startswith(b"solid"):
            return True
        if len(content) < 84:
            return False
        triangles = int.from_bytes(content[80:84], "little")
        return len(content) == 84 + triangles * 50
    return False


def present_attachment(attachment: DemoAttachment) -> dict[str, object]:
    analysis = attachment.analysis
    return {
        "id": attachment.id,
        "filename": attachment.filename,
        "media_type": attachment.media_type,
        "size_bytes": attachment.size_bytes,
        "analysis": (
            {
                "disposition": analysis.disposition,
                "requires_owner_review": analysis.requires_owner_review,
                "facts": [
                    {
                        "kind": fact.kind,
                        "value": fact.value,
                        "requirement_field": fact.requirement_field,
                        "confidence": fact.confidence,
                        "evidence_ref": _public_evidence_ref(
                            attachment.id,
                            fact.evidence_ref,
                        ),
                        "requires_owner_confirmation": fact.requires_owner_confirmation,
                    }
                    for fact in analysis.facts
                ],
                "blocker_codes": list(analysis.blocker_codes),
                "warnings": list(analysis.warnings),
                "parser_version": analysis.parser_version,
                "pages_processed": analysis.pages_processed,
            }
            if analysis is not None
            else None
        ),
    }


def _public_evidence_ref(attachment_id: str, reference: str) -> str:
    parts = reference.split(":")
    locator = f"attachment:{attachment_id}"
    try:
        page_index = parts.index("page")
        locator += f":page:{int(parts[page_index + 1])}"
    except (ValueError, IndexError):
        return locator
    try:
        line_index = parts.index("line")
        locator += f":line:{int(parts[line_index + 1])}"
    except (ValueError, IndexError):
        pass
    return locator
