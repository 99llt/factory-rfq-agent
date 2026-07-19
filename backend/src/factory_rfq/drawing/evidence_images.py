"""Owner-only drawing evidence images rendered from immutable archived sources."""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from io import BytesIO
from math import ceil, isfinite, sqrt
from pathlib import PurePath
from typing import BinaryIO, Protocol, cast

from PIL import Image, ImageDraw, ImageOps

from factory_rfq.domain.model import ArchivedAttachmentRef

_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"})


class DrawingEvidenceImageError(RuntimeError):
    """An evidence image cannot be returned safely."""


class DrawingEvidenceImageUnavailable(DrawingEvidenceImageError):
    """The archived format has no supported raster preview."""


class DrawingEvidenceImageIntegrityError(DrawingEvidenceImageError):
    """The immutable source or evidence binding failed validation."""


class DrawingEvidenceImageLimitExceeded(DrawingEvidenceImageError):
    """Rendering would exceed a bounded local resource limit."""


class DrawingEvidenceImageMode(StrEnum):
    CROP = "crop"
    PAGE = "page"


@dataclass(frozen=True, slots=True)
class DrawingEvidenceImageRegion:
    """Minimal immutable evidence coordinates accepted by the renderer."""

    attachment_id: str
    attachment_sha256: str
    page: int
    normalized_bbox: tuple[float, float, float, float] | None = None

    def __post_init__(self) -> None:
        if not self.attachment_id.strip():
            raise ValueError("Drawing evidence attachment id is required.")
        if len(self.attachment_sha256) != 64 or any(
            char not in "0123456789abcdef" for char in self.attachment_sha256
        ):
            raise ValueError(
                "Drawing evidence sha256 must be lowercase hexadecimal."
            )
        if self.page < 1:
            raise ValueError("Drawing evidence page must be positive.")
        if self.normalized_bbox is not None:
            x, y, width, height = self.normalized_bbox
            if not all(0 <= value <= 1 for value in self.normalized_bbox):
                raise ValueError("Drawing evidence bbox must be normalized.")
            if width <= 0 or height <= 0 or x + width > 1 or y + height > 1:
                raise ValueError("Drawing evidence bbox must have a valid area.")


class DrawingEvidenceFileSource(Protocol):
    def open_read(self, storage_key: str) -> AbstractContextManager[BinaryIO]: ...


class DrawingEvidenceImageRenderer(Protocol):
    def render(
        self,
        attachment: ArchivedAttachmentRef,
        evidence: DrawingEvidenceImageRegion,
        *,
        mode: DrawingEvidenceImageMode,
    ) -> bytes: ...


