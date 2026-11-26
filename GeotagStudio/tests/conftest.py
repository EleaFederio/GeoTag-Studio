"""Generated, non-personal photo fixtures shared by pytest integration tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from app.services.exiftool_service import ExifToolService, ExifToolUnavailableError


@pytest.fixture
def sample_photo_files(tmp_path: Path) -> dict[str, Path]:
    """Create tiny synthetic JPEG, TIFF, and PNG files with sample EXIF tags."""
    paths: dict[str, Path] = {}
    for extension, image_format in (("jpg", "JPEG"), ("tiff", "TIFF"), ("png", "PNG")):
        path = tmp_path / f"sample.{extension}"
        image = Image.new("RGB", (24, 16), color=(45, 100, 155))
        exif = image.getexif()
        exif[270] = "Generated QA fixture"
        exif[271] = "GeoTag QA"
        exif[272] = "Synthetic Camera"
        exif[306] = "2024:02:03 04:05:06"
        exif[315] = "QA Photographer"
        exif[33432] = "QA Copyright"
        exif_ifd = exif.get_ifd(34665)
        exif_ifd[36867] = "2024:02:03 04:05:06"
        exif_ifd[36868] = "2024:02:03 04:05:06"
        exif_ifd[36880] = "+00:00"
        exif_ifd[36881] = "+00:00"
        exif_ifd[36882] = "+00:00"
        image.save(path, format=image_format, exif=exif.tobytes())
        paths[extension] = path
    return paths


@pytest.fixture
def exiftool_service() -> ExifToolService:
    """Return the installed ExifTool adapter, or skip real-file integration tests."""
    service = ExifToolService()
    try:
        service.executable
    except ExifToolUnavailableError:
        pytest.skip("ExifTool is not installed; actual metadata writes cannot be verified.")
    return service
