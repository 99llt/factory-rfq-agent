from __future__ import annotations

import unittest
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from factory_rfq.files import (
    ArchiveStatus,
    FileArchive,
    LocalObjectStore,
    ScannerUnavailable,
    ScanVerdict,
    WindowsDefenderScanner,
)


class LocalFileArchiveTests(unittest.TestCase):
    def test_local_trial_archive_scans_and_moves_an_accepted_file(self) -> None:
        payload = b"safe synthetic drawing"
        observed: list[bytes] = []

        def runner(path: str, timeout_seconds: int) -> int:
            self.assertEqual(timeout_seconds, 60)
            observed.append(Path(path).read_bytes())
            return 0

        with TemporaryDirectory() as directory:
            archive = FileArchive(
                object_store=LocalObjectStore(Path(directory)),
                scanner=WindowsDefenderScanner(runner=runner),
                id_factory=lambda: "attachment-local-001",
            )

            result = archive.archive(
                BytesIO(payload),
                declared_sha256=sha256(payload).hexdigest(),
                filename="drawing.pdf",
                media_type="application/pdf",
            )

            self.assertEqual(result.status, ArchiveStatus.ACCEPTED)
            self.assertEqual(result.storage_key, "accepted/attachment-local-001")
            self.assertEqual(observed, [payload])
            with archive.open_read(result.storage_key) as stored:
                self.assertEqual(stored.read(), payload)

    def test_local_store_rejects_paths_outside_its_root(self) -> None:
        with TemporaryDirectory() as directory:
            store = LocalObjectStore(Path(directory))

            with self.assertRaises(ValueError):
                store.put_stream("../outside", BytesIO(b"x"), media_type="text/plain")

    def test_windows_defender_result_is_fail_closed(self) -> None:
        infected = WindowsDefenderScanner(runner=lambda _path, _timeout: 2).scan(
            BytesIO(b"synthetic")
        )
        self.assertEqual(infected.verdict, ScanVerdict.INFECTED)

        with self.assertRaises(ScannerUnavailable):
            WindowsDefenderScanner(runner=lambda _path, _timeout: 9).scan(
                BytesIO(b"synthetic")
            )


if __name__ == "__main__":
    unittest.main()
