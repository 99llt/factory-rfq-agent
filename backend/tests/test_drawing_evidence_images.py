from __future__ import annotations

import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
from math import ceil
from types import SimpleNamespace
from typing import BinaryIO
from unittest.mock import patch

from PIL import Image, ImageDraw

from factory_rfq.domain.model import ArchivedAttachmentRef
from factory_rfq.drawing.evidence_images import (
    DrawingEvidenceImageIntegrityError,
    DrawingEvidenceImageLimitExceeded,
    DrawingEvidenceImageMode,
    DrawingEvidenceImageRegion,
    PdfiumDrawingEvidenceImageRenderer,
)


class _MemoryFiles:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    @contextmanager
    def open_read(self, storage_key: str) -> Iterator[BinaryIO]:
        if storage_key != "accepted/attachment-evidence":
            raise KeyError(storage_key)
        yield BytesIO(self._payload)


def _source_image() -> bytes:
    image = Image.new("RGB", (240, 120), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((60, 30, 108, 54), fill="black")
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


class _FakePdfBitmap:
    def __init__(self) -> None:
        self.closed = False

    def to_pil(self) -> Image.Image:
        return Image.new("RGB", (8, 8), "white")

    def close(self) -> None:
        self.closed = True


class _FakePdfPage:
    def __init__(
        self,
        *,
        size: tuple[float, float],
        max_render_pixels: int,
    ) -> None:
        self._size = size
        self._max_render_pixels = max_render_pixels
        self.events: list[str] = []
        self.render_scale: float | None = None
        self.closed = False

    def get_size(self) -> tuple[float, float]:
        self.events.append("get_size")
        return self._size

    def render(self, *, scale: float) -> _FakePdfBitmap:
        self.events.append("render")
        self.render_scale = scale
        width, height = self._size
        projected_pixels = max(1, ceil(width * scale)) * max(
            1, ceil(height * scale)
        )
        if projected_pixels > self._max_render_pixels:
            raise MemoryError("test page would allocate an oversized PDF bitmap")
        return _FakePdfBitmap()

    def close(self) -> None:
        self.closed = True


class _FakePdfDocument:
    def __init__(self, page: _FakePdfPage) -> None:
        self._page = page
        self.closed = False

    def __len__(self) -> int:
        return 1

    def __getitem__(self, index: int) -> _FakePdfPage:
        if index != 0:
            raise IndexError(index)
        return self._page

    def close(self) -> None:
        self.closed = True


def _pdfium_module(page: _FakePdfPage) -> SimpleNamespace:
    return SimpleNamespace(PdfDocument=lambda payload: _FakePdfDocument(page))


def _pdf_attachment(payload: bytes) -> ArchivedAttachmentRef:
    return ArchivedAttachmentRef(
        id="attachment-evidence",
        filename="drawing.pdf",
        media_type="application/pdf",
        size_bytes=len(payload),
        sha256=sha256(payload).hexdigest(),
        storage_key="accepted/attachment-evidence",
    )


class DrawingEvidenceImageRendererTests(unittest.TestCase):
    def test_pdf_render_scale_is_bounded_before_pdfium_allocates_a_bitmap(self) -> None:
        payload = b"%PDF-test"
        attachment = _pdf_attachment(payload)
        evidence = DrawingEvidenceImageRegion(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            page=1,
        )
        max_source_pixels = 10_000
        page = _FakePdfPage(
            size=(1.0, 1_000_000.0),
            max_render_pixels=max_source_pixels,
        )

        with patch.dict("sys.modules", {"pypdfium2": _pdfium_module(page)}):
            rendered = PdfiumDrawingEvidenceImageRenderer(
                files=_MemoryFiles(payload),
                dpi=180,
                max_source_pixels=max_source_pixels,
            ).render(attachment, evidence, mode=DrawingEvidenceImageMode.PAGE)

        self.assertEqual(page.events, ["get_size", "render"])
        self.assertIsNotNone(page.render_scale)
        assert page.render_scale is not None
        projected_pixels = max(1, ceil(page._size[0] * page.render_scale)) * max(
            1, ceil(page._size[1] * page.render_scale)
        )
        self.assertLessEqual(projected_pixels, max_source_pixels)
        self.assertTrue(rendered.startswith(b"\x89PNG"))

    def test_pdf_with_invalid_page_dimensions_is_rejected_before_render(self) -> None:
        payload = b"%PDF-test"
        attachment = _pdf_attachment(payload)
        evidence = DrawingEvidenceImageRegion(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            page=1,
        )
        page = _FakePdfPage(size=(0.0, 100.0), max_render_pixels=10_000)

        with (
            patch.dict("sys.modules", {"pypdfium2": _pdfium_module(page)}),
            self.assertRaises(DrawingEvidenceImageLimitExceeded),
        ):
            PdfiumDrawingEvidenceImageRenderer(
                files=_MemoryFiles(payload),
                max_source_pixels=10_000,
            ).render(attachment, evidence, mode=DrawingEvidenceImageMode.PAGE)

        self.assertEqual(page.events, ["get_size"])

    def test_crop_contains_the_source_mark_and_a_red_evidence_frame(self) -> None:
        payload = _source_image()
        digest = sha256(payload).hexdigest()
        attachment = ArchivedAttachmentRef(
            id="attachment-evidence",
            filename="drawing.png",
            media_type="image/png",
            size_bytes=len(payload),
            sha256=digest,
            storage_key="accepted/attachment-evidence",
        )
        evidence = DrawingEvidenceImageRegion(
            attachment_id=attachment.id,
            attachment_sha256=digest,
            page=1,
            normalized_bbox=(0.25, 0.25, 0.20, 0.20),
        )

        rendered = PdfiumDrawingEvidenceImageRenderer(
            files=_MemoryFiles(payload),
        ).render(attachment, evidence, mode=DrawingEvidenceImageMode.CROP)

        with Image.open(BytesIO(rendered)) as result:
            pixels = tuple(result.convert("RGB").get_flattened_data())
            self.assertLess(result.width, 240)
            self.assertIn((0, 0, 0), pixels)
            self.assertTrue(
                any(red > 200 and green < 80 and blue < 80 for red, green, blue in pixels)
            )

    def test_render_rejects_evidence_bound_to_another_source_hash(self) -> None:
        payload = _source_image()
        digest = sha256(payload).hexdigest()
        attachment = ArchivedAttachmentRef(
            id="attachment-evidence",
            filename="drawing.png",
            media_type="image/png",
            size_bytes=len(payload),
            sha256=digest,
            storage_key="accepted/attachment-evidence",
        )
        forged = DrawingEvidenceImageRegion(
            attachment_id=attachment.id,
            attachment_sha256="f" * 64,
            page=1,
            normalized_bbox=(0.25, 0.25, 0.20, 0.20),
        )

        with self.assertRaises(DrawingEvidenceImageIntegrityError):
            PdfiumDrawingEvidenceImageRenderer(files=_MemoryFiles(payload)).render(
                attachment,
                forged,
                mode=DrawingEvidenceImageMode.CROP,
            )


if __name__ == "__main__":
    unittest.main()
