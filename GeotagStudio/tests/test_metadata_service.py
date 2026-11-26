"""Tests for metadata validation, verified writes, and backup restoration."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.services.metadata_service import MetadataError, MetadataService, MetadataValidationError


class _MemoryExifTool:
    """Small in-memory ExifTool substitute for metadata service tests."""

    def __init__(self, tags: dict[str, object] | None = None) -> None:
        self.tags = dict(tags or {})
        self.writes: list[dict[str, object]] = []
        self.ignore_writes = False

    def read_metadata(self, paths):
        return {
            str(path.resolve()).casefold(): dict(self.tags)
            for path in paths
        }

    def write_tags(self, path: Path, updates) -> None:
        self.writes.append(dict(updates))
        if self.ignore_writes:
            path.write_bytes(b"partially modified")
            return
        if updates.get("GPS:all") == "":
            for tag in list(self.tags):
                if tag.startswith("GPS"):
                    self.tags.pop(tag, None)
        tag_names = {
            tag.rsplit(":", 1)[-1]: value for tag, value in updates.items()
        }
        for tag, value in tag_names.items():
            if isinstance(value, (tuple, list)):
                if value:
                    self.tags[tag] = list(value)
                else:
                    self.tags.pop(tag, None)
            elif value == "":
                self.tags.pop(tag, None)
            elif tag in {"GPSLatitude", "GPSLongitude", "GPSAltitude"}:
                self.tags[tag] = abs(float(value))
            else:
                self.tags[tag] = value


class MetadataServiceTests(unittest.TestCase):
    """Verify metadata changes are explicit, backed up, and read back."""

    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.photo_path = self.root / "sample.jpg"
        self.photo_path.write_bytes(b"original JPEG bytes")
        self.exiftool = _MemoryExifTool(
            {
                "Make": "Example Camera Co.",
                "Model": "Model 1",
                "ISO": 200,
                "FNumber": 2.8,
                "ImageDescription": "Original description",
                "UnknownPrivateTag": "Preserve me",
            }
        )
        self.service = MetadataService(
            exiftool=self.exiftool,
            backup_directory=self.root / "backups",
        )

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_load_normalizes_grouped_fields_without_inventing_values(self) -> None:
        metadata = self.service.load(self.photo_path)

        self.assertEqual(metadata.values["camera_make"], "Example Camera Co.")
        self.assertEqual(metadata.values["camera_model"], "Model 1")
        self.assertEqual(metadata.values["iso"], "200")
        self.assertEqual(metadata.values["aperture"], "2.8")
        self.assertEqual(metadata.values["gps_latitude"], "")
        self.assertEqual(metadata.values["keywords"], "")

    def test_write_only_changes_requested_fields_and_creates_backup(self) -> None:
        original = self.service.load(self.photo_path)
        changes = dict(original.values)
        changes["image_description"] = "Verified description"

        result = self.service.write(self.photo_path, original, changes)

        self.assertEqual(result.document.values["image_description"], "Verified description")
        self.assertEqual(result.modified_fields, ("image_description",))
        self.assertIsNotNone(result.backup_path)
        self.assertEqual(result.backup_path.read_bytes(), b"original JPEG bytes")
        self.assertEqual(self.exiftool.tags["UnknownPrivateTag"], "Preserve me")
        self.assertEqual(self.exiftool.tags["Make"], "Example Camera Co.")
        self.assertEqual(
            self.exiftool.writes,
            [{"EXIF:ImageDescription": "Verified description"}],
        )

    def test_disabled_archival_backup_still_uses_safety_snapshot_during_write(self) -> None:
        original = self.service.load(self.photo_path)
        service = MetadataService(
            exiftool=self.exiftool,
            backup_directory=self.root / "temporary-backups",
            automatic_backup=False,
        )
        result = service.write(
            self.photo_path, original, {"image_description": "Updated without archive"}
        )
        self.assertIsNone(result.backup_path)
        self.assertEqual(list((self.root / "temporary-backups").glob("*.bak")), [])

    def test_batch_callback_keeps_recovery_backup_when_archival_backup_is_disabled(self) -> None:
        original = self.service.load(self.photo_path)
        service = MetadataService(
            exiftool=self.exiftool,
            backup_directory=self.root / "callback-backups",
            automatic_backup=False,
        )
        backups: list[Path] = []
        result = service.write(
            self.photo_path,
            original,
            {"image_description": "Batch value"},
            backup_callback=backups.append,
        )
        self.assertEqual(result.backup_path, backups[0])
        self.assertTrue(backups[0].is_file())

    def test_prunes_only_expired_backup_files(self) -> None:
        directory = self.root / "retention"
        directory.mkdir()
        old = directory / "old.bak"
        recent = directory / "recent.bak"
        old.write_bytes(b"old")
        recent.write_bytes(b"recent")
        import os
        now = 10_000_000
        os.utime(old, (now - 60 * 86400, now - 60 * 86400))
        os.utime(recent, (now - 1000, now - 1000))
        service = MetadataService(exiftool=self.exiftool, backup_directory=directory)
        removed = service.prune_backups(30, now=now)
        self.assertEqual(removed, 1)
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())

    def test_invalid_values_are_rejected_before_backup_or_write(self) -> None:
        original = self.service.load(self.photo_path)
        changes = dict(original.values)
        changes["gps_latitude"] = "91"

        with self.assertRaises(MetadataValidationError):
            self.service.write(self.photo_path, original, changes)

        self.assertFalse(self.service.backup_directory.exists())
        self.assertEqual(self.exiftool.writes, [])
        self.assertEqual(self.photo_path.read_bytes(), b"original JPEG bytes")

    def test_write_rejects_fields_changed_externally_since_the_read(self) -> None:
        original = self.service.load(self.photo_path)
        changes = dict(original.values)
        changes["image_description"] = "My edit"
        self.exiftool.tags["ImageDescription"] = "External edit"

        with self.assertRaisesRegex(MetadataError, "changed while the editor was open"):
            self.service.write(self.photo_path, original, changes)

        self.assertFalse(self.service.backup_directory.exists())
        self.assertEqual(self.exiftool.writes, [])

    def test_write_validated_gps_values_and_replace_keyword_lists(self) -> None:
        original = self.service.load(self.photo_path)
        changes = dict(original.values)
        changes.update(
            {
                "gps_latitude": "-33.86",
                "gps_longitude": "151.2",
                "gps_altitude": "-25",
                "gps_direction": "245.5 M",
                "keywords": "coast\ncliffs",
            }
        )

        result = self.service.write(self.photo_path, original, changes)

        self.assertEqual(result.document.values["gps_latitude"], "-33.86")
        self.assertEqual(result.document.values["gps_longitude"], "151.2")
        self.assertEqual(result.document.values["gps_altitude"], "-25")
        self.assertEqual(result.document.values["gps_direction"], "245.5 M")
        self.assertEqual(result.document.values["keywords"], "coast\ncliffs")
        self.assertEqual(self.exiftool.tags["GPSLatitudeRef"], "S")
        self.assertEqual(self.exiftool.tags["GPSLongitudeRef"], "E")
        self.assertEqual(self.exiftool.tags["GPSAltitudeRef"], "1")
        self.assertEqual(self.exiftool.tags["Keywords"], ["coast", "cliffs"])

    def test_remove_gps_backs_up_verifies_and_preserves_non_gps_metadata(self) -> None:
        self.exiftool.tags.update(
            {
                "GPSLatitude": 40.7,
                "GPSLatitudeRef": "N",
                "GPSLongitude": 74.0,
                "GPSLongitudeRef": "W",
                "GPSAltitude": 10,
                "GPSAltitudeRef": "0",
                "GPSImgDirection": 120,
                "GPSImgDirectionRef": "T",
                "GPSDateStamp": "2024:07:08",
                "GPSTimeStamp": "09:10:11",
            }
        )
        original = self.service.load(self.photo_path)

        result = self.service.remove_gps(self.photo_path, original)

        self.assertTrue(
            all(not key.startswith("GPS") for key in self.exiftool.tags)
        )
        self.assertEqual(result.document.values["gps_latitude"], "")
        self.assertEqual(result.document.values["gps_longitude"], "")
        self.assertEqual(self.exiftool.tags["Make"], "Example Camera Co.")
        self.assertEqual(self.exiftool.tags["UnknownPrivateTag"], "Preserve me")
        self.assertIsNotNone(result.backup_path)
        self.assertEqual(result.backup_path.read_bytes(), b"original JPEG bytes")
        self.assertIn("XMP-exif:GPSLatitude", self.exiftool.writes[0])

    def test_write_validated_date_fields_in_exif_format(self) -> None:
        original = self.service.load(self.photo_path)
        changes = dict(original.values)
        changes.update(
            {
                "datetime_original": "2024-07-08 09:10:11",
                "create_date": "2024-07-08 09:10:11",
                "modify_date": "2024-07-08 09:10:11",
                "offset_time_original": "+02:00",
                "offset_time_digitized": "+02:00",
                "offset_time": "+02:00",
                "gps_date_stamp": "2024-07-08",
                "gps_time_stamp": "09:10:11",
            }
        )

        result = self.service.write(self.photo_path, original, changes)

        self.assertEqual(result.document.values["datetime_original"], "2024-07-08 09:10:11")
        self.assertEqual(self.exiftool.tags["DateTimeOriginal"], "2024:07:08 09:10:11")
        self.assertEqual(self.exiftool.tags["CreateDate"], "2024:07:08 09:10:11")
        self.assertEqual(self.exiftool.tags["ModifyDate"], "2024:07:08 09:10:11")
        self.assertEqual(self.exiftool.tags["GPSDateStamp"], "2024:07:08")
        self.assertEqual(self.exiftool.tags["OffsetTime"], "+02:00")

    def test_unverified_write_restores_exact_original_file_bytes(self) -> None:
        original = self.service.load(self.photo_path)
        changes = dict(original.values)
        changes["image_description"] = "Cannot be verified"
        self.exiftool.ignore_writes = True

        with self.assertRaisesRegex(MetadataError, "original file was restored"):
            self.service.write(self.photo_path, original, changes)

        backups = self.service.list_backups(self.photo_path)
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), b"original JPEG bytes")
        self.assertEqual(self.photo_path.read_bytes(), b"original JPEG bytes")

    def test_restore_latest_backup_restores_file(self) -> None:
        original = self.service.load(self.photo_path)
        changes = dict(original.values)
        changes["image_description"] = "Changed"
        self.service.write(self.photo_path, original, changes)
        self.photo_path.write_bytes(b"newer file contents")

        restored = self.service.restore_latest(self.photo_path)

        self.assertEqual(restored.path, self.photo_path)
        self.assertEqual(self.photo_path.read_bytes(), b"original JPEG bytes")


if __name__ == "__main__":
    unittest.main()
