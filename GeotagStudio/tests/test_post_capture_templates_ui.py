"""Custom overlay template editing controls."""

from __future__ import annotations

import json
import os
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from app.post_capture import BUILTIN_TEMPLATES, OverlayOptions
from app.ui.post_capture_editor import PostCaptureEditor


class _Settings:
    def __init__(self, initial: dict[str, str]):
        self.values = dict(initial)

    def value(self, key: str, default=None):
        return self.values.get(key, default)

    def setValue(self, key: str, value):
        self.values[key] = value


class _MetadataService:
    exiftool = None


def test_custom_template_can_be_edited_renamed_and_deleted():
    app = QApplication.instance() or QApplication([])
    settings = _Settings({
        "post_capture_templates": json.dumps([{
            "name": "Field Notes",
            "options": OverlayOptions(project_name="Old title").as_dict(),
        }]),
        "map_source": "offline",
    })
    editor = PostCaptureEditor(_MetadataService(), settings)
    editor.template_combo.setCurrentIndex(len(BUILTIN_TEMPLATES))
    assert editor.edit_template_button.isEnabled()
    assert editor.delete_template_button.isEnabled()

    editor.options.project_name = "Updated project"
    with patch("app.ui.post_capture_editor.QInputDialog.getText", return_value=("Site Visit", True)):
        editor._edit_template()

    saved = json.loads(settings.value("post_capture_templates"))
    assert saved == [{"name": "Site Visit", "options": editor.options.as_dict()}]
    assert editor.template_combo.currentData() == "custom:Site Visit"

    with patch(
        "app.ui.post_capture_editor.QMessageBox.question",
        return_value=QMessageBox.StandardButton.Yes,
    ):
        editor._delete_template()

    assert json.loads(settings.value("post_capture_templates")) == []
    assert editor.template_combo.count() == len(BUILTIN_TEMPLATES)
    assert not editor.edit_template_button.isEnabled()
    assert not editor.delete_template_button.isEnabled()
    editor.close()
    app.processEvents()
