"""Tests for validated coordinate editing and Nominatim lookups."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.gps_editor import GPSCoordinates, GpsEditor
from app.photo_manager import PhotoRecord
from app.services.geocoding_service import GeocodingError, NominatimService
from app.ui.map_panel import register_map_url_scheme

register_map_url_scheme()


class GPSCoordinatesTests(unittest.TestCase):
    def test_coordinate_bounds_and_cardinal_references(self) -> None:
        coordinates = GPSCoordinates(-90, 180, -12.5)

        self.assertEqual(coordinates.display, "S 90.000000°, E 180.000000°")
        self.assertEqual(
            coordinates.to_metadata_changes(),
            {
                "gps_latitude": "-90",
                "gps_longitude": "180",
                "gps_altitude": "-12.5",
            },
        )

    def test_coordinate_validation_rejects_out_of_range_and_non_finite_values(self) -> None:
        for latitude, longitude in ((-90.1, 0), (90.1, 0), (0, -180.1), (0, 180.1)):
            with self.subTest(latitude=latitude, longitude=longitude):
                with self.assertRaises(ValueError):
                    GPSCoordinates(latitude, longitude)
        with self.assertRaises(ValueError):
            GPSCoordinates(float("nan"), 0)
        with self.assertRaises(ValueError):
            GPSCoordinates(0, 0, float("inf"))

    def test_text_parser_requires_complete_numeric_coordinates(self) -> None:
        self.assertEqual(
            GPSCoordinates.from_text(" 45.5 ", "-73.25", ""),
            GPSCoordinates(45.5, -73.25),
        )
        with self.assertRaises(ValueError):
            GPSCoordinates.from_text("45", "", "")


class GpsEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])

    def test_apply_requires_valid_coordinates_and_a_target_photo(self) -> None:
        editor = GpsEditor()
        emitted: list[GPSCoordinates] = []
        editor.apply_requested.connect(emitted.append)
        editor._latitude_input.setText("45")
        editor._longitude_input.setText("-73")
        self.assertFalse(editor._apply_button.isEnabled())
        self.assertEqual(emitted, [])
        photo = PhotoRecord(path=Path("target.jpg"))
        editor.set_photos([photo], [photo])
        self.assertTrue(editor._apply_button.isEnabled())
        editor.close()


class NominatimServiceTests(unittest.TestCase):
    @staticmethod
    def _response(payload: object) -> object:
        class FakeResponse:
            def __enter__(self) -> FakeResponse:
                return self

            def __exit__(self, *_: object) -> None:
                return None

            def read(self) -> bytes:
                return json.dumps(payload).encode("utf-8")

        return FakeResponse()

    def test_search_uses_identifiable_request_and_validates_coordinates(self) -> None:
        service = NominatimService()
        response = self._response(
            [
                {
                    "lat": "47.6",
                    "lon": "-122.3",
                    "display_name": "Seattle, Washington, United States",
                }
            ]
        )
        with patch(
            "app.services.geocoding_service.urlopen", return_value=response
        ) as open_url:
            place = service.search("Seattle")

        request = open_url.call_args.args[0]
        self.assertEqual(request.headers["User-agent"], service.USER_AGENT)
        self.assertEqual(place.address, "Seattle, Washington, United States")
        self.assertEqual(place.coordinates, GPSCoordinates(47.6, -122.3))

    def test_search_reports_no_match(self) -> None:
        service = NominatimService()
        with patch(
            "app.services.geocoding_service.urlopen",
            return_value=self._response([]),
        ):
            with self.assertRaisesRegex(GeocodingError, "No place matched"):
                service.search("not a real place")

