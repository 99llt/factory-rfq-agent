from __future__ import annotations

import socket
from struct import pack
from typing import BinaryIO

from factory_rfq.files.ports import ScannerUnavailable, ScanResult, ScanVerdict


class ClamAVScanner:
    """Streams an object to clamd using its TCP INSTREAM protocol."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 3310,
        timeout_seconds: float = 30.0,
        chunk_size: int = 64 * 1024,
        max_response_bytes: int = 8 * 1024,
    ) -> None:
        if not 1 <= port <= 65_535:
            raise ValueError("port must be between 1 and 65535")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if not 1 <= chunk_size <= 1024 * 1024:
            raise ValueError("chunk_size must be between 1 byte and 1 MiB")
        if max_response_bytes <= 0:
            raise ValueError("max_response_bytes must be positive")
        self._address = (host, port)
        self._timeout_seconds = timeout_seconds
        self._chunk_size = chunk_size
        self._max_response_bytes = max_response_bytes

    def scan(self, stream: BinaryIO) -> ScanResult:
        try:
            with socket.create_connection(
                self._address,
                timeout=self._timeout_seconds,
            ) as connection:
                connection.settimeout(self._timeout_seconds)
                connection.sendall(b"zINSTREAM\0")
                while chunk := stream.read(self._chunk_size):
                    connection.sendall(pack("!I", len(chunk)))
                    connection.sendall(chunk)
                connection.sendall(pack("!I", 0))
                response = self._receive_response(connection)
        except OSError as error:
            raise ScannerUnavailable("ClamAV scanner is unavailable") from error

        return self._parse_response(response)

    def _receive_response(self, connection: socket.socket) -> bytes:
        response = bytearray()
        while len(response) < self._max_response_bytes:
            chunk = connection.recv(min(4096, self._max_response_bytes - len(response)))
            if not chunk:
                break
            response.extend(chunk)
            if b"\0" in chunk:
                return bytes(response).split(b"\0", 1)[0]
        raise ScannerUnavailable("ClamAV returned an incomplete or oversized response")

    @staticmethod
    def _parse_response(response: bytes) -> ScanResult:
        message = response.decode("utf-8", errors="replace").strip()
        if message.endswith(" OK"):
            return ScanResult(ScanVerdict.CLEAN)
        if message.endswith(" FOUND"):
            detail = message.removesuffix(" FOUND").rsplit(": ", 1)[-1].strip()
            return ScanResult(ScanVerdict.INFECTED, threat=detail or "unknown")
        raise ScannerUnavailable("ClamAV did not return a trustworthy scan verdict")
