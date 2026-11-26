"""Pillow-backed photo thumbnails with ExifTool raw-preview fallback."""

from __future__ import annotations

import io
import logging
from pathlib import Path

from PIL import Image, ImageOps

from app.photo_formats import RAW_EXTENSIONS
from app.services.exiftool_service import (
    ExifToolError,
    ExifToolService,
    ExifToolUnavailableError,
)

logger = logging.getLogger(__name__)
DEFAULT_THUMBNAIL_SIZE = (220, 130)


class ThumbnailService:
    """Create bounded JPEG/PNG preview bytes without modifying source files."""

    def __init__(
        self,
        exiftool: ExifToolService | None = None,
        max_size: tuple[int, int] = DEFAULT_THUMBNAIL_SIZE,
    ) -> None:
        self._exiftool = exiftool or ExifToolService()
        self._max_size = max_size

    def generate_thumbnail(self, path: Path) -> bytes | None:
        """Generate a thumbnail with Pillow or extract an embedded raw preview."""
        try:
            with Image.open(path) as image:
                image = ImageOps.exif_transpose(image)
                return self._encode_thumbnail(image)
        except (OSError, ValueError, SyntaxError) as error:
            if path.suffix.lower() not in RAW_EXTENSIONS:
                logger.warning("Could not decode image preview for %s: %s", path, error)
                return None

        try:
            preview = self._exiftool.extract_embedded_preview(path)
        except ExifToolError as error:
            if isinstance(error, ExifToolUnavailableError):
                logger.debug("ExifTool is unavailable for RAW preview %s", path)
            else:
                logger.warning("Could not extract a RAW preview for %s: %s", path, error)
            return None
        if not preview:
            return None
        try:
            with Image.open(io.BytesIO(preview)) as image:
                image = ImageOps.exif_transpose(image)
                return self._encode_thumbnail(image)
        except (OSError, ValueError, SyntaxError) as error:
            logger.warning("ExifTool returned an invalid preview for %s: %s", path, error)
            return None

    def _encode_thumbnail(self, image: Image.Image) -> bytes:
        image.thumbnail(self._max_size, Image.Resampling.LANCZOS)
        output = io.BytesIO()
        if image.mode in {"RGBA", "LA"} or "transparency" in image.info:
            image.convert("RGBA").save(output, format="PNG", optimize=True)
        else:
            image.convert("RGB").save(
                output, format="JPEG", quality=84, optimize=True
            )
        return output.getvalue()
