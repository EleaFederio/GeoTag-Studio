"""Validated editor for metadata read from an image by ExifTool."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QDateTime, Signal
from PySide6.QtWidgets import (
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.services.metadata_service import (
    METADATA_FIELDS,
    MetadataDocument,
    MetadataService,
    MetadataValidationError,
)


class MetadataEditorDialog(QDialog):
    """Edit one photo's fields while showing both original and proposed values."""

    restore_requested = Signal()
    pick_gps_requested = Signal()

    def __init__(
        self,
        metadata: MetadataDocument,
        metadata_service: MetadataService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.metadata_service = metadata_service
        self.metadata = metadata
        self._original_fields: dict[str, QLineEdit | QPlainTextEdit] = {}
        self._modified_fields: dict[str, QLineEdit | QPlainTextEdit] = {}
        self.setWindowTitle(f"Edit metadata · {metadata.path.name}")
        self.setMinimumSize(820, 650)
        self.resize(960, 760)
        self._build_ui()
        self.set_metadata(metadata)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)

        notice = QLabel(
            "Only changed fields will be written. A backup is created before "
            "each save, then ExifTool verifies the result. JPEG image data is "
            "not recompressed."
        )
        notice.setObjectName("editorNotice")
        notice.setWordWrap(True)
        layout.addWidget(notice)

        scroll = QScrollArea()
        scroll.setObjectName("metadataEditorScroll")
        scroll.setWidgetResizable(True)
        content = QWidget()
        grid = QGridLayout(content)
        grid.setContentsMargins(4, 4, 4, 8)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)
        grid.addWidget(QLabel("FIELD"), 0, 0)
        grid.addWidget(QLabel("ORIGINAL VALUE"), 0, 1)
        grid.addWidget(QLabel("MODIFIED VALUE"), 0, 2)

        row = 1
        current_category = ""
        for field in METADATA_FIELDS:
            if field.category != current_category:
                heading = QLabel(field.category.upper())
                heading.setObjectName("inspectorSectionHeading")
                grid.addWidget(heading, row, 0, 1, 3)
                row += 1
                current_category = field.category

            label = QLabel(field.label)
            label.setObjectName("inspectorFieldLabel")
            original_widget = self._new_field_widget(field.multiline, read_only=True)
            modified_widget = self._new_field_widget(field.multiline, read_only=False)
            self._original_fields[field.key] = original_widget
            self._modified_fields[field.key] = modified_widget
            grid.addWidget(label, row, 0)
            grid.addWidget(original_widget, row, 1)
            if field.key in {"datetime_original", "create_date", "modify_date"}:
                editor_row = QWidget()
                editor_layout = QHBoxLayout(editor_row)
                editor_layout.setContentsMargins(0, 0, 0, 0)
                editor_layout.setSpacing(6)
                editor_layout.addWidget(modified_widget, 1)
                picker = QPushButton("Pick…")
                picker.setObjectName(f"dateTimePicker_{field.key}")
                picker.setToolTip(f"Choose the date and time for {field.label}")
                picker.clicked.connect(
                    lambda _checked=False, key=field.key: self._open_date_time_picker(key)
                )
                editor_layout.addWidget(picker)
                grid.addWidget(editor_row, row, 2)
            else:
                grid.addWidget(modified_widget, row, 2)
            row += 1

        scroll.setWidget(content)
        layout.addWidget(scroll, 1)

        self._validation_message = QLabel()
        self._validation_message.setObjectName("metadataValidationMessage")
        self._validation_message.setWordWrap(True)
        layout.addWidget(self._validation_message)

        actions = QGridLayout()
        self._pick_gps_button = QPushButton("Pick GPS from map…")
        self._pick_gps_button.setObjectName("secondaryButton")
        self._pick_gps_button.setToolTip(
            "Choose a point on the map and fill the modified latitude and longitude fields"
        )
        self._pick_gps_button.clicked.connect(self.pick_gps_requested.emit)
        actions.addWidget(self._pick_gps_button, 0, 1)
        self._restore_button = QPushButton("Restore newest backup")
        self._restore_button.setObjectName("secondaryButton")
        self._restore_button.clicked.connect(self.restore_requested.emit)
        actions.addWidget(self._restore_button, 0, 0)
        actions.setColumnStretch(2, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        if save_button is None:
            raise RuntimeError("The metadata editor save button could not be created.")
        self._save_button = save_button
        self._save_button.setText("Save metadata")
        self._save_button.clicked.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        actions.addWidget(buttons, 0, 3)
        layout.addLayout(actions)

    def set_gps_coordinates(self, latitude: float, longitude: float) -> None:
        """Set proposed GPS coordinates without writing metadata to the photo."""
        self._modified_fields["gps_latitude"].setText(f"{latitude:.7f}")
        self._modified_fields["gps_longitude"].setText(f"{longitude:.7f}")
        self._validation_message.setText(
            "Map location selected. Save metadata to apply it to this photo."
        )

    @staticmethod
    def _new_field_widget(multiline: bool, read_only: bool) -> QLineEdit | QPlainTextEdit:
        if multiline:
            field = QPlainTextEdit()
            field.setMaximumHeight(66)
            field.setReadOnly(read_only)
            return field
        field = QLineEdit()
        field.setReadOnly(read_only)
        if read_only:
            field.setPlaceholderText("(not set)")
        return field

    def changes(self) -> dict[str, str]:
        """Return the proposed value for every supported editor field."""
        values: dict[str, str] = {}
        for key, field in self._modified_fields.items():
            if isinstance(field, QPlainTextEdit):
                values[key] = field.toPlainText()
            else:
                values[key] = field.text()
        return values

    def set_defaults(self, defaults: dict[str, str]) -> None:
        """Prefill empty editable fields as suggestions; saving remains explicit."""
        for key, value in defaults.items():
            field = self._modified_fields.get(key)
            if field is not None and not self.metadata.values.get(key, "").strip() and value:
                self._set_field_text(field, value)

    def set_metadata(self, metadata: MetadataDocument) -> None:
        """Refresh original and modified columns after loading or restoring."""
        self.metadata = metadata
        self.setWindowTitle(f"Edit metadata · {metadata.path.name}")
        for key, original_widget in self._original_fields.items():
            value = metadata.values.get(key, "")
            self._set_field_text(original_widget, value)
            self._set_field_text(self._modified_fields[key], value)
        backups = self.metadata_service.list_backups(metadata.path)
        self._restore_button.setEnabled(bool(backups))
        self._restore_button.setText(
            f"Restore newest backup ({len(backups)})"
            if backups
            else "No backups available"
        )
        self._validation_message.clear()

    def _open_date_time_picker(self, key: str) -> None:
        """Choose one EXIF wall-clock timestamp without timezone conversion."""
        field = self._modified_fields[key]
        raw = field.text().strip() if isinstance(field, QLineEdit) else ""
        try:
            initial = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            initial = datetime.now().replace(microsecond=0)
        picker = QDialog(self)
        picker.setWindowTitle("Choose date and time")
        picker_layout = QVBoxLayout(picker)
        picker_layout.addWidget(QLabel(
            "Set the EXIF wall-clock value. The timezone offset is edited separately."
        ))
        editor = QDateTimeEdit(QDateTime(initial.year, initial.month, initial.day,
                                         initial.hour, initial.minute, initial.second))
        editor.setObjectName("metadataDateTimePicker")
        editor.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        editor.setCalendarPopup(True)
        picker_layout.addWidget(editor)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(picker.accept)
        buttons.rejected.connect(picker.reject)
        picker_layout.addWidget(buttons)
        if picker.exec() == QDialog.DialogCode.Accepted:
            # Format the selected wall-clock components directly; do not convert
            # through UTC or apply the operating system's timezone offset.
            field.setText(editor.dateTime().toString("yyyy-MM-dd HH:mm:ss"))
            self._validation_message.setText(
                "Date/time updated in the modified value. Save metadata to apply it."
            )

    @staticmethod
    def _set_field_text(field: QLineEdit | QPlainTextEdit, value: str) -> None:
        if isinstance(field, QPlainTextEdit):
            field.setPlainText(value)
        else:
            field.setText(value)

    def _validate_and_accept(self) -> None:
        try:
            self.metadata_service.prepare_changes(self.metadata, self.changes())
        except MetadataValidationError as error:
            self._validation_message.setText(str(error))
            return
        self.accept()
