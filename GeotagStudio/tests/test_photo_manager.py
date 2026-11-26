"""Tests for photo records and safe EXIF extraction."""

from __future__ import annotations

import io
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from PIL import Image

from app.photo_manager import PhotoManager, PhotoRecord, _coordinate
from app.services.exiftool_service import ExifToolUnavailableError


class _StubExifTool:
    def __init__(self, tags: dict[str, object] | None = None, preview: bytes | None = None):
        self.tags = tags or {}
        self.preview = preview
        self.preview_path: Path | None = None

    def read_metadata(self, paths, progress_callback=None):
        result = {PhotoManager._path_key(path): self.tags for path in paths}
        if progress_callback is not None:
            progress_callback(len(paths), len(paths))
        return result

    def extract_embedded_preview(self, path):
        self.preview_path = path
        return self.preview


class _UnavailableExifTool(_StubExifTool):
    def read_metadata(self, paths, progress_callback=None):
        _ = paths, progress_callback
        raise ExifToolUnavailableError("ExifTool is unavailable")


class PhotoRecordTests(unittest.TestCase):
    """Verify image metadata is read without altering its source."""

    def test_imports_supported_pillow_image_formats(self) -> None:
        image_formats = {
            ".jpg": "JPEG",
            ".jpeg": "JPEG",
            ".png": "PNG",
            ".tif": "TIFF",
            ".tiff": "TIFF",
        }
        with tempfile.TemporaryDirectory() as directory:
            paths = []
            for extension, image_format in image_formats.items():
                path = Path(directory) / f"photo{extension}"
                Image.new("RGB", (20, 12), color=(90, 120, 160)).save(
                    path, format=image_format
                )
                paths.append(path)

            result = PhotoManager(exiftool=_StubExifTool()).import_files(paths)

            self.assertEqual({photo.path.suffix for photo in result.photos}, set(image_formats))
            self.assertTrue(all(photo.thumbnail_data for photo in result.photos))

    def test_import_progress_is_monotonic_with_and_without_exiftool(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            paths = []
            for index in range(3):
                path = Path(directory) / f"photo-{index}.png"
                Image.new("RGB", (20, 12), color=(90, 120, 160)).save(path)
                paths.append(path)

            for exiftool in (_StubExifTool(), _UnavailableExifTool()):
                progress = []
                result = PhotoManager(exiftool=exiftool).import_files(
                    paths, lambda current, total: progress.append((current, total))
                )

                values = [item[0] for item in progress]
                self.assertEqual(values, sorted(values))
                self.assertEqual({total for _, total in progress}, {6})
                self.assertEqual(progress[-1], (6, 6))
                self.assertEqual(len(result.photos), len(paths))

    def test_reads_camera_and_capture_date_from_image_exif(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "camera.jpg"
            image = Image.new("RGB", (16, 12), color=(90, 120, 160))
            exif = image.getexif()
            exif[271] = "Example"
            exif[272] = "Camera 1"
            exif[306] = "2024:06:07 08:09:10"
            image.save(path, exif=exif)
            original_bytes = path.read_bytes()

            photo = PhotoRecord.from_file(path)

            self.assertEqual(photo.camera, "Example Camera 1")
            self.assertEqual(photo.captured_at, datetime(2024, 6, 7, 8, 9, 10))
            self.assertEqual(photo.display_dimensions, "16 × 12")
            self.assertEqual(photo.file_size_bytes, len(original_bytes))
            self.assertEqual(path.read_bytes(), original_bytes)

    def test_import_uses_exiftool_tags_and_builds_a_pillow_thumbnail(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "camera.jpg"
            Image.new("RGB", (40, 24), color=(70, 120, 180)).save(path)
            exiftool = _StubExifTool(
                {
                    "Make": "Sony",
                    "Model": "ILCE-7M4",
                    "ImageWidth": 40,
                    "ImageHeight": 24,
                    "GPSLatitude": 37.7749,
                    "GPSLatitudeRef": "N",
                    "GPSLongitude": 122.4194,
                    "GPSLongitudeRef": "W",
                    "DateTimeOriginal": "2024:08:09 10:11:12",
                }
            )

            result = PhotoManager(exiftool=exiftool).import_files([path])

            self.assertEqual(len(result.photos), 1)
            photo = result.photos[0]
            self.assertEqual(photo.camera, "Sony ILCE-7M4")
            self.assertEqual(photo.display_dimensions, "40 × 24")
            self.assertEqual(photo.gps_status, "37.77490, -122.41940")
            self.assertEqual(photo.display_capture_date, "2024-08-09 10:11")
            self.assertIsNotNone(photo.thumbnail_data)

    def test_invalid_images_are_skipped_with_a_warning(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broken.jpg"
            path.write_bytes(b"not an image")

            result = PhotoManager(exiftool=_StubExifTool()).import_files([path])

            self.assertEqual(result.photos, [])
            self.assertTrue(
                any("Invalid or unreadable image" in warning for warning in result.warnings)
            )

    def test_unsupported_image_formats_are_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "unsupported.webp"
            Image.new("RGB", (16, 12)).save(path, format="WEBP")

            result = PhotoManager(exiftool=_StubExifTool()).import_files([path])

            self.assertEqual(result.photos, [])
            self.assertTrue(
                any("Unsupported image format" in warning for warning in result.warnings)
            )

    def test_arw_import_uses_the_embedded_exiftool_preview(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sony.arw"
            path.write_bytes(b"placeholder raw image")
            preview_buffer = io.BytesIO()
            Image.new("RGB", (80, 48), color=(80, 130, 180)).save(
                preview_buffer, format="JPEG"
            )
            preview = preview_buffer.getvalue()
            exiftool = _StubExifTool(
                {
                    "Make": "Sony",
                    "Model": "ILCE-7M4",
                    "RawImageWidth": 6000,
                    "RawImageHeight": 4000,
                },
                preview,
            )

            result = PhotoManager(exiftool=exiftool).import_files([path])

            self.assertEqual(len(result.photos), 1)
            self.assertEqual(result.photos[0].display_dimensions, "6000 × 4000")
            self.assertIsNotNone(result.photos[0].thumbnail_data)

    def test_dng_extension_uses_raw_preview_and_metadata_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "drone-shot.dng"
            path.write_bytes(b"generated DNG dispatch sample")
            preview_buffer = io.BytesIO()
            Image.new("RGB", (64, 40), color=(100, 130, 170)).save(
                preview_buffer, format="JPEG"
            )
            exiftool = _StubExifTool(
                {
                    "Make": "DJI",
                    "Model": "QA Drone",
                    "RawImageWidth": 8064,
                    "RawImageHeight": 6048,
                    "DateTimeOriginal": "2025:01:02 03:04:05",
                },
                preview_buffer.getvalue(),
            )

            result = PhotoManager(exiftool=exiftool).import_files([path])

            self.assertEqual(len(result.photos), 1)
            self.assertEqual(result.photos[0].camera, "DJI QA Drone")
            self.assertEqual(result.photos[0].display_dimensions, "8064 × 6048")
            self.assertTrue(result.photos[0].thumbnail_data)
            self.assertEqual(exiftool.preview_path, path)
            self.assertEqual(path.read_bytes(), b"generated DNG dispatch sample")

    def test_invalid_raw_files_without_raw_dimensions_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            paths = []
            for extension in (".arw", ".dng"):
                path = Path(directory) / f"not-a-raw-file{extension}"
                path.write_bytes(b"not a RAW file")
                paths.append(path)

            result = PhotoManager(exiftool=_StubExifTool()).import_files(paths)

            self.assertEqual(result.photos, [])
            self.assertEqual(
                sum("Invalid or unreadable image" in warning for warning in result.warnings),
                2,
            )

    def test_converts_west_and_south_exif_coordinates(self) -> None:
        coordinate = _coordinate((12, 30, 0), "S")
        self.assertAlmostEqual(coordinate or 0, -12.5)

        coordinate = _coordinate((45, 15, 0), "W")
        self.assertAlmostEqual(coordinate or 0, -45.25)

    def test_rejects_malformed_coordinates(self) -> None:
        self.assertIsNone(_coordinate((12, 30), "N"))
        self.assertIsNone(_coordinate(("invalid", 30, 0), "N"))


if __name__ == "__main__":
    unittest.main()
