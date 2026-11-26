"""Post-capture overlay workspace integrated with GeoTag Studio services."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QObject, QRunnable, QSignalBlocker, QThreadPool, QTimer, Qt, QSettings, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
    QInputDialog,
)

from app.photo_manager import PhotoManager, PhotoRecord
from app.post_capture import BUILTIN_TEMPLATES, OverlayOptions, apply_template
from app.services.image_renderer import ImageRenderer, RenderedFrame
from app.services.metadata_service import MetadataError, MetadataService
from app.services.static_map_service import StaticMapService
from app.ui.overlay_canvas import OverlayCanvas
from app.ui.post_capture_export_dialog import PostCaptureExportDialog

logger = logging.getLogger(__name__)

_CONTENT_FIELDS = (
    ("show_date", "Date"), ("show_time", "Time"), ("show_timezone", "Timezone"),
    ("show_address", "Address"), ("show_coordinates", "Latitude / longitude"),
    ("show_altitude", "Altitude"), ("show_direction", "GPS direction"),
    ("show_camera_make", "Camera make"), ("show_camera_model", "Camera model"),
    ("show_lens", "Lens"), ("show_iso", "ISO"), ("show_aperture", "Aperture"),
    ("show_shutter", "Shutter speed"), ("show_focal_length", "Focal length"),
    ("show_project", "Project name"), ("show_photographer", "Photographer"),
    ("show_description", "Description"), ("show_custom_text", "Custom text lines"),
    ("show_map", "Miniature map"), ("show_logo", "Logo / watermark"),
)


class _EditorSignals(QObject):
    completed = Signal(object)


class _MetadataReadTask(QRunnable):
    def __init__(self, service: MetadataService, path: Path, generation: int) -> None:
        super().__init__()
        self.service, self.path, self.generation = service, path, generation
        self.signals = _EditorSignals()

    def run(self) -> None:
        try:
            result: object = (self.generation, self.path, self.service.load(self.path), "")
        except Exception as error:
            result = (self.generation, self.path, None, str(error))
        self.signals.completed.emit(result)


class _RenderTask(QRunnable):
    def __init__(self, renderer: ImageRenderer, path: Path, metadata: dict[str, object], options: OverlayOptions, map_service: StaticMapService, logo: Image.Image | None, generation: int) -> None:
        super().__init__()
        self.renderer, self.path, self.metadata = renderer, path, metadata
        self.options, self.map_service, self.logo, self.generation = options, map_service, logo, generation
        self.signals = _EditorSignals()

    def run(self) -> None:
        try:
            provider = self.map_service.render
            frame = self.renderer.render(
                self.path, self.metadata, self.options, map_provider=provider,
                logo=self.logo, max_dimension=1800,
            )
            result = (self.generation, frame, "")
        except Exception as error:
            logger.exception("Could not render post-capture preview for %s", self.path)
            result = (self.generation, None, str(error))
        self.signals.completed.emit(result)


class PostCaptureEditor(QWidget):
    """Three-column overlay editor whose preview and export share one renderer."""

    open_photos_requested = Signal(object)
    export_requested = Signal(object, object, object, object)
    gps_pick_requested = Signal()
    address_lookup_requested = Signal(float, float)

    def __init__(self, metadata_service: MetadataService, settings: QSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.metadata_service = metadata_service
        self.settings = settings
        self.renderer = ImageRenderer(metadata_service.exiftool)
        self.map_service = self._map_service_from_settings()
        self.options = OverlayOptions()
        self.photos: list[PhotoRecord] = []
        self.metadata: dict[str, object] = {}
        self._current_path: Path | None = None
        self._metadata_generation = 0
        self._render_generation = 0
        self._last_frame: RenderedFrame | None = None
        self._logo: Image.Image | None = None
        self._custom_templates: list[tuple[str, dict[str, object]]] = []
        self._load_custom_templates()
        self._build_ui()
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(180)
        self._render_timer.timeout.connect(self._render_preview)
        self.canvas.position_changed.connect(self._overlay_dragged)

    def set_map_source(self, mode: str, path: Path | None = None) -> None:
        self.map_service = StaticMapService.from_preference(mode, path)
        self._schedule_render()

    def set_photos(self, photos: list[PhotoRecord]) -> None:
        self.photos = list(photos)
        with QSignalBlocker(self.photo_combo):
            self.photo_combo.clear()
            for photo in self.photos:
                self.photo_combo.addItem(photo.path.name, str(photo.path))
        if self.photos:
            self.photo_combo.setCurrentIndex(0)
            self._select_photo(0)
        else:
            self._current_path = None
            self.canvas.set_frame(None)
            self.metadata_view.setPlainText("Open a library photo or choose a file to start.")
            self._set_message("No photo selected.")

    @property
    def current_coordinates(self):
        from app.gps_editor import GPSCoordinates
        try:
            latitude = float(self.options.display_overrides.get("latitude") or self.metadata.get("gps_latitude", ""))
            longitude = float(self.options.display_overrides.get("longitude") or self.metadata.get("gps_longitude", ""))
            return GPSCoordinates(latitude, longitude)
        except (ValueError, TypeError):
            return None

    def set_manual_coordinates(self, latitude: float, longitude: float) -> None:
        self.options.display_overrides["latitude"] = f"{latitude:.7f}"
        self.options.display_overrides["longitude"] = f"{longitude:.7f}"
        self.latitude_override.setText(self.options.display_overrides["latitude"])
        self.longitude_override.setText(self.options.display_overrides["longitude"])
        self._schedule_render()

    def set_address(self, address: str) -> None:
        self.street_address.setText(address)
        self.metadata["street_address"] = address
        self.options.street_address = address
        self._schedule_render()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        toolbar = QHBoxLayout()
        open_button = QPushButton("Open photo(s)…")
        open_button.setObjectName("secondaryButton")
        open_button.clicked.connect(self._open_photos)
        toolbar.addWidget(open_button)
        self.photo_combo = QComboBox()
        self.photo_combo.setMinimumWidth(210)
        self.photo_combo.currentIndexChanged.connect(self._select_photo)
        toolbar.addWidget(self.photo_combo)
        fit_button = QPushButton("Fit")
        fit_button.setObjectName("secondaryButton")
        fit_button.clicked.connect(self.canvas_fit)
        toolbar.addWidget(fit_button)
        zoom_out = QPushButton("−")
        zoom_out.setObjectName("secondaryButton")
        zoom_out.clicked.connect(lambda: self.canvas.set_zoom(self.canvas_zoom() - 0.15))
        zoom_in = QPushButton("+")
        zoom_in.setObjectName("secondaryButton")
        zoom_in.clicked.connect(lambda: self.canvas.set_zoom(self.canvas_zoom() + 0.15))
        toolbar.addWidget(zoom_out)
        toolbar.addWidget(zoom_in)
        toolbar.addStretch(1)
        self.status_label = QLabel("Live preview · drag the text or map overlay to reposition")
        self.status_label.setObjectName("bodyText")
        toolbar.addWidget(self.status_label)
        root.addLayout(toolbar)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self._build_controls())
        preview = QFrame()
        preview.setObjectName("pageCard")
        preview_layout = QVBoxLayout(preview)
        preview_layout.setContentsMargins(8, 8, 8, 8)
        self.canvas = OverlayCanvas()
        preview_layout.addWidget(self.canvas, 1)
        splitter.addWidget(preview)
        splitter.addWidget(self._build_metadata_panel())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        splitter.setSizes((300, 760, 300))
        root.addWidget(splitter, 1)

    def _build_controls(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(260)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(8)
        layout.addWidget(self._section_heading("TEMPLATES"))
        self.template_combo = QComboBox()
        for template_id, title in BUILTIN_TEMPLATES:
            self.template_combo.addItem(title, template_id)
        for title, _ in self._custom_templates:
            self.template_combo.addItem(f"{title} · Custom", f"custom:{title}")
        self.template_combo.currentIndexChanged.connect(self._apply_selected_template)
        layout.addWidget(self.template_combo)
        save_template = QPushButton("Save current as custom template…")
        save_template.setObjectName("secondaryButton")
        save_template.clicked.connect(self._save_template)
        layout.addWidget(save_template)
        self.edit_template_button = QPushButton("Edit selected template…")
        self.edit_template_button.setObjectName("secondaryButton")
        self.edit_template_button.setEnabled(False)
        self.edit_template_button.clicked.connect(self._edit_template)
        layout.addWidget(self.edit_template_button)
        self.delete_template_button = QPushButton("Delete selected template…")
        self.delete_template_button.setObjectName("secondaryButton")
        self.delete_template_button.setEnabled(False)
        self.delete_template_button.clicked.connect(self._delete_template)
        layout.addWidget(self.delete_template_button)

        layout.addWidget(self._section_heading("OVERLAY CONTENT"))
        self._content_checks: dict[str, QCheckBox] = {}
        for key, label in _CONTENT_FIELDS:
            control = QCheckBox(label)
            control.setChecked(bool(getattr(self.options, key)))
            control.toggled.connect(lambda checked, field=key: self._set_option(field, checked))
            self._content_checks[key] = control
            layout.addWidget(control)
        self.date_format = QLineEdit(self.options.date_format)
        self.time_format = QLineEdit(self.options.time_format)
        self.date_override = QLineEdit()
        self.time_override = QLineEdit()
        self.timezone_override = QLineEdit()
        self.latitude_override = QLineEdit()
        self.longitude_override = QLineEdit()
        self.altitude_override = QLineEdit()
        self.direction_override = QLineEdit()
        self.camera_make_override = QLineEdit()
        self.camera_model_override = QLineEdit()
        self.lens_override = QLineEdit()
        self.iso_override = QLineEdit()
        self.aperture_override = QLineEdit()
        self.shutter_override = QLineEdit()
        self.focal_override = QLineEdit()
        self.project_input = QLineEdit()
        self.photographer_input = QLineEdit()
        self.description_input = QLineEdit()
        self.custom_text = QPlainTextEdit()
        self.custom_text.setPlaceholderText("One overlay line per row")
        self.custom_text.setMaximumHeight(80)
        self.street_address = QLineEdit()
        self.barangay = QLineEdit()
        self.municipality = QLineEdit()
        self.province = QLineEdit()
        self.country = QLineEdit()
        content_form = QFormLayout()
        for label, widget in (
            ("Date format", self.date_format), ("Time format", self.time_format),
            ("Date display override", self.date_override), ("Time display override", self.time_override),
            ("Timezone override", self.timezone_override), ("Manual latitude", self.latitude_override),
            ("Manual longitude", self.longitude_override), ("Altitude override", self.altitude_override),
            ("Direction override", self.direction_override), ("Camera make override", self.camera_make_override),
            ("Camera model override", self.camera_model_override), ("Lens override", self.lens_override),
            ("ISO override", self.iso_override), ("Aperture override", self.aperture_override),
            ("Shutter override", self.shutter_override), ("Focal length override", self.focal_override),
            ("Project name", self.project_input), ("Photographer", self.photographer_input),
            ("Description", self.description_input), ("Custom text", self.custom_text),
            ("Street / address", self.street_address), ("Barangay", self.barangay),
            ("Municipality / city", self.municipality), ("Province", self.province), ("Country", self.country),
        ):
            content_form.addRow(label, widget)
            if isinstance(widget, QLineEdit):
                widget.textChanged.connect(self._copy_content_controls)
        self.custom_text.textChanged.connect(self._copy_content_controls)
        layout.addLayout(content_form)
        lookup = QPushButton("Look up address online")
        lookup.setObjectName("secondaryButton")
        lookup.clicked.connect(self._request_address_lookup)
        pick_gps = QPushButton("Pick GPS location on GPS Map…")
        pick_gps.setObjectName("secondaryButton")
        pick_gps.clicked.connect(self.gps_pick_requested.emit)
        layout.addWidget(lookup)
        layout.addWidget(pick_gps)

        layout.addWidget(self._section_heading("MAP OVERLAY"))
        self.map_shape = QComboBox()
        for label, value in (("Square", "square"), ("Landscape", "landscape"), ("Portrait", "portrait")):
            self.map_shape.addItem(label, value)
        self.map_shape.currentIndexChanged.connect(lambda: self._set_option("map_shape", self.map_shape.currentData()))
        self.map_anchor = self._anchor_combo()
        self.map_anchor.currentIndexChanged.connect(lambda: self._set_anchor("map_anchor", self.map_anchor))
        self.map_zoom = QSpinBox()
        self.map_zoom.setRange(1, 19)
        self.map_zoom.setValue(self.options.map_zoom)
        self.map_zoom.valueChanged.connect(lambda value: self._set_option("map_zoom", value))
        map_form = QFormLayout()
        map_form.addRow("Dimensions", self.map_shape)
        map_form.addRow("Placement", self.map_anchor)
        map_form.addRow("Zoom", self.map_zoom)
        layout.addLayout(map_form)
        self.map_source_label = QLabel("Map source follows Settings (online or offline tiles).")
        self.map_source_label.setObjectName("bodyText")
        self.map_source_label.setWordWrap(True)
        layout.addWidget(self.map_source_label)

        layout.addWidget(self._section_heading("STYLE"))
        self.font_family = QLineEdit(self.options.font_family)
        self.font_size = QSpinBox()
        self.font_size.setRange(10, 240)
        self.font_size.setValue(self.options.font_size)
        self.font_color = QLineEdit(self.options.font_color)
        self.background_color = QLineEdit(self.options.background_color)
        self.background_opacity = QSpinBox()
        self.background_opacity.setRange(0, 255)
        self.background_opacity.setValue(self.options.background_opacity)
        self.padding = QSpinBox()
        self.padding.setRange(0, 160)
        self.padding.setValue(self.options.padding)
        self.corner_radius = QSpinBox()
        self.corner_radius.setRange(0, 120)
        self.corner_radius.setValue(self.options.corner_radius)
        self.line_spacing = QSpinBox()
        self.line_spacing.setRange(0, 80)
        self.line_spacing.setValue(self.options.line_spacing)
        self.text_anchor = self._anchor_combo()
        self.text_anchor.currentIndexChanged.connect(lambda: self._set_anchor("text_anchor", self.text_anchor))
        self.text_alignment = QComboBox()
        for value in ("left", "center", "right"):
            self.text_alignment.addItem(value.title(), value)
        self.text_alignment.currentIndexChanged.connect(lambda: self._set_option("text_alignment", self.text_alignment.currentData()))
        self.bold = QCheckBox("Bold")
        self.italic = QCheckBox("Italic")
        self.bold.setChecked(self.options.bold)
        self.italic.setChecked(self.options.italic)
        self.bold.toggled.connect(lambda value: self._set_option("bold", value))
        self.italic.toggled.connect(lambda value: self._set_option("italic", value))
        self.border_width = QSpinBox()
        self.border_width.setRange(0, 30)
        self.border_width.setValue(self.options.border_width)
        self.shadow = QCheckBox("Drop shadow")
        self.shadow.setChecked(self.options.shadow)
        self.shadow.toggled.connect(lambda value: self._set_option("shadow", value))
        self.logo_button = QPushButton("Choose logo / watermark…")
        self.logo_button.setObjectName("secondaryButton")
        self.logo_button.clicked.connect(self._choose_logo)
        style_form = QFormLayout()
        for label, widget, key in (
            ("Font family", self.font_family, "font_family"), ("Font size", self.font_size, "font_size"),
            ("Font color (#RRGGBB)", self.font_color, "font_color"),
            ("Background (#RRGGBB)", self.background_color, "background_color"),
            ("Background opacity", self.background_opacity, "background_opacity"),
            ("Padding", self.padding, "padding"), ("Corner radius", self.corner_radius, "corner_radius"),
            ("Line spacing", self.line_spacing, "line_spacing"), ("Text position", self.text_anchor, "text_anchor"),
            ("Text alignment", self.text_alignment, "text_alignment"), ("Border width", self.border_width, "border_width"),
        ):
            style_form.addRow(label, widget)
            if isinstance(widget, QLineEdit):
                widget.textChanged.connect(lambda value, field=key: self._set_option(field, value))
            elif isinstance(widget, QSpinBox):
                widget.valueChanged.connect(lambda value, field=key: self._set_option(field, value))
        style_form.addRow(self.bold)
        style_form.addRow(self.italic)
        style_form.addRow(self.shadow)
        style_form.addRow(self.logo_button)
        layout.addLayout(style_form)
        layout.addStretch(1)
        scroll.setWidget(body)
        return scroll

    def _build_metadata_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("pageCard")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.addWidget(self._section_heading("PHOTO INFORMATION"))
        self.photo_path_label = QLabel("No photo")
        self.photo_path_label.setObjectName("bodyText")
        self.photo_path_label.setWordWrap(True)
        layout.addWidget(self.photo_path_label)
        self.metadata_view = QPlainTextEdit()
        self.metadata_view.setReadOnly(True)
        self.metadata_view.setObjectName("cameraMetadataDetails")
        layout.addWidget(self.metadata_view, 1)
        explanation = QLabel("Overlay text is separate from source EXIF. Export can copy and verify supported metadata into the new image.")
        explanation.setObjectName("bodyText")
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        self.export_button = QPushButton("Export flattened image(s)…")
        self.export_button.setObjectName("primaryButton")
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(self._open_export_dialog)
        layout.addWidget(self.export_button)
        return panel

    @staticmethod
    def _section_heading(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("sectionHeading")
        return label

    @staticmethod
    def _anchor_combo() -> QComboBox:
        combo = QComboBox()
        for label, value in (("Top left", "top-left"), ("Top center", "top-center"), ("Top right", "top-right"), ("Center", "center"), ("Bottom left", "bottom-left"), ("Bottom center", "bottom-center"), ("Bottom right", "bottom-right")):
            combo.addItem(label, value)
        return combo

    def _map_service_from_settings(self) -> StaticMapService:
        mode = str(self.settings.value("map_source", "online"))
        path_text = str(self.settings.value("offline_map_path", "")).strip()
        try:
            path = Path(path_text) if path_text else None
            return StaticMapService.from_preference(mode, path)
        except Exception as error:
            logger.warning("Could not configure post-capture map source: %s", error)
            return StaticMapService()

    def _load_custom_templates(self) -> None:
        try:
            value = json.loads(str(self.settings.value("post_capture_templates", "[]")))
            if isinstance(value, list):
                self._custom_templates = [
                    (str(item["name"]), dict(item["options"]))
                    for item in value if isinstance(item, dict) and item.get("name") and isinstance(item.get("options"), dict)
                ]
        except (ValueError, TypeError, KeyError):
            self._custom_templates = []

    def _apply_selected_template(self, *_: object) -> None:
        template_id = str(self.template_combo.currentData() or "custom")
        is_custom = template_id.startswith("custom:")
        self.edit_template_button.setEnabled(is_custom)
        self.delete_template_button.setEnabled(is_custom)
        if template_id.startswith("custom:"):
            name = template_id.split(":", 1)[1]
            custom = next((options for label, options in self._custom_templates if label == name), None)
            if custom is not None:
                self.options = OverlayOptions.from_dict(custom)
                self._sync_controls_from_options()
                self._schedule_render()
            return
        self.options = apply_template(self.options, template_id)
        self._sync_controls_from_options()
        self._schedule_render()

    def _save_template(self) -> None:
        name, accepted = QInputDialog.getText(self, "Save overlay template", "Template name")
        name = name.strip()
        if not accepted or not name:
            return
        self._custom_templates = [(label, data) for label, data in self._custom_templates if label.casefold() != name.casefold()]
        self._custom_templates.append((name, self.options.as_dict()))
        self._persist_custom_templates(select_name=name)

    def _edit_template(self) -> None:
        """Update the selected custom template with current controls, optionally renaming it."""
        template_id = str(self.template_combo.currentData() or "")
        if not template_id.startswith("custom:"):
            return
        old_name = template_id.split(":", 1)[1]
        name, accepted = QInputDialog.getText(
            self, "Edit overlay template", "Template name", text=old_name
        )
        name = name.strip()
        if not accepted or not name:
            return
        if any(label.casefold() == name.casefold() and label.casefold() != old_name.casefold()
               for label, _data in self._custom_templates):
            QMessageBox.warning(self, "Template name in use", "Choose a different name for this template.")
            return
        self._custom_templates = [
            (name if label.casefold() == old_name.casefold() else label,
             self.options.as_dict() if label.casefold() == old_name.casefold() else data)
            for label, data in self._custom_templates
        ]
        self._persist_custom_templates(select_name=name)

    def _delete_template(self) -> None:
        """Delete the selected user template after explicit confirmation."""
        template_id = str(self.template_combo.currentData() or "")
        if not template_id.startswith("custom:"):
            return
        name = template_id.split(":", 1)[1]
        answer = QMessageBox.question(
            self,
            "Delete overlay template",
            f"Delete the custom template ‘{name}’? This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._custom_templates = [
            (label, data) for label, data in self._custom_templates
            if label.casefold() != name.casefold()
        ]
        self._persist_custom_templates()

    def _persist_custom_templates(self, *, select_name: str | None = None) -> None:
        self.settings.setValue(
            "post_capture_templates",
            json.dumps([{"name": label, "options": data} for label, data in self._custom_templates]),
        )
        with QSignalBlocker(self.template_combo):
            self.template_combo.clear()
            for template_id, title in BUILTIN_TEMPLATES:
                self.template_combo.addItem(title, template_id)
            for label, _data in self._custom_templates:
                self.template_combo.addItem(f"{label} · Custom", f"custom:{label}")
            index = self.template_combo.findData(f"custom:{select_name}") if select_name else -1
            self.template_combo.setCurrentIndex(index if index >= 0 else 0)
        self._apply_selected_template()

    def _sync_controls_from_options(self) -> None:
        for key, checkbox in self._content_checks.items():
            with QSignalBlocker(checkbox):
                checkbox.setChecked(bool(getattr(self.options, key)))
        for widget, key in (
            (self.date_format, "date_format"), (self.time_format, "time_format"),
            (self.project_input, "project_name"), (self.photographer_input, "photographer"),
            (self.description_input, "description"), (self.custom_text, "custom_text"),
            (self.street_address, "street_address"), (self.barangay, "barangay"),
            (self.municipality, "municipality"), (self.province, "province"),
            (self.country, "country"),
            (self.font_family, "font_family"), (self.font_color, "font_color"),
            (self.background_color, "background_color"),
        ):
            with QSignalBlocker(widget):
                if isinstance(widget, QPlainTextEdit):
                    widget.setPlainText(str(getattr(self.options, key)))
                else:
                    widget.setText(str(getattr(self.options, key)))
        for widget, key in (
            (self.font_size, "font_size"), (self.background_opacity, "background_opacity"),
            (self.padding, "padding"), (self.corner_radius, "corner_radius"),
            (self.line_spacing, "line_spacing"), (self.border_width, "border_width"),
            (self.map_zoom, "map_zoom"),
        ):
            with QSignalBlocker(widget):
                widget.setValue(int(getattr(self.options, key)))
        for widget, key in ((self.map_shape, "map_shape"), (self.map_anchor, "map_anchor"), (self.text_anchor, "text_anchor"), (self.text_alignment, "text_alignment")):
            with QSignalBlocker(widget):
                index = widget.findData(getattr(self.options, key))
                if index >= 0:
                    widget.setCurrentIndex(index)
        for widget, key in ((self.bold, "bold"), (self.italic, "italic"), (self.shadow, "shadow")):
            with QSignalBlocker(widget):
                widget.setChecked(bool(getattr(self.options, key)))
        for widget, key in (
            (self.date_override, "date"), (self.time_override, "time"),
            (self.timezone_override, "timezone"), (self.latitude_override, "latitude"),
            (self.longitude_override, "longitude"), (self.altitude_override, "altitude"),
            (self.direction_override, "direction"), (self.camera_make_override, "camera_make"),
            (self.camera_model_override, "camera_model"), (self.lens_override, "lens_model"),
            (self.iso_override, "iso"), (self.aperture_override, "aperture"),
            (self.shutter_override, "shutter_speed"), (self.focal_override, "focal_length"),
        ):
            with QSignalBlocker(widget):
                widget.setText(self.options.display_overrides.get(key, ""))

    def _set_option(self, key: str, value: object) -> None:
        setattr(self.options, key, value)
        if key in {"text_anchor", "map_anchor"}:
            setattr(self.options, "text_position" if key == "text_anchor" else "map_position", None)
        self._schedule_render()

    def _set_anchor(self, key: str, combo: QComboBox) -> None:
        self._set_option(key, str(combo.currentData()))

    def _copy_content_controls(self, *_: object) -> None:
        self.options.date_format = self.date_format.text()
        self.options.time_format = self.time_format.text()
        self.options.project_name = self.project_input.text()
        self.options.photographer = self.photographer_input.text()
        self.options.description = self.description_input.text()
        self.options.custom_text = self.custom_text.toPlainText()
        self.options.street_address = self.street_address.text()
        self.options.barangay = self.barangay.text()
        self.options.municipality = self.municipality.text()
        self.options.province = self.province.text()
        self.options.country = self.country.text()
        self.metadata.update({
            "street_address": self.street_address.text(), "barangay": self.barangay.text(),
            "municipality": self.municipality.text(), "province": self.province.text(),
            "country": self.country.text(),
        })
        self.options.display_overrides = {
            "date": self.date_override.text(), "time": self.time_override.text(),
            "timezone": self.timezone_override.text(), "latitude": self.latitude_override.text(),
            "longitude": self.longitude_override.text(), "altitude": self.altitude_override.text(),
            "direction": self.direction_override.text(), "camera_make": self.camera_make_override.text(),
            "camera_model": self.camera_model_override.text(), "lens_model": self.lens_override.text(),
            "iso": self.iso_override.text(), "aperture": self.aperture_override.text(),
            "shutter_speed": self.shutter_override.text(), "focal_length": self.focal_override.text(),
        }
        self._schedule_render()

    def _select_photo(self, index: int) -> None:
        if index < 0 or index >= len(self.photos):
            return
        photo = self.photos[index]
        self._current_path = photo.path
        self._last_frame = None
        self.canvas.set_frame(None)
        self.export_button.setEnabled(False)
        self.metadata = self._record_metadata(photo)
        self.photo_path_label.setText(str(photo.path))
        self._update_metadata_view(photo)
        self._copy_content_controls()
        self._metadata_generation += 1
        task = _MetadataReadTask(self.metadata_service, photo.path, self._metadata_generation)
        task.signals.completed.connect(self._metadata_loaded)
        QThreadPool.globalInstance().start(task)

    @staticmethod
    def _record_metadata(photo: PhotoRecord) -> dict[str, object]:
        captured = photo.captured_at.strftime("%Y-%m-%d %H:%M:%S") if photo.captured_at else ""
        return {
            "camera_make": photo.camera_make, "camera_model": photo.camera_model,
            "lens_model": photo.lens, "iso": photo.iso, "aperture": photo.aperture,
            "shutter_speed": photo.shutter_speed, "focal_length": photo.focal_length,
            "datetime_original": captured, "image_description": photo.description,
            "copyright": photo.copyright,
            "gps_latitude": str(photo.latitude) if photo.latitude is not None else "",
            "gps_longitude": str(photo.longitude) if photo.longitude is not None else "",
        }

    def _metadata_loaded(self, result: object) -> None:
        generation, path, document, error = result
        if generation != self._metadata_generation or path != self._current_path:
            return
        if document is not None:
            self.metadata.update(document.values)
            photo = next((item for item in self.photos if item.path == path), None)
            if photo is not None:
                self._update_metadata_view(photo)
            self._schedule_render()
        elif error:
            self._set_message(f"Using imported metadata only; ExifTool unavailable: {error}")

    def _update_metadata_view(self, photo: PhotoRecord) -> None:
        values = [
            f"File: {photo.path.name}", f"Format: {photo.path.suffix[1:].upper()}",
            f"Dimensions: {photo.display_dimensions}", f"Camera: {photo.camera}",
            f"Lens: {photo.lens}", f"Capture: {photo.display_capture_date}",
            f"GPS: {photo.gps_status}", f"Size: {photo.display_file_size}",
        ]
        for key, label in (("gps_altitude", "Altitude"), ("gps_direction", "Direction"), ("offset_time_original", "UTC offset"), ("artist", "Photographer"), ("image_description", "Description"), ("copyright", "Copyright")):
            if self.metadata.get(key):
                values.append(f"{label}: {self.metadata[key]}")
        self.metadata_view.setPlainText("\n".join(values))

    def _open_photos(self) -> None:
        filenames, _ = QFileDialog.getOpenFileNames(
            self, "Open photo in Post-Capture Editor", str(Path.home()),
            "Supported photos (*.jpg *.jpeg *.arw *.dng *.tif *.tiff *.png);;All files (*)",
        )
        if filenames:
            self.open_photos_requested.emit([Path(item) for item in filenames])

    def _choose_logo(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "Choose logo or watermark", str(Path.home()), "Images (*.png *.jpg *.jpeg *.tif *.tiff)")
        if not filename:
            return
        try:
            self._logo = Image.open(filename).convert("RGBA")
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Could not open logo", str(error))
            return
        self.options.logo_path = filename
        self._schedule_render()

    def _request_address_lookup(self) -> None:
        coordinates = self.current_coordinates
        if coordinates is None:
            QMessageBox.information(self, "GPS required", "This photo has no GPS coordinates. Pick a point on the GPS Map first.")
            return
        self.address_lookup_requested.emit(coordinates.latitude, coordinates.longitude)

    def _overlay_dragged(self, layer: str, x: float, y: float) -> None:
        if layer == "text":
            self.options.text_position = (x, y)
        elif layer == "map":
            self.options.map_position = (x, y)
        self._schedule_render()

    def _schedule_render(self) -> None:
        if self._current_path is not None:
            self._render_timer.start()

    def _render_preview(self) -> None:
        if self._current_path is None:
            return
        self._render_generation += 1
        task = _RenderTask(
            self.renderer, self._current_path, dict(self.metadata),
            OverlayOptions.from_dict(self.options.as_dict()), self.map_service,
            self._logo.copy() if self._logo is not None else None,
            self._render_generation,
        )
        task.signals.completed.connect(self._render_completed)
        QThreadPool.globalInstance().start(task)

    def _render_completed(self, result: object) -> None:
        generation, frame, error = result
        if generation != self._render_generation:
            return
        if error:
            self.export_button.setEnabled(False)
            self._set_message(error)
            return
        self._last_frame = frame
        self.canvas.set_frame(frame)
        self.export_button.setEnabled(bool(self.photos))
        self._set_message("Preview updated · source photo is unchanged")

    def _open_export_dialog(self) -> None:
        if not self.photos or self._last_frame is None:
            QMessageBox.information(self, "Photo required", "Open or select a photo before exporting.")
            return
        default_directory = Path(str(self.settings.value("export_directory", ""))) if self.settings.value("export_directory", "") else self.photos[0].path.parent
        dialog = PostCaptureExportDialog(
            self._current_path or self.photos[0].path,
            QPixmap.fromImage(self._last_frame.image.toqimage()) if hasattr(self._last_frame.image, "toqimage") else QPixmap.fromImage(self._pil_to_qimage(self._last_frame.image)),
            default_directory, len(self.photos), self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            options = dialog.export_options()
            names = {str(photo.path): dialog.filename_for(photo.path, is_batch=len(self.photos) > 1) for photo in self.photos}
        except ValueError as error:
            QMessageBox.warning(self, "Invalid export settings", str(error))
            return
        self.export_requested.emit(list(self.photos), options, OverlayOptions.from_dict(self.options.as_dict()), names)
        self.export_button.setEnabled(False)
        self._set_message(f"Rendering {len(self.photos)} photo(s)…")

    @staticmethod
    def _pil_to_qimage(image: Image.Image):
        data = image.convert("RGBA").tobytes("raw", "RGBA")
        from PySide6.QtGui import QImage
        return QImage(data, image.width, image.height, image.width * 4, QImage.Format.Format_RGBA8888).copy()

    def set_export_finished(self, message: str) -> None:
        self.export_button.setEnabled(True)
        self._set_message(message)

    def _set_message(self, text: str) -> None:
        self.status_label.setText(text)

    def canvas_fit(self) -> None:
        self.canvas.fit()

    def canvas_zoom(self) -> float:
        return self.canvas._zoom
