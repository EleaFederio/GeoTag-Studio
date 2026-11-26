"""Metadata editor date/time picker behavior."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDateTime
from PySide6.QtWidgets import QApplication, QDateTimeEdit, QDialog, QPushButton

from app.services.metadata_service import METADATA_FIELDS, MetadataDocument
from app.ui.metadata_editor_dialog import MetadataEditorDialog


class _MetadataServiceStub:
    def list_backups(self, _path: Path) -> list[Path]:
        return []


def test_date_picker_changes_wall_clock_and_leaves_timezone_offset_untouched():
    app = QApplication.instance() or QApplication([])
    values = {field.key: "" for field in METADATA_FIELDS}
    values["datetime_original"] = "2024-06-01 10:15:30"
    values["offset_time_original"] = "+08:00"
    document = MetadataDocument(Path("date-picker.jpg"), values)
    dialog = MetadataEditorDialog(document, _MetadataServiceStub())

    with patch.object(QDialog, "exec", return_value=QDialog.DialogCode.Accepted), patch.object(
        QDateTimeEdit, "dateTime", return_value=QDateTime(2025, 3, 4, 5, 6, 7)
    ):
        dialog.findChild(QPushButton, "dateTimePicker_datetime_original").click()

    assert dialog.changes()["datetime_original"] == "2025-03-04 05:06:07"
    assert dialog.changes()["offset_time_original"] == "+08:00"
    dialog.close()
    app.processEvents()
