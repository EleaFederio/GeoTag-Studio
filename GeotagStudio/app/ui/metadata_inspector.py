"""Right-side metadata inspector for selected photos."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.photo_manager import PhotoRecord


class MetadataInspector(QWidget):
    """Display photo details and provide an actionable metadata editor."""

    edit_requested = Signal()

    _FIELD_SPECS = (
        ("camera", "Camera"),
        ("lens", "Lens"),
        ("exposure", "Exposure"),
        ("captured_at", "Date & time"),
        ("gps", "GPS coordinates"),
        ("description", "Description"),
        ("copyright", "Copyright"),
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("inspectorPanel")
        self.setMinimumWidth(255)
        self.setMaximumWidth(320)
        self._values: dict[str, QLabel] = {}
        self._photos: list[PhotoRecord] = []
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
        body_layout.setSpacing(14)

        for key, title in self._FIELD_SPECS:
            section = QFrame()
            section.setObjectName("inspectorSection")
            section_layout = QVBoxLayout(section)
            section_layout.setContentsMargins(0, 0, 0, 0)
            section_layout.setSpacing(6)

            heading = QLabel(title.upper())
            heading.setObjectName("inspectorSectionHeading")
            value = QLabel("—")
            value.setObjectName("inspectorValue")
            value.setWordWrap(True)
            value.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )

            section_layout.addWidget(heading)
            section_layout.addWidget(value)
            body_layout.addWidget(section)
            self._values[key] = value

        body_layout.addStretch(1)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)

        self._session_note = QLabel("Session-only edits · originals are unchanged")
        self._session_note.setObjectName("inspectorNote")
        self._session_note.setWordWrap(True)
        layout.addWidget(self._session_note)

        self._edit_button = QPushButton("Edit metadata")
        self._edit_button.setObjectName("inspectorEditButton")
        self._edit_button.clicked.connect(self.edit_requested.emit)
        layout.addWidget(self._edit_button)

    def set_photos(self, photos: list[PhotoRecord]) -> None:
        """Display a record, a mixed selection, or the empty inspector state."""
        self._photos = photos
        if not photos:
            self._title.setText("Inspector")
            self._file_name.setText("Select a photo to inspect its metadata.")
            for value in self._values.values():
                value.setText("—")
            self._edit_button.setEnabled(False)
            return

        if len(photos) == 1:
            photo = photos[0]
            self._title.setText("Photo details")
            self._file_name.setText(photo.path.name)
        else:
            self._title.setText(f"{len(photos)} selected")
            self._file_name.setText("Shared fields can be applied to this selection.")

        common_values = {
            "camera": lambda photo: photo.camera,
            "lens": lambda photo: photo.lens,
            "exposure": lambda photo: " · ".join(
                value
                for value in (
                    photo.aperture,
                    photo.shutter_speed,
                    f"ISO {photo.iso}" if photo.iso else "",
                    photo.focal_length,
                )
                if value
            )
            or "—",
            "captured_at": lambda photo: photo.display_capture_date,
            "gps": lambda photo: photo.gps_status,
            "description": lambda photo: photo.description or "—",
            "copyright": lambda photo: photo.copyright or "—",
        }
        for key, value_for_photo in common_values.items():
            values = [value_for_photo(photo) for photo in photos]
            self._values[key].setText(
                values[0]
                if all(value == values[0] for value in values)
                else "Multiple values"
            )
        self._edit_button.setEnabled(True)
