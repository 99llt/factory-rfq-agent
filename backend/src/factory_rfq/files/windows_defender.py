"""Fail-closed Microsoft Defender adapter for local Windows trial uploads."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO

from .ports import ScannerUnavailable, ScanResult, ScanVerdict

DefenderRunner = Callable[[str, int], int]


class WindowsDefenderScanner:
    """Runs a custom no-remediation scan against a bounded temporary copy."""

    def __init__(
        self,
        *,
        runner: DefenderRunner | None = None,
        timeout_seconds: int = 60,
        max_bytes: int = 100 * 1024 * 1024,
    ) -> None:
        if timeout_seconds < 1 or max_bytes < 1:
            raise ValueError("Windows Defender scanner limits must be positive.")
        self._runner = runner or _run_defender
        self._timeout_seconds = timeout_seconds
        self._max_bytes = max_bytes

    def scan(self, stream: BinaryIO) -> ScanResult:
        path: Path | None = None
        size = 0
        try:
            with NamedTemporaryFile(prefix="factory-rfq-scan-", delete=False) as temporary:
                path = Path(temporary.name)
                while chunk := stream.read(1024 * 1024):
                    size += len(chunk)
                    if size > self._max_bytes:
                        raise ScannerUnavailable("Windows Defender scan input exceeded its limit.")
                    temporary.write(chunk)
            try:
                return_code = self._runner(str(path), self._timeout_seconds)
            except (OSError, subprocess.SubprocessError) as error:
                raise ScannerUnavailable("Windows Defender scan failed.") from error
            if return_code == 0:
                return ScanResult(ScanVerdict.CLEAN)
            if return_code == 2:
                return ScanResult(
                    ScanVerdict.INFECTED,
                    threat="windows_defender_detection",
                )
            raise ScannerUnavailable("Windows Defender returned an unknown scan result.")
        finally:
            if path is not None:
                path.unlink(missing_ok=True)


def _run_defender(path: str, timeout_seconds: int) -> int:
    executable = _defender_executable()
    try:
        result = subprocess.run(
            (
                str(executable),
                "-Scan",
                "-ScanType",
                "3",
                "-File",
                path,
                "-DisableRemediation",
            ),
            check=False,
            capture_output=True,
            timeout=timeout_seconds,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ScannerUnavailable("Windows Defender execution failed.") from error
    return result.returncode


def _defender_executable() -> Path:
    candidates: list[Path] = []
    program_data = os.environ.get("PROGRAMDATA")
    if program_data:
        platform = Path(program_data) / "Microsoft" / "Windows Defender" / "Platform"
        if platform.is_dir():
            candidates.extend(
                directory / "MpCmdRun.exe"
                for directory in sorted(platform.iterdir(), reverse=True)
                if directory.is_dir()
            )
    program_files = os.environ.get("PROGRAMFILES")
    if program_files:
        candidates.append(Path(program_files) / "Windows Defender" / "MpCmdRun.exe")
    executable = next((candidate for candidate in candidates if candidate.is_file()), None)
    if executable is None:
        raise ScannerUnavailable("Microsoft Defender command-line scanner is unavailable.")
    return executable
