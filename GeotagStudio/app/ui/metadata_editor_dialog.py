"""Session-only editor for selected photo metadata."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QDateTime
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from app.photo_manager import PhotoRecord


class MetadataEditorDialog(QDialog):
    """Edit metadata fields in the current library session without writing files."""

    def __init__(
        self, photos: list[PhotoRecord], parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        if not photos:
            raise ValueError("Select at least one photo before editing metadata.")
        self._photos = photos
        self.setWindowTitle(
            "Edit photo metadata"
            if len(photos) == 1
            else f"Edit {len(photos)} selected photos"
        )
        self.setMinimumWidth(420)
        self._text_fields: dict[str, QLineEdit] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)

        notice = QLabel(
            "Changes apply to this open session only. Image files are never modified."
        )
        notice.setObjectName("editorNotice")
        notice.setWordWrap(True)
        layout.addWidget(notice)

        form = QFormLayout()
        form.setContentsMargins(0, 4, 0, 4)
        form.setVerticalSpacing(10)
        form.setHorizontalSpacing(14)

        first = self._photos[0] if len(self._photos) == 1 else None
        for key, label in (
            ("camera", "Camera"),
            ("lens", "Lens"),
            ("aperture", "Aperture"),
            ("shutter_speed", "Shutter speed"),
            ("iso", "ISO"),
            ("focal_length", "Focal length"),
            ("description", "Description"),
            ("copyright", "Copyright"),
        ):
            field = QLineEdit(getattr(first, key, "") if first is not None else "")
            field.setPlaceholderText(
                "Enter a value to apply" if len(self._photos) > 1 else ""
            )
            field.setClearButtonEnabled(True)
            self._text_fields[key] = field
            form.addRow(label, field)

        self._date_checkbox = QCheckBox("Update capture date and time")
        date_value = (
            first.captured_at
            if first is not None and first.captured_at is not None
            else datetime.now()
        )
        self._date_edit = QDateTimeEdit(QDateTime(date_value))
        self._date_edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self._date_edit.setCalendarPopup(True)
        self._date_edit.setEnabled(False)
        self._date_checkbox.toggled.connect(self._date_edit.setEnabled)
        date_row = QVBoxLayout()
        date_row.addWidget(self._date_checkbox)
        date_row.addWidget(self._date_edit)
        form.addRow("Date & time", date_row)

        self._gps_action = QComboBox()
        self._gps_action.addItem("Keep existing GPS", "keep")
        self._gps_action.addItem("Set coordinates", "set")
        self._gps_action.addItem("Remove GPS coordinates", "remove")

        self._latitude = QDoubleSpinBox()
        self._latitude.setRange(-90.0, 90.0)
        self._latitude.setDecimals(6)
        self._latitude.setSuffix("°")
        self._longitude = QDoubleSpinBox()
        self._longitude.setRange(-180.0, 180.0)
        self._longitude.setDecimals(6)
        self._longitude.setSuffix("°")
        if first is not None and first.latitude is not None:
            self._latitude.setValue(first.latitude)
        if first is not None and first.longitude is not None:
            self._longitude.setValue(first.longitude)
        self._latitude.setEnabled(False)
        self._longitude.setEnabled(False)
        self._gps_action.currentIndexChanged.connect(self._update_gps_enabled)

        coordinates = QVBoxLayout()
        coordinates.addWidget(self._gps_action)
        coordinates.addWidget(self._latitude)
        coordinates.addWidget(self._longitude)
        form.addRow("GPS coordinates", coordinates)
        self._update_gps_enabled(self._gps_action.currentIndex())

        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Apply changes")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _update_gps_enabled(self, index: int) -> None:
        enabled = self._gps_action.itemData(index) == "set"
        self._latitude.setEnabled(enabled)
        self._longitude.setEnabled(enabled)

    def apply_to(self, photo: PhotoRecord) -> None:
        """Apply non-empty values and explicitly enabled date/GPS changes."""
        for key, field in self._text_fields.items():
            value = field.text().strip()
            if value:
                setattr(photo, key, value)
        if self._date_checkbox.isChecked():
            photo.captured_at = self._date_edit.dateTime().toPython()
        gps_action = self._gps_action.currentData()
        if gps_action == "set":
            photo.latitude = self._latitude.value()
            photo.longitude = self._longitude.value()
        elif gps_action == "remove":
            photo.latitude = None
            photo.longitude = None

