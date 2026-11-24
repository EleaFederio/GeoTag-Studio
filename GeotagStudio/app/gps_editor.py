"""GPS coordinate validation and controls for the map workspace."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QLocale, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QDoubleValidator
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.photo_manager import PhotoRecord


@dataclass(frozen=True, slots=True)
class GPSCoordinates:
    """Signed decimal GPS coordinates and an optional altitude in metres."""

    latitude: float
    longitude: float
    altitude: float | None = None

    def __post_init__(self) -> None:
        if not math.isfinite(self.latitude) or not -90 <= self.latitude <= 90:
            raise ValueError("Latitude must be a finite value between -90 and 90.")
        if not math.isfinite(self.longitude) or not -180 <= self.longitude <= 180:
            raise ValueError("Longitude must be a finite value between -180 and 180.")
        if self.altitude is not None and not math.isfinite(self.altitude):
            raise ValueError("Altitude must be a finite number.")

    @classmethod
    def from_text(
        cls, latitude: str, longitude: str, altitude: str = ""
    ) -> GPSCoordinates:
        """Parse and validate coordinate text from the GPS editor."""
        try:
            parsed_latitude = float(latitude.strip())
            parsed_longitude = float(longitude.strip())
            parsed_altitude = float(altitude.strip()) if altitude.strip() else None
        except ValueError as error:
            raise ValueError("Enter valid numeric latitude and longitude values.") from error
        return cls(parsed_latitude, parsed_longitude, parsed_altitude)

    @property
    def display(self) -> str:
        """Format coordinates with their derived cardinal references."""
        latitude_reference = "N" if self.latitude >= 0 else "S"
        longitude_reference = "E" if self.longitude >= 0 else "W"
        return (
            f"{latitude_reference} {abs(self.latitude):.6f}°, "
            f"{longitude_reference} {abs(self.longitude):.6f}°"
        )

    def to_metadata_changes(self) -> dict[str, str]:
        """Return explicit MetadataService field values for this location."""
        changes = {
            "gps_latitude": f"{self.latitude:.10g}",
            "gps_longitude": f"{self.longitude:.10g}",
        }
        if self.altitude is not None:
            changes["gps_altitude"] = f"{self.altitude:.10g}"
        return changes


class GpsEditor(QWidget):
    """Coordinate editor with place search, source-photo copy, and batch actions."""

    coordinates_changed = Signal(object)
    coordinates_committed = Signal(object)
    apply_requested = Signal(object)
    remove_requested = Signal()
    copy_requested = Signal(object)
    place_search_requested = Signal(str)
    reverse_geocode_requested = Signal(object)
    zoom_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("gpsEditorPanel")
        self.setMinimumWidth(280)
        self._selected_count = 0
        self._build_ui()
        self._update_actions()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 15, 16, 15)
        layout.setSpacing(12)

        title = QLabel("GPS LOCATION")
        title.setObjectName("sectionHeading")
        layout.addWidget(title)

        self._search_input = QLineEdit()
        self._search_input.setObjectName("gpsSearchInput")
        self._search_input.setPlaceholderText("Search a place name")
        self._search_input.setToolTip(
            "Search once with OpenStreetMap Nominatim; no autocomplete or bulk search"
        )
        self._search_input.returnPressed.connect(self._search_place)
        self._search_button = QPushButton("Search")
        self._search_button.setObjectName("secondaryButton")
        self._search_button.clicked.connect(self._search_place)
        search_row = QHBoxLayout()
        search_row.addWidget(self._search_input, 1)
        search_row.addWidget(self._search_button)
        layout.addLayout(search_row)

        self._address_label = QLabel("Address: —")
        self._address_label.setObjectName("gpsAddress")
        self._address_label.setTextFormat(Qt.TextFormat.PlainText)
        self._address_label.setWordWrap(True)
        layout.addWidget(self._address_label)

        self._coordinate_display = QLabel("No coordinates selected")
        self._coordinate_display.setObjectName("gpsCoordinateDisplay")
        self._coordinate_display.setWordWrap(True)
        self._coordinate_display.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self._coordinate_display)

        form = QFormLayout()
        form.setVerticalSpacing(9)
        self._latitude_input = self._coordinate_input(-90, 90)
        self._longitude_input = self._coordinate_input(-180, 180)
        self._altitude_input = self._coordinate_input(None, None)
        self._altitude_input.setPlaceholderText("Optional, metres")
        self._latitude_input.textChanged.connect(self._coordinates_edited)
        self._longitude_input.textChanged.connect(self._coordinates_edited)
        self._altitude_input.textChanged.connect(self._coordinates_edited)
        self._latitude_input.editingFinished.connect(self._manual_coordinates_committed)
        self._longitude_input.editingFinished.connect(self._manual_coordinates_committed)
        self._altitude_input.editingFinished.connect(self._manual_coordinates_committed)
        form.addRow("Latitude", self._latitude_input)
        form.addRow("Longitude", self._longitude_input)
        form.addRow("Altitude (m)", self._altitude_input)
        layout.addLayout(form)

        self._validation_label = QLabel(
            "Choose a point on the map or enter coordinates."
        )
        self._validation_label.setObjectName("gpsValidationMessage")
        self._validation_label.setTextFormat(Qt.TextFormat.PlainText)
        self._validation_label.setWordWrap(True)
        layout.addWidget(self._validation_label)

        self._address_button = QPushButton("Find address for coordinates")
        self._address_button.setObjectName("subtleButton")
        self._address_button.clicked.connect(self._reverse_geocode)
        layout.addWidget(self._address_button)

        self._zoom_button = QPushButton("Zoom to selected photo")
        self._zoom_button.setObjectName("subtleButton")
        self._zoom_button.clicked.connect(self.zoom_requested.emit)
        layout.addWidget(self._zoom_button)

        copy_heading = QLabel("COPY GPS FROM ANOTHER PHOTO")
        copy_heading.setObjectName("inspectorSectionHeading")
        layout.addWidget(copy_heading)
        copy_row = QHBoxLayout()
        self._source_combo = QComboBox()
        self._source_combo.setObjectName("gpsSourcePhoto")
        self._source_combo.setToolTip("Choose a photo that already has GPS coordinates")
        self._copy_button = QPushButton("Copy GPS")
        self._copy_button.setObjectName("secondaryButton")
        self._copy_button.clicked.connect(self._copy_selected_source)
        copy_row.addWidget(self._source_combo, 1)
        copy_row.addWidget(self._copy_button)
        layout.addLayout(copy_row)

        self._selection_label = QLabel("No target photos selected")
        self._selection_label.setObjectName("bodyText")
        layout.addWidget(self._selection_label)
        actions = QHBoxLayout()
        self._apply_button = QPushButton("Apply GPS")
        self._apply_button.setObjectName("primaryButton")
        self._apply_button.clicked.connect(self._apply_coordinates)
        self._remove_button = QPushButton("Remove GPS")
        self._remove_button.setObjectName("dangerButton")
        self._remove_button.clicked.connect(self.remove_requested.emit)
        actions.addWidget(self._apply_button)
        actions.addWidget(self._remove_button)
        layout.addLayout(actions)
        attribution = QLabel("Place search: OpenStreetMap Nominatim")
        attribution.setObjectName("gpsAttribution")
        attribution.setWordWrap(True)
        layout.addWidget(attribution)
        layout.addStretch(1)

    @staticmethod
    def _coordinate_input(
        minimum: float | None,
        maximum: float | None,
    ) -> QLineEdit:
        field = QLineEdit()
        field.setObjectName("gpsCoordinateInput")
        validator = (
            QDoubleValidator(field)
            if minimum is None or maximum is None
            else QDoubleValidator(minimum, maximum, 8, field)
        )
        validator.setNotation(QDoubleValidator.Notation.StandardNotation)
        validator.setLocale(QLocale.c())
        field.setValidator(validator)
        return field

    @property
    def coordinates(self) -> GPSCoordinates | None:
        """Return the validated coordinate currently entered, if complete."""
        try:
            return GPSCoordinates.from_text(
                self._latitude_input.text(),
                self._longitude_input.text(),
                self._altitude_input.text(),
            )
        except ValueError:
            return None

    def set_coordinates(
        self,
        latitude: float | None,
        longitude: float | None,
        altitude: float | None = None,
        address: str | None = None,
    ) -> None:
        """Set fields from a map click, search result, or selected photo."""
        blockers = [
            QSignalBlocker(self._latitude_input),
            QSignalBlocker(self._longitude_input),
            QSignalBlocker(self._altitude_input),
        ]
        self._latitude_input.setText(
            self._format_coordinate(latitude) if latitude is not None else ""
        )
        self._longitude_input.setText(
            self._format_coordinate(longitude) if longitude is not None else ""
        )
        self._altitude_input.setText(
            self._format_coordinate(altitude) if altitude is not None else ""
        )
        del blockers
        self._coordinates_edited()
        if address is not None:
            self.set_address(address)

    def set_photos(
        self,
        photos: list[PhotoRecord],
        selected_photos: list[PhotoRecord],
    ) -> None:
        """Update target count and available library sources with GPS coordinates."""
        self._selected_count = len(selected_photos)
        self._selection_label.setText(
            f"{self._selected_count} target photo(s) selected"
            if self._selected_count
            else "Select target photos in the Photo Library"
        )
        self._source_combo.clear()
        selected_paths = {str(photo.path.resolve()).casefold() for photo in selected_photos}
        sources = [
            photo
            for photo in photos
            if photo.latitude is not None and photo.longitude is not None
            and str(photo.path.resolve()).casefold() not in selected_paths
        ]
        for photo in sources:
            self._source_combo.addItem(photo.path.name, str(photo.path))
        self._copy_button.setEnabled(bool(sources))
        self._update_actions()

    def set_address(self, address: str) -> None:
        """Display a reverse-geocoded address without changing coordinates."""
        self._address_label.setText(f"Address: {address or '—'}")

    def set_location_status(self, message: str, is_error: bool = False) -> None:
        """Show place-search or reverse-geocoding status."""
        self._validation_label.setText(message)
        self._validation_label.setProperty("error", is_error)
        self._validation_label.style().unpolish(self._validation_label)
        self._validation_label.style().polish(self._validation_label)

    def _coordinates_edited(self, *_: object) -> None:
        self.set_address("")
        latitude_text = self._latitude_input.text().strip()
        longitude_text = self._longitude_input.text().strip()
        coordinates = self.coordinates
        if not latitude_text and not longitude_text:
            self._coordinate_display.setText("No coordinates selected")
            self._validation_label.setText(
                "Choose a point on the map or enter coordinates."
            )
            self._validation_label.setProperty("error", False)
            self._validation_label.style().unpolish(self._validation_label)
            self._validation_label.style().polish(self._validation_label)
            self.coordinates_changed.emit(None)
        elif coordinates is None:
            self._coordinate_display.setText("Enter valid latitude and longitude.")
            self._validation_label.setText(
                "Enter both coordinates. Latitude: -90 to 90; longitude: -180 to 180."
            )
            self._validation_label.setProperty("error", True)
            self._validation_label.style().unpolish(self._validation_label)
            self._validation_label.style().polish(self._validation_label)
            self.coordinates_changed.emit(None)
        else:
            self._coordinate_display.setText(coordinates.display)
            self._validation_label.setText("Coordinates are valid.")
            self._validation_label.setProperty("error", False)
            self._validation_label.style().unpolish(self._validation_label)
            self._validation_label.style().polish(self._validation_label)
            self.coordinates_changed.emit(coordinates)
        self._update_actions()

    def _manual_coordinates_committed(self) -> None:
        coordinates = self.coordinates
        if coordinates is not None:
            self.coordinates_committed.emit(coordinates)

    def _search_place(self) -> None:
        query = self._search_input.text().strip()
        if not query:
            self.set_location_status("Enter a place name to search.", is_error=True)
            return
        self.set_location_status("Searching OpenStreetMap…")
        self.place_search_requested.emit(query)

    def _copy_selected_source(self) -> None:
        source = self._source_combo.currentData()
        if source:
            self.copy_requested.emit(Path(str(source)))

    def _apply_coordinates(self) -> None:
        coordinates = self.coordinates
        if coordinates is not None and self._selected_count:
            self.apply_requested.emit(coordinates)

    def _update_actions(self) -> None:
        self._apply_button.setEnabled(
            self._selected_count > 0 and self.coordinates is not None
        )
        self._remove_button.setEnabled(self._selected_count > 0)
        self._zoom_button.setEnabled(
            self._selected_count > 0 and self.coordinates is not None
        )
        self._address_button.setEnabled(self.coordinates is not None)

    def _reverse_geocode(self) -> None:
        coordinates = self.coordinates
        if coordinates is not None:
            self.set_location_status("Looking up the nearest address…")
            self.reverse_geocode_requested.emit(coordinates)

    @staticmethod
    def _format_coordinate(value: float) -> str:
        return f"{value:.8f}".rstrip("0").rstrip(".") or "0"
