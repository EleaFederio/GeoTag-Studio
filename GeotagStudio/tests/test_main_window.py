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
    QMimeData,
    QPoint,
    QPointF,
    QSettings,
    QThreadPool,
    QUrl,
    Qt,
)
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QApplication

from app.main_window import MainWindow
from app.photo_manager import PhotoRecord
from app.ui.metadata_editor_dialog import MetadataEditorDialog
from app.ui.photo_gallery import PhotoGallery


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
        self.window = MainWindow()

    def tearDown(self) -> None:
        self.window.close()

    def test_dashboard_is_selected_on_startup(self) -> None:
        self.assertEqual(self.window._page_title.text(), "Your workspace")
        self.assertTrue(self.window._navigation_buttons["dashboard"].isChecked())

    def test_all_nine_navigation_items_select_their_pages(self) -> None:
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

    def test_unknown_page_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "Unknown page: missing"):
            self.window.navigate_to("missing")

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

    def test_batch_gps_and_date_updates_do_not_change_source_image(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "original.jpg"
            Image.new("RGB", (18, 12), color=(70, 120, 170)).save(image_path)
            original_bytes = image_path.read_bytes()
            photo = PhotoRecord(path=image_path)
            self.window._gallery.add_photos([photo])
            self.window._gallery._list.item(0).setSelected(True)

            self.window._batch_latitude.setValue(37.7749)
            self.window._batch_longitude.setValue(-122.4194)
            self.window._apply_batch_gps()
            self.window._date_time_edit.setDateTime(
                QDateTime.fromString(
                    "2025-03-04 05:06:07", "yyyy-MM-dd HH:mm:ss"
                )
            )
            self.window._apply_capture_date()

            self.assertAlmostEqual(photo.latitude or 0, 37.7749)
            self.assertAlmostEqual(photo.longitude or 0, -122.4194)
            self.assertEqual(photo.display_capture_date, "2025-03-04 05:06")
            self.assertEqual(image_path.read_bytes(), original_bytes)

    def test_metadata_editor_applies_explicit_session_only_changes(self) -> None:
        photo = PhotoRecord(path=Path("metadata-edit.jpg"))
        dialog = MetadataEditorDialog([photo], self.window)
        dialog._text_fields["description"].setText("Coastal trail")
        dialog._gps_action.setCurrentIndex(1)
        dialog._latitude.setValue(48.5)
        dialog._longitude.setValue(-123.25)
        dialog._date_checkbox.setChecked(True)
        dialog._date_edit.setDateTime(
            QDateTime.fromString("2024-07-08 09:10:11", "yyyy-MM-dd HH:mm:ss")
        )

        dialog.apply_to(photo)

        self.assertEqual(photo.description, "Coastal trail")
        self.assertEqual(photo.gps_status, "48.50000, -123.25000")
        self.assertEqual(photo.display_capture_date, "2024-07-08 09:10")
        dialog.close()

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
