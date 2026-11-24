"""Tests for the application shell and navigation."""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.main_window import MainWindow


class MainWindowTests(unittest.TestCase):
    """Verify navigation updates the workspace and emits its signal."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.window = MainWindow()

    def tearDown(self) -> None:
        self.window.close()

    def test_overview_is_selected_on_startup(self) -> None:
        self.assertEqual(self.window._page_title.text(), "Your workspace")
        self.assertTrue(self.window._navigation_buttons["overview"].isChecked())

    def test_navigation_updates_heading_and_emits_page_identifier(self) -> None:
        emitted_pages: list[str] = []
        self.window.navigation_changed.connect(emitted_pages.append)

        self.window.navigate_to("map")

        self.assertEqual(self.window._page_title.text(), "Photo map")
        self.assertEqual(emitted_pages, ["map"])
        self.assertTrue(self.window._navigation_buttons["map"].isChecked())

    def test_unknown_page_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "Unknown page: missing"):
            self.window.navigate_to("missing")


if __name__ == "__main__":
    unittest.main()
