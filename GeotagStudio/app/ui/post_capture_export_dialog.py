"""Export options and final rendered-image preview for post-capture editing."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.services.post_capture_export import ExportOptions


class PostCaptureExportDialog(QDialog):
    """Collect output settings and show the exact rendered preview image."""

    def __init__(
        self,
        source: Path,
        preview: QPixmap,
        default_directory: Path,
        batch_count: int = 1,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.source = source
        self.batch_count = batch_count
        self.setWindowTitle("Export flattened photo")
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        preview_label = QLabel()
        preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        preview_label.setMinimumHeight(180)
        preview_label.setPixmap(preview.scaled(480, 240, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        layout.addWidget(preview_label)
        form = QFormLayout()
        self.filename = QLineEdit(f"{source.stem}_geotag.{{ext}}")
        self.filename.setToolTip("For batch export, use {name}, {suffix}, and {ext} placeholders.")
        form.addRow("Output filename", self.filename)
        self.output_directory = QLineEdit(str(default_directory))
        directory_row = QWidget()
        row = QHBoxLayout(directory_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.output_directory, 1)
        browse = QPushButton("Browse…")
        browse.setObjectName("secondaryButton")
        browse.clicked.connect(self._browse)
        row.addWidget(browse)
        form.addRow("Output folder", directory_row)
        self.image_format = QComboBox()
        self.image_format.addItem("JPEG", "JPEG")
        self.image_format.addItem("PNG", "PNG")
        self.image_format.currentIndexChanged.connect(self._format_changed)
        form.addRow("Image format", self.image_format)
        self.quality = QSpinBox()
        self.quality.setRange(20, 100)
        self.quality.setValue(94)
        form.addRow("JPEG quality", self.quality)
        self.resolution = QComboBox()
        self.resolution.addItem("Preserve source/preview dimensions", 0)
        for dimension in (6000, 4096, 2560, 1920, 1280):
            self.resolution.addItem(f"Scale longest edge to {dimension}px", dimension)
        form.addRow("Output resolution", self.resolution)
        self.preserve_metadata = QCheckBox("Copy and verify supported source metadata")
        self.preserve_metadata.setChecked(True)
        self.preserve_metadata.setToolTip("Requires ExifTool. Source EXIF/GPS remain metadata in the exported derivative, independent of visible overlay text.")
        form.addRow(self.preserve_metadata)
        self.suffix = QLineEdit("_geotag")
        form.addRow("Filename suffix for batch export", self.suffix)
        layout.addLayout(form)
        note = QLabel(
            f"{batch_count} photo(s) selected. The original files will remain untouched. "
            "RAW photos export from their embedded preview when Pillow cannot decode the source."
        )
        note.setObjectName("bodyText")
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Export")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._format_changed()

    def _format_changed(self, *_: object) -> None:
        is_jpeg = self.image_format.currentData() == "JPEG"
        self.quality.setEnabled(is_jpeg)
        self._update_filename_extension()

    def _update_filename_extension(self) -> None:
        extension = "jpg" if self.image_format.currentData() == "JPEG" else "png"
        text = self.filename.text()
        if text.endswith(".{ext}"):
            return
        stem = Path(text).stem
        self.filename.setText(f"{stem}.{extension}")

    def _browse(self) -> None:
        current = self.output_directory.text().strip() or str(self.source.parent)
        directory = QFileDialog.getExistingDirectory(self, "Choose output folder", current)
        if directory:
            self.output_directory.setText(directory)

    def export_options(self) -> ExportOptions:
        name = self.filename.text().strip()
        if not name or Path(name).name != name:
            raise ValueError("Enter a valid filename without a folder path.")
        if not self.output_directory.text().strip():
            raise ValueError("Choose an output folder.")
        extension = ".jpg" if self.image_format.currentData() == "JPEG" else ".png"
        return ExportOptions(
            output_directory=Path(self.output_directory.text().strip()),
            image_format=str(self.image_format.currentData()),
            quality=self.quality.value(),
            max_dimension=int(self.resolution.currentData()) or None,
            preserve_metadata=self.preserve_metadata.isChecked(),
            filename_suffix=self.suffix.text().strip(),
        )

    def filename_for(self, source: Path, *, is_batch: bool) -> str:
        extension = "jpg" if self.image_format.currentData() == "JPEG" else "png"
        if is_batch:
            template = self.filename.text().strip()
            if "{name}" not in template:
                template = "{name}{suffix}.{ext}"
            name = template.format(name=source.stem, suffix=self.suffix.text().strip(), ext=extension)
        else:
            name = self.filename.text().strip().replace("{ext}", extension)
        if Path(name).name != name or name in {".", ".."}:
            raise ValueError("Output filename must not contain a folder path.")
        suffix = Path(name).suffix.lower()
        allowed = {".jpg", ".jpeg"} if extension == "jpg" else {".png"}
        if suffix not in allowed:
            name = str(Path(name).with_suffix(f".{extension}")) if suffix else name + "." + extension
        return name
