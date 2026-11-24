"""GPX timestamp parsing and conservative matching tests."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from pathlib import Path

from unittest.mock import patch
from xml.etree import ElementTree as ET

from app.gpx_geotagging import match_photos, read_gpx
from app.photo_manager import PhotoRecord


class GPXGeotaggingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.path = Path("walk.gpx")

    def write_track(self, body: str) -> None:
        self.root = ET.fromstring(
            '<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1">'
            + body + "</gpx>"
        )

    def read_track(self, *, assume_naive_utc: bool = True):
        with patch("app.gpx_geotagging.ET.parse", return_value=ET.ElementTree(self.root)):
            return read_gpx(self.path, assume_naive_utc=assume_naive_utc)

    def test_reads_namespace_coordinates_elevation_and_utc_times(self) -> None:
        self.write_track('<trk><trkseg><trkpt lat="1" lon="2"><ele>15.5</ele><time>2024-01-01T00:00:00Z</time></trkpt></trkseg></trk>')
        point = self.read_track().segments[0][0]
        self.assertEqual((point.latitude, point.longitude, point.elevation), (1, 2, 15.5))
        self.assertEqual(point.timestamp, datetime(2024, 1, 1, tzinfo=timezone.utc))

    def test_interpolates_inside_short_contiguous_gap_and_applies_photo_correction(self) -> None:
        self.write_track('<trk><trkseg><trkpt lat="10" lon="20"><ele>100</ele><time>2024-01-01T00:00:00Z</time></trkpt><trkpt lat="12" lon="24"><ele>120</ele><time>2024-01-01T00:02:00Z</time></trkpt></trkseg></trk>')
        photo = PhotoRecord(Path("mid.jpg"), captured_at=datetime(2024, 1, 1, 0, 0, 50))
        match = match_photos([photo], self.read_track(), photo_utc_offset_minutes=0, correction_seconds=10, maximum_gap_seconds=180)[0]
        self.assertTrue(match.matched)
        self.assertAlmostEqual(match.latitude, 11)
        self.assertAlmostEqual(match.longitude, 22)
        self.assertAlmostEqual(match.elevation, 110)

    def test_does_not_interpolate_across_large_gaps_segments_or_missing_timestamps(self) -> None:
        self.write_track('<trk><trkseg><trkpt lat="1" lon="1"><time>2024-01-01T00:00:00Z</time></trkpt><trkpt lat="2" lon="2"><time>2024-01-01T00:20:00Z</time></trkpt></trkseg><trkseg><trkpt lat="3" lon="3"><time>2024-01-01T00:40:00Z</time></trkpt></trkseg></trk>')
        photos = [PhotoRecord(Path("gap.jpg"), captured_at=datetime(2024, 1, 1, 0, 10)), PhotoRecord(Path("segment.jpg"), captured_at=datetime(2024, 1, 1, 0, 30))]
        matches = match_photos(photos, self.read_track(), photo_utc_offset_minutes=0, maximum_gap_seconds=300)
        self.assertFalse(any(item.matched for item in matches))

    def test_explicit_timezone_is_respected_and_naive_photo_needs_selected_offset(self) -> None:
        self.write_track('<trk><trkseg><trkpt lat="1" lon="2"><time>2024-01-01T02:00:00+02:00</time></trkpt></trkseg></trk>')
        photo = PhotoRecord(Path("local.jpg"), captured_at=datetime(2024, 1, 1, 2, 0))
        match = match_photos([photo], self.read_track(), photo_utc_offset_minutes=120)[0]
        self.assertTrue(match.matched)
        self.assertEqual(match.corrected_time, datetime(2024, 1, 1, 0, tzinfo=timezone.utc))

    def test_timezone_less_gpx_time_can_be_marked_unmatchable(self) -> None:
        self.write_track('<trk><trkseg><trkpt lat="1" lon="2"><time>2024-01-01T00:00:00</time></trkpt></trkseg></trk>')
        track = self.read_track(assume_naive_utc=False)
        photo = PhotoRecord(Path("p.jpg"), captured_at=datetime(2024, 1, 1))
        self.assertFalse(match_photos([photo], track, photo_utc_offset_minutes=0)[0].matched)

    def test_does_not_bridge_a_point_without_a_timestamp(self) -> None:
        self.write_track('<trk><trkseg><trkpt lat="1" lon="1"><time>2024-01-01T00:00:00Z</time></trkpt><trkpt lat="5" lon="5"/><trkpt lat="2" lon="2"><time>2024-01-01T00:02:00Z</time></trkpt></trkseg></trk>')
        photo = PhotoRecord(Path("mid.jpg"), captured_at=datetime(2024, 1, 1, 0, 1))
        match = match_photos([photo], self.read_track(), photo_utc_offset_minutes=0)[0]
        self.assertFalse(match.matched)


if __name__ == "__main__":
    unittest.main()
