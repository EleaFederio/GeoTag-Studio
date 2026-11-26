"""Tests for the application shell and navigation."""

from __future__ import annotations

import csv
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import (
    QDateTime,
    QEventLoop,
    QMimeData,
    QPoint,
    QPointF,
    QSettings,
    Signal,
    QThreadPool,
    QTimer,
    QUrl,
    Qt,
)
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QMessageBox,
    QWidget,
)
from app.main_window import MainWindow
from app.batch_processor import BatchProcessor
from app.database import ProcessingHistory
from app.photo_manager import PhotoRecord
from app.services.metadata_service import (
    METADATA_FIELDS,
    MetadataDocument,
    MetadataService,
    MetadataWriteResult,
)
from app.ui.metadata_editor_dialog import MetadataEditorDialog
from app.ui.map_panel import register_map_url_scheme
from app.ui.photo_gallery import PhotoGallery
from app.gps_editor import GPSCoordinates

register_map_url_scheme()


class MainWindowTests(unittest.TestCase):
    """Verify navigation updates the workspace and emits its signal."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])
        cls._settings_directory = tempfile.TemporaryDirectory()
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(
            QSettings.Format.IniFormat,
            QSettings.Scope.UserScope,
            cls._settings_directory.name,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._settings_directory.cleanup()

    def setUp(self) -> None:
        self._history_directory = tempfile.TemporaryDirectory()
        history = ProcessingHistory(Path(self._history_directory.name) / "history.sqlite3")
        with patch("app.main_window.ProcessingHistory", return_value=history):
            self.window = MainWindow()
        self.window._processing_history = history
        self.window._batch_processor = BatchProcessor(
            self.window._metadata_service, history
        )

    def tearDown(self) -> None:
        QThreadPool.globalInstance().waitForDone(5000)
        self.application.processEvents()
        self.window.close()
        self._history_directory.cleanup()

    def test_dashboard_is_selected_on_startup(self) -> None:
        self.assertEqual(self.window._page_title.text(), "Your workspace")
        self.assertTrue(self.window._navigation_buttons["dashboard"].isChecked())

    def test_all_workspace_navigation_items_select_their_pages(self) -> None:
        emitted_pages: list[str] = []
        self.window.navigation_changed.connect(emitted_pages.append)
        self.window.navigate_to("settings")
        emitted_pages.clear()

        for page_id, label, title, _, _ in self.window._PAGES:
            self.window._navigation_buttons[page_id].click()
            self.assertEqual(self.window._page_title.text(), title)
            self.assertTrue(self.window._navigation_buttons[page_id].isChecked())
            self.assertEqual(self.window._navigation_buttons[page_id].text(), label)
        self.assertEqual(
            emitted_pages, [page_id for page_id, *_ in self.window._PAGES]
        )

    def test_selected_library_photo_opens_in_post_capture_editor(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "generated-editor-photo.jpg"
            Image.new("RGB", (40, 30), (25, 80, 130)).save(path, format="JPEG")
            photo = PhotoRecord.from_file(path)
            self.window._gallery.add_photos([photo])
            self.assertTrue(self.window._gallery.select_photo(path))
            self.window._gallery._post_capture_button.click()
            self.assertEqual(self.window._page_title.text(), "Post-capture editor")
            self.assertEqual(self.window._post_capture_editor.photos, [photo])

    def test_unknown_page_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "Unknown page: missing"):
            self.window.navigate_to("missing")

    def test_settings_persist_paths_timezone_backup_and_map_preferences(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.window._default_import_path.setText(str(root))
            self.window._save_directory_setting(self.window._default_import_path, "import_directory")
            self.window._default_timezone.setText("+08:00")
            self.window._save_metadata_defaults()
            self.window._map_zoom_spin.setValue(8)
            self.window._automatic_backup.setChecked(False)
            self.window._save_backup_settings()

            self.assertEqual(self.window._settings.value("import_directory"), str(root))
            self.assertEqual(self.window._settings.value("default_timezone"), "+08:00")
            self.assertEqual(self.window._settings.value("map_default_zoom", type=int), 8)
            self.assertFalse(self.window._metadata_service.automatic_backup)
            self.assertEqual(self.window._language_combo.count(), 1)

    def test_application_starts_with_saved_offline_map_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tiles = root / "tiles"
            tile = tiles / "0" / "0" / "0.png"
            tile.parent.mkdir(parents=True)
            Image.new("RGB", (2, 2), color=(45, 120, 200)).save(tile)
            settings = QSettings("GeoTag Studio", "GeoTag Studio")
            old_mode = settings.value("map_source")
            old_path = settings.value("offline_map_path")
            settings.setValue("map_source", "xyz")
            settings.setValue("offline_map_path", str(tiles))
            with patch(
                "app.main_window.ProcessingHistory",
                return_value=self.window._processing_history,
            ):
                offline_window = MainWindow()
            try:
                panel = offline_window._map_panel
                self.assertEqual(panel._tile_config[0], "offline")
                self.assertEqual(panel._tile_source.directory, tiles.resolve())
                panel.show()
                if not panel._ready:
                    ready_loop = QEventLoop()
                    panel.map_ready.connect(ready_loop.quit)
                    QTimer.singleShot(8000, ready_loop.quit)
                    ready_loop.exec()
                self.assertTrue(panel._ready)
                self.assertEqual(panel._tile_config[0], "offline")
            finally:
                offline_window.close()
                if old_mode is None:
                    settings.remove("map_source")
                else:
                    settings.setValue("map_source", old_mode)
                if old_path is None:
                    settings.remove("offline_map_path")
                else:
                    settings.setValue("offline_map_path", old_path)

    def test_gallery_filter_and_checkbox_selection_update_inspector(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "trip.jpg"
            Image.new("RGB", (20, 12), color=(30, 95, 160)).save(image_path)
            photo = PhotoRecord(path=image_path, camera="Example Camera")

            self.window._gallery.add_photos([photo])
            self.window._gallery._cards[
                str(image_path.resolve()).casefold()
            ].checkbox.setChecked(True)

            self.assertEqual(self.window._gallery.selected_photos, [photo])
            self.assertEqual(self.window._selection_status.text(), "1 selected")
            self.assertEqual(self.window._inspector._file_name.text(), "trip.jpg")

            self.window._gallery.set_filter("missing")
            self.assertEqual(self.window._gallery._stack.currentIndex(), 2)
            self.window._gallery.set_filter("example camera")
            self.assertEqual(self.window._gallery._stack.currentIndex(), 1)

    def test_gallery_sorts_and_filters_by_gps(self) -> None:
        newest = PhotoRecord(
            path=Path("z-newest.jpg"),
            camera="Sony",
            captured_at=datetime(2025, 6, 1, 12, 0),
            latitude=45.0,
            longitude=-73.0,
            file_size_bytes=1000,
        )
        oldest = PhotoRecord(
            path=Path("a-oldest.jpg"),
            camera="Canon",
            captured_at=datetime(2022, 1, 1, 8, 0),
            file_size_bytes=500,
        )
        self.window._gallery.add_photos([newest, oldest])
        self.assertEqual(
            self.window._gallery._list.item(0).text(), "a-oldest.jpg"
        )

        self.window._gallery._sort_combo.setCurrentIndex(2)
        self.assertEqual(
            self.window._gallery._list.item(0).text(), "z-newest.jpg"
        )
        self.window._gallery._gps_filter.setCurrentIndex(1)
        self.assertEqual(self.window._gallery._result_count.text(), "1 of 2 photos")
        self.assertFalse(
            self.window._gallery._items[
                str(newest.path.resolve()).casefold()
            ].isHidden()
        )
        self.assertTrue(
            self.window._gallery._items[
                str(oldest.path.resolve()).casefold()
            ].isHidden()
        )

    def test_gallery_accepts_supported_file_drops(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "dropped.png"
            Image.new("RGB", (10, 8), color=(60, 110, 150)).save(image_path)
            mime_data = QMimeData()
            mime_data.setUrls([QUrl.fromLocalFile(str(image_path))])
            gallery = PhotoGallery()
            dropped_paths: list[list[Path]] = []
            gallery.files_dropped.connect(dropped_paths.append)
            drag_event = QDragEnterEvent(
                QPoint(1, 1),
                Qt.DropAction.CopyAction,
                mime_data,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )

            gallery.dragEnterEvent(drag_event)
            self.assertTrue(drag_event.isAccepted())
            drop_event = QDropEvent(
                QPointF(1, 1),
                Qt.DropAction.CopyAction,
                mime_data,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            gallery.dropEvent(drop_event)

            self.assertTrue(drop_event.isAccepted())
            self.assertEqual(dropped_paths, [[image_path]])
            gallery.close()

    def test_removing_from_gallery_never_deletes_the_image(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "keep.jpg"
            Image.new("RGB", (12, 12), color=(60, 110, 150)).save(image_path)
            photo = PhotoRecord(path=image_path)
            remove_requests: list[list[PhotoRecord]] = []
            self.window._gallery.remove_requested.connect(remove_requests.append)
            self.window._confirm_removal_checkbox.setChecked(False)
            self.window._gallery.add_photos([photo])
            self.window._gallery._list.item(0).setSelected(True)

            self.window._gallery.remove_selected()

            self.assertEqual(remove_requests, [[photo]])
            self.assertTrue(image_path.exists())
            self.window._gallery.remove_photos([photo])
            self.assertTrue(image_path.exists())
            self.assertEqual(self.window._gallery.photos, [])

    def test_batch_panel_builds_gps_job_without_modifying_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "original.jpg"
            Image.new("RGB", (18, 12), color=(70, 120, 170)).save(image_path)
            original_bytes = image_path.read_bytes()
            photo = PhotoRecord(path=image_path)
            self.window._gallery.add_photos([photo])
            self.window._gallery._list.item(0).setSelected(True)

            self.window._batch_panel.latitude.setValue(37.7749)
            self.window._batch_panel.longitude.setValue(-122.4194)
            jobs = self.window._build_batch_jobs()
            self.assertEqual(jobs[0].changes["gps_latitude"], "37.7749")
            self.assertEqual(jobs[0].changes["gps_longitude"], "-122.4194")
            self.assertEqual(len(self.window._batch_panel.OPERATIONS), 9)
            self.assertEqual(image_path.read_bytes(), original_bytes)

    def test_metadata_editor_shows_original_values_and_validates_edits(self) -> None:
        values = {field.key: "" for field in METADATA_FIELDS}
        values["camera_make"] = "Example Camera"
        document = MetadataDocument(Path("metadata-edit.jpg"), values)
        service = MetadataService(backup_directory=Path(tempfile.gettempdir()) / "metadata-test-backups")
        dialog = MetadataEditorDialog(document, service, self.window)
        dialog._modified_fields["image_description"].setText("Coastal trail")
        picked: list[bool] = []
        dialog.pick_gps_requested.connect(lambda: picked.append(True))
        dialog._pick_gps_button.click()
        dialog.set_gps_coordinates(48.5, -123.25)
        self.assertEqual(picked, [True])
        self.assertEqual(dialog._modified_fields["gps_latitude"].text(), "48.5000000")
        self.assertEqual(dialog._modified_fields["gps_longitude"].text(), "-123.2500000")
        self.assertEqual(document.values["gps_latitude"], "")

        self.assertEqual(dialog._original_fields["camera_make"].text(), "Example Camera")
        self.assertEqual(
            service.prepare_changes(document, dialog.changes()).tag_updates[
                "EXIF:ImageDescription"
            ],
            "Coastal trail",
        )

        dialog._modified_fields["gps_latitude"].setText("91")
        dialog._validate_and_accept()
        self.assertNotEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertIn("Latitude", dialog._validation_message.text())

        dialog._modified_fields["gps_latitude"].setText("48.5")
        dialog._validate_and_accept()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        dialog.close()

    def test_map_picker_click_populates_metadata_editor_gps_fields(self) -> None:
        values = {field.key: "" for field in METADATA_FIELDS}
        document = MetadataDocument(Path("map-picked.jpg"), values)
        dialog = MetadataEditorDialog(document, self.window._metadata_service, self.window)
        picker_maps = []

        class _MapStub(QWidget):
            coordinates_selected = Signal(float, float)
            map_ready = Signal()

            def __init__(self, parent=None):
                super().__init__(parent)
                picker_maps.append(self)
                self._ready = False

            def configure_default_source(self, mode, path=None):
                self.configured = (mode, path)

            def set_photos(self, photos, selected):
                self.photos = photos, selected

            def set_edited_location(self, coordinates, zoom=False):
                self.initial_location = coordinates, zoom

        def select_point():
            picker_maps[0].coordinates_selected.emit(14.5995, 120.9842)
            return QDialog.DialogCode.Accepted

        with patch("app.main_window.MapPanel", _MapStub), patch.object(
            QDialog, "exec", autospec=True, side_effect=select_point
        ):
            self.window._pick_metadata_gps(dialog)

        self.assertEqual(dialog._modified_fields["gps_latitude"].text(), "14.5995000")
        self.assertEqual(dialog._modified_fields["gps_longitude"].text(), "120.9842000")
        self.assertEqual(document.values["gps_latitude"], "")
        dialog.close()

    def test_selecting_a_photo_loads_its_metadata_asynchronously(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "select.jpg"
            Image.new("RGB", (16, 12), color=(60, 110, 150)).save(path)
            photo = PhotoRecord(path=path)

            class _MetadataStub:
                def load(self, selected_path):
                    return MetadataDocument(
                        selected_path,
                        {"camera_make": "Sony", "camera_model": "ILCE-7M4"},
                    )

            self.window._metadata_service = _MetadataStub()
            self.window._gallery.add_photos([photo])
            self.window._gallery._items[
                str(path.resolve()).casefold()
            ].setSelected(True)
            self.assertTrue(QThreadPool.globalInstance().waitForDone(5000))
            self.application.processEvents()

            self.assertEqual(
                self.window._inspector._values["camera_make"].text(), "Sony"
            )
            self.assertEqual(
                self.window._inspector._values["camera_model"].text(), "ILCE-7M4"
            )

    def test_metadata_write_keeps_unedited_session_fields(self) -> None:
        captured_at = datetime(2025, 3, 4, 5, 6, 7)
        photo = PhotoRecord(
            path=Path("session-overlay.jpg"),
            captured_at=captured_at,
            latitude=12.5,
            longitude=-45.25,
        )
        values = {field.key: "" for field in METADATA_FIELDS}
        values["image_description"] = "Updated description"
        document = MetadataDocument(photo.path, values)

        MainWindow._sync_photo_summary(photo, document, {"image_description"})

        self.assertEqual(photo.description, "Updated description")
        self.assertEqual(photo.captured_at, captured_at)
        self.assertEqual(photo.latitude, 12.5)
        self.assertEqual(photo.longitude, -45.25)

    def test_apply_and_remove_gps_batch_use_verified_metadata_results(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            photos = []
            for name in ("first.jpg", "second.jpg"):
                image_path = root / name
                Image.new("RGB", (10, 10), color=(90, 130, 170)).save(image_path)
                photos.append(PhotoRecord(path=image_path))

            class _GpsMetadataStub:
                def __init__(self) -> None:
                    self.values: dict[Path, dict[str, str]] = {}
                    self.write_count = 0
                    for photo in photos:
                        self.values[photo.path] = {
                            field.key: "" for field in METADATA_FIELDS
                        }

                def load(self, selected_path: Path) -> MetadataDocument:
                    return MetadataDocument(
                        selected_path,
                        dict(self.values[selected_path]),
                    )

                def write(
                    self,
                    selected_path: Path,
                    _: MetadataDocument,
                    changes: dict[str, str],
                ) -> MetadataWriteResult:
                    self.write_count += 1
                    self.values[selected_path].update(changes)
                    document = self.load(selected_path)
                    return MetadataWriteResult(
                        document,
                        None,
                        tuple(changes),
                    )

                def remove_gps(
                    self,
                    selected_path: Path,
                    _: MetadataDocument,
                ) -> MetadataWriteResult:
                    changes = {
                        key: ""
                        for key in (
                            "gps_latitude",
                            "gps_longitude",
                            "gps_altitude",
                            "gps_direction",
                            "gps_date_stamp",
                            "gps_time_stamp",
                        )
                    }
                    self.values[selected_path].update(changes)
                    return MetadataWriteResult(
                        self.load(selected_path),
                        None,
                        tuple(changes),
                    )

            service = _GpsMetadataStub()
            self.window._metadata_service = service
            self.window._gallery.add_photos(photos)
            self.window._gallery.select_all()
            with patch(
                "app.main_window.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Yes,
            ):
                self.window._apply_gps_coordinates(GPSCoordinates(37.7749, -122.4194))
            self.assertTrue(QThreadPool.globalInstance().waitForDone(5000))
            self.application.processEvents()

            self.assertEqual(service.write_count, 2)
            self.assertEqual(
                [(photo.latitude, photo.longitude) for photo in photos],
                [(37.7749, -122.4194), (37.7749, -122.4194)],
            )

            with patch(
                "app.main_window.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Yes,
            ):
                self.window._remove_gps_coordinates()
            self.assertTrue(QThreadPool.globalInstance().waitForDone(5000))
            self.application.processEvents()

            self.assertEqual(
                [(photo.latitude, photo.longitude) for photo in photos],
                [(None, None), (None, None)],
            )
            self.assertTrue(
                all(
                    not values["gps_latitude"] and not values["gps_longitude"]
                    for values in service.values.values()
                )
            )

    def test_export_writes_session_metadata_csv(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "export.jpg"
            Image.new("RGB", (10, 10), color=(90, 130, 170)).save(image_path)
            self.window._gallery.add_photos(
                [
                    PhotoRecord(
                        path=image_path,
                        camera="CSV Test Camera",
                        latitude=12.5,
                        longitude=-45.25,
                    )
                ]
            )
            destination = Path(directory) / "metadata.csv"
            with (
                patch(
                    "app.main_window.QFileDialog.getSaveFileName",
                    return_value=(str(destination), "CSV files (*.csv)"),
                ),
                patch("app.main_window.QMessageBox.information"),
            ):
                self.window._export_metadata()

            with destination.open(encoding="utf-8-sig", newline="") as file:
                row = next(csv.DictReader(file))
            self.assertEqual(row["file_name"], "export.jpg")
            self.assertEqual(row["camera"], "CSV Test Camera")
            self.assertEqual(row["latitude"], "12.5")
            self.assertEqual(row["longitude"], "-45.25")

    def test_folder_import_runs_in_background_and_ignores_unsupported_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            image_path = folder / "imported.jpg"
            image = Image.new("RGB", (14, 10), color=(100, 145, 190))
            exif = image.getexif()
            exif[271] = "Import Test"
            exif[272] = "Camera"
            image.save(image_path, exif=exif)
            original_bytes = image_path.read_bytes()
            (folder / "notes.txt").write_text("not a photo", encoding="utf-8")

            self.window._start_import([folder])
            self.assertTrue(QThreadPool.globalInstance().waitForDone(5000))
            self.application.processEvents()

            self.assertEqual([photo.path for photo in self.window._gallery.photos], [image_path])
            self.assertEqual(self.window._gallery.photos[0].camera, "Import Test Camera")
            self.assertEqual(image_path.read_bytes(), original_bytes)
            self.assertEqual(self.window._status_label.text().split(" · ")[0], "Imported 1 photo")


if __name__ == "__main__":
    unittest.main()