class PdfiumDrawingEvidenceImageRenderer:
    """Render one requested PDF/image page and frame the persisted evidence bbox."""

    def __init__(
        self,
        *,
        files: DrawingEvidenceFileSource,
        dpi: int = 180,
        max_pages: int = 20,
        max_bytes: int = 50 * 1024 * 1024,
        max_source_pixels: int = 24_000_000,
        max_output_pixels: int = 4_000_000,
        max_output_bytes: int = 4 * 1024 * 1024,
    ) -> None:
        if min(
            dpi,
            max_pages,
            max_bytes,
            max_source_pixels,
            max_output_pixels,
            max_output_bytes,
        ) < 1:
            raise ValueError("Drawing evidence render limits must be positive.")
        self._files = files
        self._dpi = dpi
        self._max_pages = max_pages
        self._max_bytes = max_bytes
        self._max_source_pixels = max_source_pixels
        self._max_output_pixels = max_output_pixels
        self._max_output_bytes = max_output_bytes

    def render(
        self,
        attachment: ArchivedAttachmentRef,
        evidence: DrawingEvidenceImageRegion,
        *,
        mode: DrawingEvidenceImageMode,
    ) -> bytes:
        _validate_binding(attachment, evidence)
        with self._files.open_read(attachment.storage_key) as stream:
            payload = stream.read(self._max_bytes + 1)
        if len(payload) > self._max_bytes:
            raise DrawingEvidenceImageLimitExceeded(
                "Drawing exceeds the evidence render byte limit."
            )
        if (
            len(payload) != attachment.size_bytes
            or sha256(payload).hexdigest() != attachment.sha256
        ):
            raise DrawingEvidenceImageIntegrityError(
                "Drawing changed after the evidence revision was recorded."
            )
        image = self._render_source_page(attachment, payload, evidence.page)
        try:
            framed = _framed_evidence_image(
                image,
                evidence.normalized_bbox,
                mode=mode,
            )
            try:
                _thumbnail_to_pixel_limit(framed, self._max_output_pixels)
                output = BytesIO()
                framed.save(output, format="PNG", optimize=True)
                rendered = output.getvalue()
            finally:
                framed.close()
        finally:
            image.close()
        if len(rendered) > self._max_output_bytes:
            raise DrawingEvidenceImageLimitExceeded(
                "Rendered evidence image exceeds the response byte limit."
            )
        return rendered

    def _render_source_page(
        self,
        attachment: ArchivedAttachmentRef,
        payload: bytes,
        page_number: int,
    ) -> Image.Image:
        extension = PurePath(attachment.filename).suffix.casefold()
        media_type = attachment.media_type.casefold()
        if extension == ".pdf" or media_type == "application/pdf":
            return self._render_pdf_page(payload, page_number)
        if extension in _IMAGE_EXTENSIONS or media_type.startswith("image/"):
            if page_number != 1:
                raise DrawingEvidenceImageUnavailable(
                    "Raster drawing evidence only has page 1."
                )
            return self._render_image(payload)
        raise DrawingEvidenceImageUnavailable(
            "Drawing format cannot be rendered as owner evidence."
        )

    def _render_pdf_page(self, payload: bytes, page_number: int) -> Image.Image:
        try:
            import pypdfium2 as pdfium  # type: ignore[import-untyped]
        except ImportError as error:
            raise DrawingEvidenceImageUnavailable(
                "PDF rendering dependency is unavailable."
            ) from error
        try:
            document = pdfium.PdfDocument(payload)
            try:
                page_count = len(document)
                if page_count > self._max_pages:
                    raise DrawingEvidenceImageLimitExceeded(
                        "Drawing exceeds the evidence render page limit."
                    )
                if page_number > page_count:
                    raise DrawingEvidenceImageUnavailable(
                        "Drawing evidence page is outside the archived PDF."
                    )
                page = document[page_number - 1]
                try:
                    page_width, page_height = page.get_size()
                    render_scale = _bounded_pdf_render_scale(
                        float(page_width),
                        float(page_height),
                        requested_scale=self._dpi / 72,
                        max_pixels=self._max_source_pixels,
                    )
                    bitmap = page.render(scale=render_scale)
                    try:
                        image = cast(Image.Image, bitmap.to_pil()).convert("RGB")
                    finally:
                        bitmap.close()
                finally:
                    page.close()
            finally:
                document.close()
        except (DrawingEvidenceImageLimitExceeded, DrawingEvidenceImageUnavailable):
            raise
        except Exception as error:
            raise DrawingEvidenceImageUnavailable(
                "PDF evidence rendering failed."
            ) from error
        if image.width * image.height > self._max_source_pixels:
            image.close()
            raise DrawingEvidenceImageLimitExceeded(
                "Rendered PDF page exceeds the evidence pixel limit."
            )
        return image

    def _render_image(self, payload: bytes) -> Image.Image:
        try:
            with Image.open(BytesIO(payload)) as source:
                if source.width * source.height > self._max_source_pixels:
                    raise DrawingEvidenceImageLimitExceeded(
                        "Drawing image exceeds the evidence pixel limit."
                    )
                source.load()
                return ImageOps.exif_transpose(source).convert("RGB")
        except DrawingEvidenceImageLimitExceeded:
            raise
        except Exception as error:
            raise DrawingEvidenceImageUnavailable(
                "Drawing image evidence rendering failed."
            ) from error


def _validate_binding(
    attachment: ArchivedAttachmentRef,
    evidence: DrawingEvidenceImageRegion,
) -> None:
    if (
        evidence.attachment_id != attachment.id
        or evidence.attachment_sha256 != attachment.sha256
    ):
        raise DrawingEvidenceImageIntegrityError(
            "Drawing evidence does not belong to the archived attachment."
        )


