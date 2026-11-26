"""Controls and status view for photo batch operations."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHeaderView,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.photo_manager import PhotoRecord


class BatchProcessingPanel(QWidget):
    """Batch operation form, per-photo coordinates, progress, and log."""

    process_requested = Signal()
    cancel_requested = Signal()
    retry_requested = Signal()
    report_requested = Signal()
    history_requested = Signal()
    recovery_requested = Signal()
    output_browse_requested = Signal()
    operation_changed = Signal(str)

    OPERATIONS = (
        ("gps_same", "Apply same GPS location"),
        ("gps_per_photo", "Apply different GPS locations per photo"),
        ("date_time", "Apply date/time correction"),
        ("copyright", "Set copyright"),
        ("description", "Set description"),
        ("keywords", "Set keywords"),
        ("copy_metadata", "Copy metadata from another photo"),
        ("remove_gps", "Remove GPS information"),
        ("export", "Export unchanged copies"),
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("batchProcessingPanel")
        self._photos: list[PhotoRecord] = []
        self._selected: list[PhotoRecord] = []
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        card = QFrame()
        card.setObjectName("pageCard")
        body = QVBoxLayout(card)
        body.setContentsMargins(20, 18, 20, 18)
        body.setSpacing(10)
        title = QLabel("Batch Processing")
        title.setObjectName("cardTitleLarge")
        body.addWidget(title)
        description = QLabel(
            "Run verified metadata changes on large selections in the background. "
            "Each file is backed up before writing; export mode keeps source photos intact."
        )
        description.setWordWrap(True)
        description.setObjectName("bodyText")
        body.addWidget(description)

        self.operation_combo = QComboBox()
        self.operation_combo.setObjectName("batchOperation")
        for key, label in self.OPERATIONS:
            self.operation_combo.addItem(label, key)
        self.operation_combo.currentIndexChanged.connect(self._operation_changed)
        operation_form = QFormLayout()
        operation_form.addRow("Operation", self.operation_combo)
        body.addLayout(operation_form)

        self.operation_stack = QStackedWidget()
        self._build_gps_same_page()
        self._build_gps_per_photo_page()
        self._build_datetime_page()
        self._build_text_page("copyright", "Copyright")
        self._build_text_page("description", "Description")
        self._build_text_page("keywords", "Keywords (one per line)", multiline=True)
        self._build_copy_page()
        self._build_simple_page("GPS information will be removed from each selected photo.")
        self._build_simple_page("Selected photos will be copied without metadata changes.")
        body.addWidget(self.operation_stack)

        self.output_enabled = QCheckBox("Export results to a separate output directory")
        self.output_enabled.setObjectName("batchOutputEnabled")
        self.output_enabled.toggled.connect(self._update_process_enabled)
        self.output_path = QLineEdit()
        self.output_path.setObjectName("batchOutputPath")
        self.output_path.setReadOnly(True)
        self.output_path.setPlaceholderText("Choose an output directory")
        self.output_browse_button = QPushButton("Choose…")
        self.output_browse_button.setObjectName("secondaryButton")
        self.output_browse_button.clicked.connect(self.output_browse_requested.emit)
        output_row = QHBoxLayout()
        output_row.addWidget(self.output_path, 1)
        output_row.addWidget(self.output_browse_button)
        body.addWidget(self.output_enabled)
        body.addLayout(output_row)

        self.selection_label = QLabel("Select photos in the Photo Library.")
        self.selection_label.setObjectName("bodyText")
        body.addWidget(self.selection_label)
        self.process_button = QPushButton("Start batch")
        self.process_button.setObjectName("primaryButton")
        self.process_button.clicked.connect(self.process_requested.emit)
        body.addWidget(self.process_button, 0, Qt.AlignmentFlag.AlignLeft)
        root.addWidget(card)

        status = QFrame()
        status.setObjectName("pageCard")
        status_layout = QVBoxLayout(status)
        status_layout.setContentsMargins(18, 14, 18, 14)
        status_layout.setSpacing(8)
        self.progress = QProgressBar()
        self.progress.setObjectName("batchProgress")
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        status_layout.addWidget(self.progress)
        self.counts_label = QLabel("Completed: 0  ·  Failed: 0  ·  Remaining: 0")
        self.counts_label.setObjectName("bodyText")
        status_layout.addWidget(self.counts_label)
        actions = QHBoxLayout()
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setObjectName("secondaryButton")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_requested.emit)
        self.retry_button = QPushButton("Retry failed / remaining")
        self.retry_button.setObjectName("secondaryButton")
        self.retry_button.setEnabled(False)
        self.retry_button.clicked.connect(self.retry_requested.emit)
        self.report_button = QPushButton("Save processing report…")
        self.report_button.setObjectName("secondaryButton")
        self.report_button.setEnabled(False)
        self.report_button.clicked.connect(self.report_requested.emit)
        self.history_button = QPushButton("Edit history…")
        self.history_button.setObjectName("secondaryButton")
        self.history_button.clicked.connect(self.history_requested.emit)
        self.recovery_button = QPushButton("Recover interrupted edits…")
        self.recovery_button.setObjectName("secondaryButton")
        self.recovery_button.clicked.connect(self.recovery_requested.emit)
        actions.addWidget(self.cancel_button)
        actions.addWidget(self.retry_button)
        actions.addWidget(self.report_button)
        actions.addWidget(self.history_button)
        actions.addWidget(self.recovery_button)
        actions.addStretch(1)
        status_layout.addLayout(actions)
        self.log = QPlainTextEdit()
        self.log.setObjectName("batchLog")
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(5000)
        self.log.setPlaceholderText("Per-file results and cancellation status will appear here.")
        status_layout.addWidget(self.log)
        root.addWidget(status, 1)
        self._update_process_enabled()

    def _build_gps_same_page(self) -> None:
        page = QWidget()
        form = QFormLayout(page)
        self.latitude = self._coordinate_input(-90, 90)
        self.longitude = self._coordinate_input(-180, 180)
        form.addRow("Latitude", self.latitude)
        form.addRow("Longitude", self.longitude)
        self.operation_stack.addWidget(page)

    def _build_gps_per_photo_page(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        note = QLabel("Edit the coordinates in each selected photo's row.")
        note.setObjectName("bodyText")
        layout.addWidget(note)
        self.coordinates_table = QTableWidget(0, 3)
        self.coordinates_table.setObjectName("batchCoordinatesTable")
        self.coordinates_table.setHorizontalHeaderLabels(("Photo", "Latitude", "Longitude"))
        self.coordinates_table.horizontalHeader().setStretchLastSection(True)
        self.coordinates_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        self.coordinates_table.setMinimumHeight(130)
        layout.addWidget(self.coordinates_table)
        self.operation_stack.addWidget(page)

    def _build_datetime_page(self) -> None:
        page = QWidget()
        form = QFormLayout(page)
        self.date_hours = self._delta_input()
        self.date_minutes = self._delta_input()
        self.date_seconds = self._delta_input()
        form.addRow("Add / subtract hours", self.date_hours)
        form.addRow("Add / subtract minutes", self.date_minutes)
        form.addRow("Add / subtract seconds", self.date_seconds)
        self.set_exact_timestamp = QCheckBox("Set all three date fields to one wall-clock time")
        self.exact_timestamp = QDateTimeEdit()
        self.exact_timestamp.setCalendarPopup(True)
        self.exact_timestamp.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.exact_timestamp.setDateTime(datetime.now())
        self.exact_timestamp.setEnabled(False)
        self.set_exact_timestamp.toggled.connect(self.exact_timestamp.setEnabled)
        self.set_exact_timestamp.toggled.connect(self._set_delta_controls_enabled)
        form.addRow(self.set_exact_timestamp)
        form.addRow("Local date and time", self.exact_timestamp)
        self.date_timezone_enabled = QCheckBox("Set explicit EXIF UTC offset")
        self.date_timezone_offset = QLineEdit()
        self.date_timezone_offset.setPlaceholderText("e.g. +08:00 or -05:30")
        self.date_timezone_offset.setEnabled(False)
        self.date_timezone_enabled.toggled.connect(self.date_timezone_offset.setEnabled)
        form.addRow(self.date_timezone_enabled)
        form.addRow("Timezone offset (no clock conversion)", self.date_timezone_offset)
        self.operation_stack.addWidget(page)

    def _set_delta_controls_enabled(self, exact: bool) -> None:
        for control in (self.date_hours, self.date_minutes, self.date_seconds):
            control.setEnabled(not exact)

    def _build_text_page(self, key: str, label: str, multiline: bool = False) -> None:
        page = QWidget()
        form = QFormLayout(page)
        if multiline:
            field = QPlainTextEdit()
            field.setMaximumHeight(100)
        else:
            field = QLineEdit()
        setattr(self, f"{key}_input", field)
        form.addRow(label, field)
        self.operation_stack.addWidget(page)

    def _build_copy_page(self) -> None:
        page = QWidget()
        form = QFormLayout(page)
        self.copy_source = QComboBox()
        self.copy_source.setObjectName("batchMetadataSource")
        form.addRow("Copy metadata from", self.copy_source)
        self.operation_stack.addWidget(page)

    def _build_simple_page(self, message: str) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        label = QLabel(message)
        label.setWordWrap(True)
        label.setObjectName("bodyText")
        layout.addWidget(label)
        self.operation_stack.addWidget(page)

    @staticmethod
    def _coordinate_input(minimum: float, maximum: float) -> QDoubleSpinBox:
        field = QDoubleSpinBox()
        field.setRange(minimum, maximum)
        field.setDecimals(7)
        field.setSingleStep(0.0001)
        field.setKeyboardTracking(False)
        return field

    @staticmethod
    def _delta_input() -> QSpinBox:
        field = QSpinBox()
        field.setRange(-9999, 9999)
        field.setKeyboardTracking(False)
        return field

    def _operation_changed(self, index: int) -> None:
        self.operation_stack.setCurrentIndex(index)
        self.operation_changed.emit(str(self.operation_combo.currentData()))

    @property
    def operation(self) -> str:
        return str(self.operation_combo.currentData())

    def set_photos(self, photos: list[PhotoRecord], selected: list[PhotoRecord]) -> None:
        self._photos = list(photos)
        self._selected = list(selected)
        self.selection_label.setText(
            f"{len(selected)} selected photo(s) · changes are processed independently"
            if selected else "Select photos in the Photo Library."
        )
        self.coordinates_table.setRowCount(len(selected))
        selected_paths = {str(photo.path.resolve()).casefold() for photo in selected}
        for row, photo in enumerate(selected):
            key_item = QTableWidgetItem(photo.path.name)
            key_item.setData(Qt.ItemDataRole.UserRole, str(photo.path))
            key_item.setFlags(key_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.coordinates_table.setItem(row, 0, key_item)
            self.coordinates_table.setItem(
                row, 1, QTableWidgetItem("" if photo.latitude is None else str(photo.latitude))
            )
            self.coordinates_table.setItem(
                row, 2, QTableWidgetItem("" if photo.longitude is None else str(photo.longitude))
            )
        self.copy_source.clear()
        for photo in photos:
            if str(photo.path.resolve()).casefold() not in selected_paths:
                self.copy_source.addItem(photo.path.name, str(photo.path))
        self._update_process_enabled()

    def selected_photos(self) -> list[PhotoRecord]:
        return list(self._selected)

    def coordinates_by_path(self) -> dict[str, tuple[str, str]]:
        values: dict[str, tuple[str, str]] = {}
        for row in range(self.coordinates_table.rowCount()):
            path_item = self.coordinates_table.item(row, 0)
            latitude = self.coordinates_table.item(row, 1)
            longitude = self.coordinates_table.item(row, 2)
            if path_item is not None:
                values[str(path_item.data(Qt.ItemDataRole.UserRole))] = (
                    latitude.text().strip() if latitude else "",
                    longitude.text().strip() if longitude else "",
                )
        return values

    def set_output_directory(self, path: Path | None) -> None:
        self.output_path.setText(str(path) if path else "")
        self._update_process_enabled()

    def set_running(self, running: bool) -> None:
        self._running = running
        self._update_process_enabled()
        self.cancel_button.setEnabled(running)

    def set_progress(self, completed: int, total: int, failed: int) -> None:
        self.progress.setRange(0, max(1, total))
        self.progress.setValue(completed)
        remaining = max(0, total - completed)
        self.counts_label.setText(
            f"Completed: {max(0, completed - failed)}  ·  Failed: {failed}  ·  Remaining: {remaining}"
        )

    def add_log(self, message: str) -> None:
        self.log.appendPlainText(message)

    def set_retry_available(self, available: bool) -> None:
        self.retry_button.setEnabled(available)

    def set_report_available(self, available: bool) -> None:
        self.report_button.setEnabled(available)

    def _update_process_enabled(self) -> None:
        has_output = not self.output_enabled.isChecked() or bool(self.output_path.text().strip())
        self.process_button.setEnabled(
            not getattr(self, "_running", False) and bool(self._selected) and has_output
        )
        controls_enabled = not getattr(self, "_running", False)
        self.operation_combo.setEnabled(controls_enabled)
        self.operation_stack.setEnabled(controls_enabled)
        self.output_enabled.setEnabled(controls_enabled)
        self.output_path.setEnabled(controls_enabled and self.output_enabled.isChecked())
        self.output_browse_button.setEnabled(controls_enabled and self.output_enabled.isChecked())
