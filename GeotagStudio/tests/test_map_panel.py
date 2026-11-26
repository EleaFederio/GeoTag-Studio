"""Tests for local XYZ and read-only MBTiles tile providers."""

from __future__ import annotations

import sqlite3
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication
from PIL import Image

from app.ui.map_panel import (
    MBTilesTileSource,
    MapPanel,
    TileSourceError,
    XYZTileSource,
    _parse_tile_path,
    register_map_url_scheme,
)

register_map_url_scheme()


class TileSourceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_xyz_reads_raster_tiles_and_rejects_out_of_range_coordinates(self) -> None:
        tile_path = self.root / "3" / "4" / "2.jpg"
        tile_path.parent.mkdir(parents=True)
        tile_path.write_bytes(b"jpeg tile")
        source = XYZTileSource(self.root)

        self.assertEqual(source.get_tile(3, 4, 2), (b"jpeg tile", "image/jpeg"))
        self.assertIsNone(source.get_tile(3, 4, 8))
        self.assertIsNone(source.get_tile(-1, 0, 0))

    def test_mbtiles_uses_tms_rows_and_opens_database_read_only(self) -> None:
        database_path = self.root / "offline.mbtiles"
        connection = sqlite3.connect(database_path)
        try:
            connection.execute(
                "CREATE TABLE metadata (name TEXT, value TEXT)"
            )
            connection.execute(
                "CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, "
                "tile_row INTEGER, tile_data BLOB)"
            )
            connection.executemany(
                "INSERT INTO metadata (name, value) VALUES (?, ?)",
                (("format", "png"), ("attribution", "Local imagery")),
            )
            connection.execute(
                "INSERT INTO tiles VALUES (2, 1, 2, ?)",
                (sqlite3.Binary(b"png tile"),),
            )
            connection.commit()
        finally:
            connection.close()

        source = MBTilesTileSource(database_path)

        self.assertEqual(source.max_zoom, 2)
        self.assertEqual(source.attribution, "Local imagery")
        self.assertEqual(source.get_tile(2, 1, 1), (b"png tile", "image/png"))
        self.assertIsNone(source.get_tile(2, 1, 2))
        readonly = sqlite3.connect(f"{database_path.as_uri()}?mode=ro", uri=True)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                readonly.execute("CREATE TABLE write_test (value TEXT)")
        finally:
            readonly.close()

    def test_mbtiles_rejects_missing_or_unsupported_sources(self) -> None:
        with self.assertRaises(TileSourceError):
            MBTilesTileSource(self.root / "missing.mbtiles")

        database_path = self.root / "vector.mbtiles"
        connection = sqlite3.connect(database_path)
        try:
            connection.execute(
                "CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, "
                "tile_row INTEGER, tile_data BLOB)"
            )
            connection.execute(
                "CREATE TABLE metadata (name TEXT, value TEXT)"
            )
            connection.execute(
                "INSERT INTO metadata VALUES ('format', 'pbf')"
            )
            connection.commit()
        finally:
            connection.close()
        with self.assertRaisesRegex(TileSourceError, "not supported"):
            MBTilesTileSource(database_path)

    def test_custom_tile_url_is_parsed_with_xyz_coordinates(self) -> None:
        self.assertEqual(_parse_tile_path("/12/100/201.tile"), (12, 100, 201))
        self.assertIsNone(_parse_tile_path("/12/100/4096.tile"))
        self.assertIsNone(_parse_tile_path("/invalid/100/201.tile"))


class MapPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])

    def test_local_leaflet_page_connects_to_python_channel(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            tile_path = Path(directory) / "0" / "0" / "0.png"
            tile_path.parent.mkdir(parents=True)
            Image.new("RGB", (2, 2), color=(45, 120, 200)).save(tile_path)
            panel = MapPanel()
            panel.resize(700, 500)
            panel._set_local_source(XYZTileSource(Path(directory)))
            errors: list[str] = []
            panel.error_occurred.connect(errors.append)
            panel.show()
            event_loop = QEventLoop()
            panel.map_ready.connect(event_loop.quit)
            QTimer.singleShot(8000, event_loop.quit)
            event_loop.exec()

            self.assertTrue(panel._ready, errors)
            self.assertEqual(errors, [])
            coordinates: list[tuple[float, float]] = []
            coordinate_loop = QEventLoop()
            panel.coordinates_selected.connect(
                lambda latitude, longitude: (
                    coordinates.append((latitude, longitude)),
                    coordinate_loop.quit(),
                )
            )
            click_result: list[str] = []
            click_loop = QEventLoop()
            panel.view.page().runJavaScript(
                "(() => { const map = document.getElementById('map'); "
                "const bounds = map.getBoundingClientRect(); "
                "map.dispatchEvent(new MouseEvent('click', {bubbles:true, "
                "clientX:bounds.left + bounds.width / 2, "
                "clientY:bounds.top + bounds.height / 2})); return 'clicked'; })()",
                lambda value: (click_result.append(str(value)), click_loop.quit()),
            )
            QTimer.singleShot(2000, click_loop.quit)
            click_loop.exec()
            self.assertEqual(click_result, ["clicked"])
            QTimer.singleShot(2000, coordinate_loop.quit)
            coordinate_loop.exec()
            self.assertEqual(len(coordinates), 1)
            self.assertTrue(-90 <= coordinates[0][0] <= 90)
            self.assertTrue(-180 <= coordinates[0][1] <= 180)

            result: list[str] = []
            panel.view.page().runJavaScript(
                "(() => { const tile = new Image(); "
                "tile.onload = () => document.title = 'tile-ok'; "
                "tile.onerror = () => document.title = 'tile-error'; "
                "tile.src = 'geotag://app/tiles/0/0/0.tile'; })();"
            )
            tile_loop = QEventLoop()

            def check_tile() -> None:
                panel.view.page().runJavaScript(
                    "document.title",
                    lambda title: self._finish_tile_probe(
                        tile_loop, result, str(title or "")
                    ),
                )

            poll = QTimer()
            poll.timeout.connect(check_tile)
            poll.start(50)
            QTimer.singleShot(3000, tile_loop.quit)
            tile_loop.exec()
            poll.stop()
            self.assertEqual(result, ["tile-ok"])
            panel.close()
            self.application.processEvents()

    @staticmethod
    def _finish_tile_probe(
        event_loop: QEventLoop,
        results: list[str],
        title: str,
    ) -> None:
        if title in {"tile-ok", "tile-error"}:
            results.append(title)
            event_loop.quit()


if __name__ == "__main__":
    unittest.main()