def _bounded_pdf_render_scale(
    page_width: float,
    page_height: float,
    *,
    requested_scale: float,
    max_pixels: int,
) -> float:
    """Bound PDFium's bitmap allocation before rendering the whole page."""

    if (
        not isfinite(page_width)
        or not isfinite(page_height)
        or page_width <= 0
        or page_height <= 0
    ):
        raise DrawingEvidenceImageLimitExceeded(
            "PDF evidence page has invalid dimensions."
        )
    if not isfinite(requested_scale) or requested_scale <= 0:
        raise DrawingEvidenceImageLimitExceeded(
            "PDF evidence render scale is invalid."
        )
    if _projected_pdf_pixels(
        page_width,
        page_height,
        scale=requested_scale,
        limit=max_pixels,
    ) <= max_pixels:
        return requested_scale

    # Divide before multiplying to avoid overflowing on hostile page dimensions.
    scale_squared = max_pixels / page_width / page_height
    if not isfinite(scale_squared) or scale_squared <= 0:
        raise DrawingEvidenceImageLimitExceeded(
            "PDF evidence page cannot be rendered within the pixel limit."
        )
    upper_scale = min(requested_scale, sqrt(scale_squared))

    # Even an extremely thin/tall PDF can always fit as a 1 x 1 bitmap. Start
    # from a positive scale that conservatively rounds both axes to one pixel,
    # then find the largest bounded scale. This accounts for PDFium's whole-
    # pixel rounding, which a continuous area calculation alone cannot do.
    lower_scale = 0.5 / max(page_width, page_height)
    if (
        lower_scale <= 0
        or _projected_pdf_pixels(
            page_width,
            page_height,
            scale=lower_scale,
            limit=max_pixels,
        )
        > max_pixels
    ):
        raise DrawingEvidenceImageLimitExceeded(
            "PDF evidence page cannot be rendered within the pixel limit."
        )
    for _ in range(64):
        midpoint = (lower_scale + upper_scale) / 2
        if midpoint in (lower_scale, upper_scale):
            break
        if _projected_pdf_pixels(
            page_width,
            page_height,
            scale=midpoint,
            limit=max_pixels,
        ) <= max_pixels:
            lower_scale = midpoint
        else:
            upper_scale = midpoint
    return lower_scale


def _projected_pdf_pixels(
    page_width: float,
    page_height: float,
    *,
    scale: float,
    limit: int,
) -> int:
    scaled_width = page_width * scale
    scaled_height = page_height * scale
    if not isfinite(scaled_width) or not isfinite(scaled_height):
        return limit + 1
    pixel_width = max(1, ceil(scaled_width))
    pixel_height = max(1, ceil(scaled_height))
    if pixel_width > limit or pixel_height > limit // pixel_width:
        return limit + 1
    return pixel_width * pixel_height


def _framed_evidence_image(
    source: Image.Image,
    bbox: tuple[float, float, float, float] | None,
    *,
    mode: DrawingEvidenceImageMode,
) -> Image.Image:
    if bbox is None:
        return source.copy()
    original = _pixel_box(source, bbox)
    if mode is DrawingEvidenceImageMode.CROP:
        crop_bbox = _expanded_bbox(bbox)
        crop = _pixel_box(source, crop_bbox)
        rendered = source.crop(crop).convert("RGB")
        frame = (
            original[0] - crop[0],
            original[1] - crop[1],
            original[2] - crop[0],
            original[3] - crop[1],
        )
    else:
        rendered = source.copy()
        frame = original
    line_width = max(2, round(min(rendered.width, rendered.height) / 180))
    ImageDraw.Draw(rendered).rectangle(frame, outline=(220, 38, 38), width=line_width)
    return rendered


def _expanded_bbox(
    bbox: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    x, y, width, height = bbox
    margin_x = max(0.015, width * 0.25)
    margin_y = max(0.015, height * 0.75)
    left = max(0.0, x - margin_x)
    top = max(0.0, y - margin_y)
    right = min(1.0, x + width + margin_x)
    bottom = min(1.0, y + height + margin_y)
    return left, top, right - left, bottom - top


def _pixel_box(
    image: Image.Image,
    bbox: tuple[float, float, float, float],
) -> tuple[int, int, int, int]:
    x, y, width, height = bbox
    left = max(0, min(image.width - 1, int(x * image.width)))
    top = max(0, min(image.height - 1, int(y * image.height)))
    right = min(image.width, max(left + 1, round((x + width) * image.width)))
    bottom = min(image.height, max(top + 1, round((y + height) * image.height)))
    return left, top, right, bottom


def _thumbnail_to_pixel_limit(image: Image.Image, max_pixels: int) -> None:
    if image.width * image.height <= max_pixels:
        return
    scale = (max_pixels / (image.width * image.height)) ** 0.5
    image.thumbnail(
        (max(1, int(image.width * scale)), max(1, int(image.height * scale))),
        Image.Resampling.LANCZOS,
    )
