"""Grouped metadata inspector for the currently selected photo."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.photo_manager import PhotoRecord
from app.services.metadata_service import (
    METADATA_FIELDS,
    MetadataDocument,
    MetadataField,
)


class MetadataInspector(QWidget):
    """Display grouped EXIF details and provide access to the metadata editor."""

    edit_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("inspectorPanel")
        self.setMinimumWidth(255)
        self.setMaximumWidth(360)
        self._photos: list[PhotoRecord] = []
        self._metadata: MetadataDocument | None = None
        self._values: dict[str, QLabel] = {}
        self._build_ui()
        self.set_photos([])

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QFrame()
        header.setObjectName("inspectorHeader")
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(17, 18, 17, 16)
        header_layout.setSpacing(4)
        eyebrow = QLabel("PHOTO DETAILS")
        eyebrow.setObjectName("inspectorEyebrow")
        self._title = QLabel("Inspector")
        self._title.setObjectName("inspectorTitle")
        self._file_name = QLabel("Select a photo to inspect its metadata.")
        self._file_name.setObjectName("inspectorFileName")
        self._file_name.setWordWrap(True)
        header_layout.addWidget(eyebrow)
        header_layout.addWidget(self._title)
        header_layout.addWidget(self._file_name)
        layout.addWidget(header)

        scroll = QScrollArea()
        scroll.setObjectName("inspectorScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(17, 13, 17, 17)
        body_layout.setSpacing(12)

        grouped_fields: dict[str, list[MetadataField]] = {}
        for field in METADATA_FIELDS:
            grouped_fields.setdefault(field.category, []).append(field)
        for category, fields in grouped_fields.items():
            section = QFrame()
            section.setObjectName("inspectorSection")
            section_layout = QVBoxLayout(section)
            section_layout.setContentsMargins(0, 0, 0, 0)
            section_layout.setSpacing(7)
            heading = QLabel(category.upper())
            heading.setObjectName("inspectorSectionHeading")
            section_layout.addWidget(heading)
            for field in fields:
                row = QHBoxLayout()
                row.setContentsMargins(0, 0, 0, 0)
                row.setSpacing(8)
                label = QLabel(field.label)
                label.setObjectName("inspectorFieldLabel")
                label.setMinimumWidth(82)
                value = QLabel("—")
                value.setObjectName("inspectorValue")
                value.setWordWrap(True)
                value.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextSelectableByMouse
                )
                row.addWidget(label)
                row.addWidget(value, 1)
                section_layout.addLayout(row)
                self._values[field.key] = value
            body_layout.addWidget(section)

        body_layout.addStretch(1)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)

        self._status = QLabel("Select a photo to load its metadata.")
        self._status.setObjectName("inspectorNote")
        self._status.setWordWrap(True)
        layout.addWidget(self._status)

        self._edit_button = QPushButton("Edit metadata")
        self._edit_button.setObjectName("inspectorEditButton")
        self._edit_button.setToolTip(
            "Edit supported metadata fields; changes are backed up and verified"
        )
        self._edit_button.clicked.connect(self.edit_requested.emit)
        layout.addWidget(self._edit_button)

    def set_photos(self, photos: list[PhotoRecord]) -> None:
        """Reset the detail view when selection changes."""
        self._photos = photos
        self._metadata = None
        for value in self._values.values():
            value.setText("—")

        if not photos:
            self._title.setText("Inspector")
            self._file_name.setText("Select a photo to inspect its metadata.")
            self._status.setText("Select a photo to load its metadata.")
            self._edit_button.setEnabled(False)
            return

        if len(photos) > 1:
            self._title.setText(f"{len(photos)} selected")
            self._file_name.setText(
                "Select one photo to load and edit its complete metadata."
            )
            self._status.setText("Metadata editing applies to one photo at a time.")
            self._edit_button.setEnabled(False)
            return

        self._title.setText("Photo details")
        self._file_name.setText(photos[0].path.name)
        self._status.setText("Loading metadata with ExifTool…")
        self._edit_button.setEnabled(False)

    def set_metadata(self, metadata: MetadataDocument) -> None:
        """Display normalized field values after a successful metadata read."""
        self._metadata = metadata
        for key, value in self._values.items():
            value.setText(metadata.values.get(key) or "—")
        self._status.setText("Metadata loaded · edits are backed up and verified")
        self._edit_button.setEnabled(len(self._photos) == 1)

    def set_metadata_error(self, message: str) -> None:
        """Show a read failure without substituting guessed metadata values."""
        self._metadata = None
        self._status.setText(message)
        self._edit_button.setEnabled(False)

    @property
    def metadata(self) -> MetadataDocument | None:
        """Return the document currently displayed in the inspector."""
        return self._metadata
