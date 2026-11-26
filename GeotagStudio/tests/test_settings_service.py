"""Tests for persistent preference validation helpers."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.settings_service import check_directory, normalize_retention_days, validate_utc_offset


class SettingsServiceTests(unittest.TestCase):
    def test_directory_check_reports_missing_and_existing_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            existing = check_directory(directory)
            missing = check_directory(Path(directory) / "missing")
        self.assertTrue(existing.valid)
        self.assertFalse(missing.valid)
        self.assertTrue(check_directory("").valid)
        self.assertFalse(check_directory("", allow_empty=False).valid)

    def test_timezone_offset_is_validated_without_conversion(self) -> None:
        self.assertEqual(validate_utc_offset("+08:00"), "+08:00")
        self.assertEqual(validate_utc_offset("-05:30"), "-05:30")
        for value in ("UTC", "08:00", "+14:01", "-15:00", "+01:60"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_utc_offset(value)

    def test_backup_retention_values_are_closed_set(self) -> None:
        self.assertIsNone(normalize_retention_days("all"))
        self.assertEqual(normalize_retention_days("30"), 30)
        self.assertEqual(normalize_retention_days(90), 90)
        with self.assertRaises(ValueError):
            normalize_retention_days("7")
