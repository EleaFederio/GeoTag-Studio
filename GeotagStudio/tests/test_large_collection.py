"""Scalability smoke test using generated photos only."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from app.photo_manager import PhotoManager
from app.services.exiftool_service import ExifToolUnavailableError


class _NoExifTool:
    def read_metadata(self, paths, progress_callback=None):
        raise ExifToolUnavailableError("ExifTool intentionally unavailable for this test")

    def extract_embedded_preview(self, path):
        return None


def test_imports_large_generated_photo_collection_without_losing_files(tmp_path: Path) -> None:
    photos = []
    for index in range(250):
        path = tmp_path / f"photo-{index:04d}.jpg"
        Image.new("RGB", (12, 8), (index % 255, 40, 90)).save(path, format="JPEG")
        photos.append(path)

    result = PhotoManager(exiftool=_NoExifTool()).import_files(photos)

    assert len(result.photos) == 250
    assert all(photo.thumbnail_data for photo in result.photos)
    assert {photo.path for photo in result.photos} == set(photos)
