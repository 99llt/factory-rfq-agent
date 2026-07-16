"""Local Windows OCR adapter for images and scanned PDFs."""

from __future__ import annotations

import json
import subprocess
from base64 import b64decode
from collections.abc import Callable
from pathlib import Path, PurePath
from tempfile import NamedTemporaryFile

from .model import DrawingEvidenceKind, ParsedDrawingPage, ParsedDrawingRegion

OcrRunner = Callable[[str, int], str]


class WindowsMediaOcrAdapter:
    """Keeps customer drawings local and exposes only bounded page text."""

    adapter_version = "windows-media-ocr-v1"

    def __init__(
        self,
        *,
        runner: OcrRunner | None = None,
        timeout_seconds: int = 30,
        max_pages: int = 20,
        max_text_chars: int = 200_000,
    ) -> None:
        if timeout_seconds < 1 or max_pages < 1 or max_text_chars < 1:
            raise ValueError("Windows OCR limits must be positive.")
        self._runner = runner or _run_windows_ocr
        self._timeout_seconds = timeout_seconds
        self._max_pages = max_pages
        self._max_text_chars = max_text_chars

    def recognize(
        self,
        *,
        filename: str,
        media_type: str,
        data: bytes,
    ) -> tuple[ParsedDrawingPage, ...]:
        del media_type
        extension = PurePath(filename).suffix.casefold()
        supported = {".pdf", ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}
        suffix = extension if extension in supported else ".bin"
        temporary_path: Path | None = None
        try:
            with NamedTemporaryFile(prefix="factory-rfq-ocr-", suffix=suffix, delete=False) as file:
                file.write(data)
                temporary_path = Path(file.name)
            output = self._runner(str(temporary_path), self._timeout_seconds)
            if len(output) > self._max_text_chars * 2:
                raise RuntimeError("Windows OCR output exceeded its bounded result limit.")
            if not output.lstrip().startswith("{"):
                try:
                    output = b64decode(output, validate=True).decode("utf-8")
                except (UnicodeDecodeError, ValueError) as error:
                    raise RuntimeError("Windows OCR returned invalid encoded output.") from error
            value = json.loads(output)
            if not isinstance(value, dict) or value.get("engine") != "windows-media-ocr":
                raise RuntimeError("Windows OCR returned an invalid result envelope.")
            raw_pages = value.get("pages")
            if not isinstance(raw_pages, list) or len(raw_pages) > self._max_pages:
                raise RuntimeError("Windows OCR returned an invalid page collection.")
            pages: list[ParsedDrawingPage] = []
            text_chars = 0
            for raw_page in raw_pages:
                if not isinstance(raw_page, dict):
                    raise RuntimeError("Windows OCR returned an invalid page.")
                page = raw_page.get("page")
                text = raw_page.get("text")
                if not isinstance(page, int) or page < 1 or not isinstance(text, str):
                    raise RuntimeError("Windows OCR returned invalid page fields.")
                normalized = text.strip()
                if not normalized:
                    continue
                text_chars += len(normalized)
                if text_chars > self._max_text_chars:
                    raise RuntimeError("Windows OCR text exceeded its bounded result limit.")
                raw_regions = raw_page.get("lines", [])
                if not isinstance(raw_regions, list) or len(raw_regions) > self._max_text_chars:
                    raise RuntimeError("Windows OCR returned invalid line regions.")
                regions: list[ParsedDrawingRegion] = []
                for raw_region in raw_regions:
                    if not isinstance(raw_region, dict):
                        raise RuntimeError("Windows OCR returned an invalid line region.")
                    line = raw_region.get("line")
                    region_text = raw_region.get("text")
                    bbox = raw_region.get("bbox")
                    if (
                        not isinstance(line, int)
                        or isinstance(line, bool)
                        or line < 1
                        or not isinstance(region_text, str)
                        or not region_text.strip()
                        or not isinstance(bbox, list)
                        or len(bbox) != 4
                        or any(
                            not isinstance(value, (int, float)) or isinstance(value, bool)
                            for value in bbox
                        )
                    ):
                        raise RuntimeError("Windows OCR returned invalid line region fields.")
                    regions.append(
                        ParsedDrawingRegion(
                            line=line,
                            text=region_text.strip(),
                            normalized_bbox=(
                                float(bbox[0]),
                                float(bbox[1]),
                                float(bbox[2]),
                                float(bbox[3]),
                            ),
                        )
                    )
                pages.append(
                    ParsedDrawingPage(
                        page=page,
                        text=normalized,
                        kind=DrawingEvidenceKind.OCR_TEXT,
                        regions=tuple(regions),
                    )
                )
            return tuple(pages)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)


def _run_windows_ocr(path: str, timeout_seconds: int) -> str:
    script = Path(__file__).with_name("windows_media_ocr.ps1")
    try:
        result = subprocess.run(
            (
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
                "-Path",
                path,
            ),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError("Windows OCR execution failed.") from error
    if result.returncode != 0:
        raise RuntimeError("Windows OCR execution failed.")
    return result.stdout.strip()
