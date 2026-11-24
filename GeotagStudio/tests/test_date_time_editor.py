"""Tests for wall-clock date/time correction previews."""

from __future__ import annotations

import unittest
from pathlib import Path

from app.date_time_editor import DateTimeCorrection
from app.services.metadata_service import MetadataDocument, MetadataService


class DateTimeCorrectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.document = MetadataDocument(
            Path("photo.jpg"),
            {
                "datetime_original": "2024-06-01 10:15:30",
                "create_date": "2024-06-01 10:16:30",
                "modify_date": "2024-06-02 08:00:00",
                "offset_time_original": "",
                "offset_time_digitized": "",
                "offset_time": "",
                "gps_date_stamp": "2024-06-01",
                "gps_time_stamp": "10:15:30",
            },
        )

    def test_applies_signed_hours_minutes_and_seconds_as_wall_clock(self) -> None:
        changes = DateTimeCorrection(hours=8, minutes=-2, seconds=5).corrected_values(
            self.document
        )

        self.assertEqual(changes["datetime_original"], "2024-06-01 18:13:35")
        self.assertEqual(changes["create_date"], "2024-06-01 18:14:35")
        self.assertEqual(changes["modify_date"], "2024-06-02 15:58:05")
        self.assertNotIn("gps_date_stamp", changes)
        self.assertNotIn("gps_time_stamp", changes)

    def test_timezone_is_metadata_only_and_preserves_clock_values(self) -> None:
        changes = DateTimeCorrection(timezone_offset="+08:00").corrected_values(
            self.document
        )

        self.assertEqual(changes["offset_time_original"], "+08:00")
        self.assertEqual(changes["offset_time_digitized"], "+08:00")
        self.assertEqual(changes["offset_time"], "+08:00")
        self.assertNotIn("datetime_original", changes)

    def test_exact_timestamp_updates_all_three_exif_dates(self) -> None:
        changes = DateTimeCorrection(
            set_timestamp="2025-03-04 05:06:07"
        ).corrected_values(self.document)

        self.assertEqual(changes["datetime_original"], "2025-03-04 05:06:07")
        self.assertEqual(changes["create_date"], "2025-03-04 05:06:07")
        self.assertEqual(changes["modify_date"], "2025-03-04 05:06:07")

    def test_rejects_implicit_or_invalid_timezone_offsets(self) -> None:
        for offset in ("", "08:00", "+14:01", "-15:00", "+08:60"):
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                DateTimeCorrection(timezone_offset=offset)

    def test_preview_shows_before_and_after_for_changed_dates(self) -> None:
        lines = DateTimeCorrection(hours=-8).preview_lines(self.document)

        self.assertTrue(any("2024-06-01 10:15:30  →  2024-06-01 02:15:30" in line for line in lines))
        self.assertEqual(len(lines), 3)

    def test_offset_fields_map_to_the_matching_exif_offset_tags(self) -> None:
        updates: dict[str, object] = {}
        MetadataService._add_tag_updates(
            "offset_time_original", "+08:00", updates
        )
        MetadataService._add_tag_updates("offset_time_digitized", "+08:00", updates)
        MetadataService._add_tag_updates("offset_time", "+08:00", updates)

        self.assertEqual(
            updates,
            {
                "EXIF:OffsetTimeOriginal": "+08:00",
                "EXIF:OffsetTimeDigitized": "+08:00",
                "EXIF:OffsetTime": "+08:00",
            },
        )


if __name__ == "__main__":
    unittest.main()
