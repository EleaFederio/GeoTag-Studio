"""File-based EXIF integration tests for generated fixtures (no personal photos)."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from app.date_time_editor import DateTimeCorrection
from app.batch_processor import BatchJob, BatchProcessor
from app.gps_editor import GPSCoordinates
from app.services.metadata_service import MetadataService


@pytest.mark.parametrize("extension", ("jpg", "tiff", "png"))
def test_generated_fixture_contains_valid_ifd0_and_exif_ifd(
    extension: str, sample_photo_files: dict[str, Path]
) -> None:
    with Image.open(sample_photo_files[extension]) as image:
        exif = image.getexif()
        exif_ifd = exif.get_ifd(34665)
        assert exif.get(271) == "GeoTag QA"
        assert exif.get(272) == "Synthetic Camera"
        assert exif_ifd[36867] == "2024:02:03 04:05:06"
        assert exif_ifd[36881] == "+00:00"


@pytest.mark.parametrize("extension", ("jpg", "tiff", "png"))
def test_real_file_metadata_read_write_and_readback(
    extension: str,
    sample_photo_files: dict[str, Path],
    exiftool_service,
    tmp_path: Path,
) -> None:
    """MetadataService verifies every write and this test independently reloads it."""
    path = sample_photo_files[extension]
    service = MetadataService(exiftool_service, tmp_path / "backups")
    original = service.load(path)
    assert original.values["image_description"] == "Generated QA fixture"
    assert original.values["datetime_original"] == "2024-02-03 04:05:06"

    result = service.write(path, original, {"image_description": "Verified QA edit"})
    readback = service.load(path)

    assert result.backup_path is not None and result.backup_path.is_file()
    assert result.document.values["image_description"] == "Verified QA edit"
    assert readback.values["image_description"] == "Verified QA edit"


def test_real_file_gps_write_remove_and_backup_restore(
    sample_photo_files: dict[str, Path], exiftool_service, tmp_path: Path
) -> None:
    path = sample_photo_files["jpg"]
    service = MetadataService(exiftool_service, tmp_path / "backups")
    original = service.load(path)
    gps_result = service.write(path, original, GPSCoordinates(37.7749, -122.4194).to_metadata_changes())
    assert gps_result.document.values["gps_latitude"] == "37.7749"
    assert gps_result.document.values["gps_longitude"] == "-122.4194"
    assert gps_result.backup_path is not None
    assert service.load(path).values["gps_longitude"] == "-122.4194"

    remove_result = service.remove_gps(path, gps_result.document)
    assert remove_result.document.values["gps_latitude"] == ""
    assert remove_result.document.values["gps_longitude"] == ""
    assert service.load(path).values["gps_latitude"] == ""

    restored = service.restore(path, gps_result.backup_path)
    assert restored.values["gps_latitude"] == ""
    assert restored.values["image_description"] == "Generated QA fixture"


def test_real_file_date_correction_keeps_wall_clock_and_sets_offsets(
    sample_photo_files: dict[str, Path], exiftool_service, tmp_path: Path
) -> None:
    path = sample_photo_files["jpg"]
    service = MetadataService(exiftool_service, tmp_path / "backups")
    original = service.load(path)
    correction = DateTimeCorrection(hours=8, timezone_offset="+08:00")
    changes = correction.corrected_values(original)
    assert changes["datetime_original"] == "2024-02-03 12:05:06"
    assert changes["offset_time_original"] == "+08:00"

    result = service.write(path, original, changes)
    verified = service.load(path)
    assert result.document.values["datetime_original"] == "2024-02-03 12:05:06"
    assert verified.values["datetime_original"] == "2024-02-03 12:05:06"
    assert verified.values["offset_time_original"] == "+08:00"
    assert verified.values["gps_date_stamp"] == original.values["gps_date_stamp"]


def test_real_file_batch_edit_is_read_back_verified(
    sample_photo_files: dict[str, Path], exiftool_service, tmp_path: Path
) -> None:
    path = sample_photo_files["tiff"]
    service = MetadataService(exiftool_service, tmp_path / "backups")
    summary = BatchProcessor(service).process(
        [BatchJob(path, {"copyright": "Batch QA Copyright"})]
    )
    assert summary.successful_files == 1
    assert service.load(path).values["copyright"] == "Batch QA Copyright"


def test_invalid_photo_file_is_rejected(sample_photo_files: dict[str, Path], tmp_path: Path) -> None:
    """A decodable extension must not make arbitrary bytes a valid photo."""
    from app.photo_manager import PhotoManager

    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"not a JPEG")
    result = PhotoManager().import_files([broken])
    assert not result.photos
    assert any("Invalid or unreadable image" in warning for warning in result.warnings)


def test_genuine_arw_write_coverage_is_skipped_without_real_fixture(exiftool_service) -> None:
    """Do not substitute a renamed JPEG or byte stub for a Sony RAW sample."""
    pytest.skip("No genuine, redistributable Sony ARW test fixture is available in this checkout.")
