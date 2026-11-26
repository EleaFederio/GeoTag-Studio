"""Leaflet map widget with visible-tile online access and local offline sources."""

from __future__ import annotations

import html
import json
import logging
import mimetypes
import sqlite3
from contextlib import closing
from pathlib import Path
from pathlib import PurePosixPath
from typing import Protocol

from PySide6.QtCore import (
    QByteArray,
    QBuffer,
    QCoreApplication,
    QFile,
    QIODevice,
    QObject,
    Qt,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QShowEvent
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import (
    QWebEnginePage,
    QWebEngineProfile,
    QWebEngineSettings,
    QWebEngineUrlRequestJob,
    QWebEngineUrlScheme,
    QWebEngineUrlSchemeHandler,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.gps_editor import GPSCoordinates
from app.photo_manager import PhotoRecord
from app.runtime_paths import resource_path

logger = logging.getLogger(__name__)
_MAP_SCHEME = b"geotag"
_MAP_SCHEME_REGISTERED = False
_MAP_PAGE = resource_path("resources/maps/index.html")
_MAP_ROOT = _MAP_PAGE.parent.resolve()
_OSM_ATTRIBUTION = (
    '&copy; <a href="https://www.openstreetmap.org/copyright">'
    "OpenStreetMap contributors</a>"
)


class TileSourceError(RuntimeError):
    """Raised when an offline tile source is missing or invalid."""


class TileSource(Protocol):
    """Read-only contract for one local XYZ-coordinate raster tile source."""

    max_zoom: int
    attribution: str

    def get_tile(self, zoom: int, x: int, y: int) -> tuple[bytes, str] | None:
        """Return tile bytes and MIME type, or None when that tile is absent."""


def register_map_url_scheme() -> None:
    """Register the local-tile scheme; call before constructing QApplication."""
    global _MAP_SCHEME_REGISTERED
    if _MAP_SCHEME_REGISTERED:
        return
    if QCoreApplication.instance() is not None:
        raise RuntimeError("Register the local map URL scheme before QApplication.")
    scheme = QWebEngineUrlScheme(_MAP_SCHEME)
    scheme.setSyntax(QWebEngineUrlScheme.Syntax.HostAndPort)
    scheme.setFlags(
        QWebEngineUrlScheme.Flag.SecureScheme
        | QWebEngineUrlScheme.Flag.LocalScheme
        | QWebEngineUrlScheme.Flag.LocalAccessAllowed
        | QWebEngineUrlScheme.Flag.CorsEnabled
    )
    QWebEngineUrlScheme.registerScheme(scheme)
    _MAP_SCHEME_REGISTERED = True


class XYZTileSource:
    """Serve conventional z/x/y raster tiles from a selected local directory."""

    _EXTENSIONS = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
    }

    def __init__(self, directory: Path) -> None:
        self.directory = directory.resolve()
        if not self.directory.is_dir():
            raise TileSourceError(f"XYZ tile directory does not exist: {directory}")
        self.max_zoom = 22
        self.attribution = "Local XYZ tiles"

    def get_tile(self, zoom: int, x: int, y: int) -> tuple[bytes, str] | None:
        if not _valid_tile_coordinates(zoom, x, y):
            return None
        for extension, mime_type in self._EXTENSIONS.items():
            tile_path = self.directory / str(zoom) / str(x) / f"{y}{extension}"
            try:
                resolved = tile_path.resolve(strict=True)
                resolved.relative_to(self.directory)
                if resolved.is_file():
                    return resolved.read_bytes(), mime_type
            except FileNotFoundError:
                continue
            except ValueError:
                logger.warning("Ignoring XYZ tile outside its selected directory: %s", tile_path)
                return None
            except OSError as error:
                logger.warning("Could not read XYZ tile %s: %s", tile_path, error)
                return None
        return None


class MBTilesTileSource:
    """Serve raster tiles from a read-only MBTiles SQLite database."""

    _MIME_TYPES = {
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "webp": "image/webp",
    }

    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path.resolve()
        if not self.database_path.is_file():
            raise TileSourceError(f"MBTiles database does not exist: {database_path}")
        try:
            with closing(self._connect()) as connection:
                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }
                if "tiles" not in tables:
                    raise TileSourceError("This MBTiles file has no tiles table.")
                self.metadata = (
                    {
                        row[0]: row[1]
                        for row in connection.execute("SELECT name, value FROM metadata")
                    }
                    if "metadata" in tables
                    else {}
                )
                zoom_row = connection.execute(
                    "SELECT MAX(zoom_level) FROM tiles"
                ).fetchone()
        except sqlite3.Error as error:
            raise TileSourceError(f"Could not read MBTiles database: {error}") from error
        self.tile_format = str(self.metadata.get("format", "png")).lower()
        if self.tile_format not in self._MIME_TYPES:
            raise TileSourceError(
                f"MBTiles raster format is not supported: {self.tile_format}"
            )
        self.max_zoom = int(zoom_row[0]) if zoom_row and zoom_row[0] is not None else 0
        self.attribution = html.escape(
            str(self.metadata.get("attribution", "Local MBTiles map")),
            quote=True,
        )

    def get_tile(self, zoom: int, x: int, y: int) -> tuple[bytes, str] | None:
        if not _valid_tile_coordinates(zoom, x, y):
            return None
        tms_row = (1 << zoom) - 1 - y
        try:
            with closing(self._connect()) as connection:
                row = connection.execute(
                    "SELECT tile_data FROM tiles "
                    "WHERE zoom_level = ? AND tile_column = ? AND tile_row = ?",
                    (zoom, x, tms_row),
                ).fetchone()
        except sqlite3.Error as error:
            logger.warning("Could not read MBTiles tile z=%s x=%s y=%s: %s", zoom, x, y, error)
            return None
        if row is None:
            return None
        return bytes(row[0]), self._MIME_TYPES[self.tile_format]

    def _connect(self) -> sqlite3.Connection:
        uri = f"{self.database_path.as_uri()}?mode=ro"
        return sqlite3.connect(uri, uri=True, timeout=5)


def _valid_tile_coordinates(zoom: int, x: int, y: int) -> bool:
    if zoom < 0 or zoom > 30:
        return False
    dimension = 1 << zoom
    return 0 <= x < dimension and 0 <= y < dimension


class _GpsBridge(QObject):
    """Expose a small validated event surface to the local map document."""

    coordinates_selected = Signal(float, float)
    photo_selected = Signal(str)
    map_ready = Signal()
    map_center_changed = Signal(float, float, int)

    @Slot(float, float)
    def coordinatesSelected(self, latitude: float, longitude: float) -> None:
        self.coordinates_selected.emit(latitude, longitude)

    @Slot(str)
    def photoSelected(self, path: str) -> None:
        self.photo_selected.emit(path)

    @Slot(float, float, int)
    def mapCenterChanged(self, latitude: float, longitude: float, zoom: int) -> None:
        self.map_center_changed.emit(latitude, longitude, zoom)

    @Slot()
    def mapReady(self) -> None:
        self.map_ready.emit()


class _LocalTileSchemeHandler(QWebEngineUrlSchemeHandler):
    """Serve only tiles through the application's registered local scheme."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._source: TileSource | None = None

    def set_source(self, source: TileSource | None) -> None:
        self._source = source

    def requestStarted(self, job: QWebEngineUrlRequestJob) -> None:
        source = self._source
        request_url = job.requestUrl()
        request_path = request_url.path()
        logger.debug("Map WebEngine request: %s", request_url.toString())
        if request_url.host() == "app" and request_path.startswith("/tiles/"):
            coordinates = _parse_tile_path(request_path)
            if source is None or coordinates is None:
                job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)
                return
            tile = source.get_tile(*coordinates)
            if tile is None:
                job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)
                return
            data, mime_type = tile
            self._reply(job, data, mime_type)
            return
        if request_url.host() == "app":
            asset = _map_asset(request_path)
            if asset is not None:
                data, mime_type = asset
                self._reply(job, data, mime_type)
                return
        job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)

    @staticmethod
    def _reply(job: QWebEngineUrlRequestJob, data: bytes, mime_type: str) -> None:
        buffer = QBuffer(job)
        buffer.setData(QByteArray(data))
        if not buffer.open(QIODevice.OpenModeFlag.ReadOnly):
            job.fail(QWebEngineUrlRequestJob.Error.RequestFailed)
            return
        job.reply(QByteArray(mime_type.encode("ascii")), buffer)


def _map_asset(request_path: str) -> tuple[bytes, str] | None:
    """Read only the bundled map document and Leaflet distribution files."""
    if request_path == "/qwebchannel.js":
        resource = QFile(":/qtwebchannel/qwebchannel.js")
        if not resource.open(QIODevice.OpenModeFlag.ReadOnly):
            logger.error("Qt WebChannel JavaScript resource could not be opened")
            return None
        try:
            return bytes(resource.readAll()), "text/javascript"
        finally:
            resource.close()
    relative = PurePosixPath(request_path.lstrip("/"))
    if (
        relative.is_absolute()
        or not relative.parts
        or any(part in {"", ".", ".."} for part in relative.parts)
        or (relative.parts[0] != "index.html" and relative.parts[0] != "leaflet")
    ):
        return None
    candidate = _MAP_ROOT.joinpath(*relative.parts).resolve()
    try:
        candidate.relative_to(_MAP_ROOT)
        if not candidate.is_file():
            return None
        mime_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        return candidate.read_bytes(), mime_type
    except (OSError, ValueError) as error:
        logger.warning("Could not read bundled map asset %s: %s", candidate, error)
        return None


def _parse_tile_path(path: str) -> tuple[int, int, int] | None:
    parts = path.strip("/").split("/")
    if parts and parts[0] == "tiles":
        parts = parts[1:]
    if len(parts) != 3 or not parts[2].endswith(".tile"):
        return None
    try:
        zoom, x = int(parts[0]), int(parts[1])
        y = int(parts[2][:-5])
    except ValueError:
        return None
    return (zoom, x, y) if _valid_tile_coordinates(zoom, x, y) else None


class MapPanel(QFrame):
    """Interactive Leaflet map with OSM online or local XYZ/MBTiles layers."""

    coordinates_selected = Signal(float, float)
    photo_selected = Signal(str)
    map_center_changed = Signal(float, float, int)
    map_ready = Signal()
    error_occurred = Signal(str)
    source_changed = Signal(str, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("gpsMapPanel")
        self._ready = False
        self._gpx_preview: tuple[list[list[list[float]]], list[dict[str, object]]] | None = None
        self._photos: list[PhotoRecord] = []
        self._selected_path = ""
        self._default_zoom = 2
        self._tile_source: TileSource | None = None
        self._tile_config: tuple[str, str, str, int] = (
            "online",
            "",
            _OSM_ATTRIBUTION,
            19,
        )
        self._build_ui()
        self._bridge = _GpsBridge(self)
        self._bridge.coordinates_selected.connect(self.coordinates_selected)
        self._bridge.photo_selected.connect(self.photo_selected)
        self._bridge.map_center_changed.connect(self.map_center_changed)
        self._bridge.map_ready.connect(self._on_map_ready)
        self._profile = QWebEngineProfile(self)
        page = QWebEnginePage(self._profile, self.view)
        self.view.setPage(page)
        self._channel = QWebChannel(page)
        self._channel.registerObject("gpsBridge", self._bridge)
        page.setWebChannel(self._channel)
        self._tile_handler = _LocalTileSchemeHandler(self._profile)
        self._profile.installUrlSchemeHandler(
            QByteArray(_MAP_SCHEME), self._tile_handler
        )
        self.view.loadFinished.connect(self._on_load_finished)
        self.view.load(QUrl("geotag://app/index.html"))

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        toolbar = QWidget()
        toolbar_layout = QHBoxLayout(toolbar)
        toolbar_layout.setContentsMargins(10, 8, 10, 8)
        toolbar_layout.setSpacing(8)
        toolbar_layout.addWidget(QLabel("Map source"))
        self._mode_combo = QComboBox()
        self._mode_combo.setObjectName("mapModeCombo")
        self._mode_combo.addItem("Online · OpenStreetMap", "online")
        self._mode_combo.addItem("Offline · XYZ tiles", "xyz")
        self._mode_combo.addItem("Offline · MBTiles", "mbtiles")
        self._mode_combo.setToolTip(
            "Online mode requests only map tiles displayed in the current viewport"
        )
        self._mode_combo.currentIndexChanged.connect(self._mode_changed)
        toolbar_layout.addWidget(self._mode_combo)
        self._source_button = QPushButton("Choose local tiles…")
        self._source_button.setObjectName("secondaryButton")
        self._source_button.setEnabled(False)
        self._source_button.setToolTip("Select an existing XYZ tile folder or MBTiles file")
        self._source_button.clicked.connect(self._choose_local_source)
        toolbar_layout.addWidget(self._source_button)
        toolbar_layout.addStretch(1)
        layout.addWidget(toolbar)
        self.view = QWebEngineView(self)
        self.view.setObjectName("leafletMapView")
        self.view.settings().setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True
        )
        layout.addWidget(self.view, 1)
        self._status_label = QLabel("Loading interactive map…")
        self._status_label.setObjectName("mapStatus")
        self._status_label.setTextFormat(Qt.TextFormat.PlainText)
        self._status_label.setWordWrap(True)
        layout.addWidget(self._status_label)

    def set_photos(
        self,
        photos: list[PhotoRecord],
        selected_photos: list[PhotoRecord],
    ) -> None:
        """Display all geotagged library markers and focus the selected photo."""
        self._photos = list(photos)
        self._selected_path = (
            str(selected_photos[0].path) if len(selected_photos) == 1 else ""
        )
        if self._ready:
            self._send_photos()

    def set_gpx_preview(self, segments: list[list[list[float]]], matches: list[dict[str, object]]) -> None:
        """Draw GPX segments and proposed photo positions over the existing map."""
        self._gpx_preview = (segments, matches)
        if self._ready:
            self._send_gpx_preview()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._ready:
            self.view.page().runJavaScript("GeoTagMap.invalidateSize()")

    def set_edited_location(
        self,
        coordinates: GPSCoordinates | None,
        zoom: bool = False,
    ) -> None:
        """Update the draggable/edit marker after a validated Python edit."""
        if not self._ready:
            return
        if coordinates is None:
            self.view.page().runJavaScript("GeoTagMap.clearEditedLocation()")
            return
        latitude = json.dumps(coordinates.latitude)
        longitude = json.dumps(coordinates.longitude)
        self.view.page().runJavaScript(
            f"GeoTagMap.setEditedLocation({latitude}, {longitude}, "
            f"{json.dumps(zoom)});"
        )

    def zoom_to_selected(self) -> None:
        """Zoom to the currently selected photo marker."""
        if self._ready:
            self.view.page().runJavaScript("GeoTagMap.zoomToSelected()")

    def set_default_zoom(self, zoom: int) -> None:
        """Set the map's initial zoom without changing existing photo coordinates."""
        zoom = max(1, min(int(zoom), 19))
        self._default_zoom = zoom
        if self._ready:
            self.view.page().runJavaScript(f"GeoTagMap.setDefaultZoom({zoom})")

    def configure_default_source(self, mode: str, path: Path | None = None) -> None:
        """Apply a persisted online, XYZ-folder, or MBTiles map source."""
        if mode == "online":
            self._tile_source = None
            self._tile_handler.set_source(None)
            self._tile_config = ("online", "", _OSM_ATTRIBUTION, 19)
            index = 0
        elif mode == "xyz":
            if path is None:
                raise ValueError("Choose an offline XYZ tile directory.")
            source = XYZTileSource(path)
            self._set_local_source(source, notify=False)
            index = 1
        elif mode == "mbtiles":
            if path is None:
                raise ValueError("Choose an MBTiles database file.")
            source = MBTilesTileSource(path)
            self._set_local_source(source, notify=False)
            index = 2
        else:
            raise ValueError(f"Unknown map source: {mode}")
        with_block = self._mode_combo.blockSignals(True)
        try:
            self._mode_combo.setCurrentIndex(index)
        finally:
            self._mode_combo.blockSignals(with_block)
        self._source_button.setEnabled(index != 0)
        self._apply_tile_config()

    def _send_photos(self) -> None:
        payload: list[dict[str, object]] = []
        for photo in self._photos:
            if photo.latitude is None or photo.longitude is None:
                continue
            try:
                coordinates = GPSCoordinates(photo.latitude, photo.longitude)
            except ValueError:
                logger.warning("Skipping invalid map coordinates for %s", photo.path)
                continue
            payload.append(
                {
                    "path": str(photo.path),
                    "name": photo.path.name,
                    "latitude": coordinates.latitude,
                    "longitude": coordinates.longitude,
                }
            )
        self.view.page().runJavaScript(
            "GeoTagMap.setPhotos("
            f"{json.dumps(payload, ensure_ascii=True)}, "
            f"{json.dumps(self._selected_path, ensure_ascii=True)});"
        )

    def _send_gpx_preview(self) -> None:
        if self._ready and self._gpx_preview is not None:
            segments, matches = self._gpx_preview
            self.view.page().runJavaScript(
                "GeoTagMap.setGpxPreview(" + json.dumps(segments) + "," + json.dumps(matches) + ");"
            )

    def _mode_changed(self, _: int) -> None:
        mode = str(self._mode_combo.currentData())
        self._source_button.setEnabled(mode != "online")
        if mode == "online":
            self._tile_source = None
            self._tile_handler.set_source(None)
            self._tile_config = ("online", "", _OSM_ATTRIBUTION, 19)
            self._apply_tile_config()
            self.source_changed.emit("online", "")
        elif mode == "xyz":
            self._choose_xyz_directory()
        elif mode == "mbtiles":
            self._choose_mbtiles_file()

    def _choose_local_source(self) -> None:
        if self._mode_combo.currentData() == "xyz":
            self._choose_xyz_directory()
        elif self._mode_combo.currentData() == "mbtiles":
            self._choose_mbtiles_file()

    def _choose_xyz_directory(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self, "Select a local XYZ tile directory"
        )
        if not directory:
            self._mode_combo.setCurrentIndex(0)
            return
        try:
            source = XYZTileSource(Path(directory))
        except TileSourceError as error:
            self._show_error(str(error))
            self._mode_combo.setCurrentIndex(0)
            return
        self._set_local_source(source)

    def _choose_mbtiles_file(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Select an MBTiles map",
            "",
            "MBTiles databases (*.mbtiles *.mbt);;All files (*)",
        )
        if not filename:
            self._mode_combo.setCurrentIndex(0)
            return
        try:
            source = MBTilesTileSource(Path(filename))
        except TileSourceError as error:
            self._show_error(str(error))
            self._mode_combo.setCurrentIndex(0)
            return
        self._set_local_source(source)

    def _set_local_source(self, source: TileSource, *, notify: bool = True) -> None:
        self._tile_source = source
        self._tile_handler.set_source(source)
        self._tile_config = (
            "offline",
            "geotag://app/tiles/{z}/{x}/{y}.tile",
            source.attribution,
            source.max_zoom,
        )
        self._apply_tile_config()
        self._status_label.setText(
            f"Offline map: {source.attribution} · tiles are read locally"
        )
        if notify:
            mode = "xyz" if isinstance(source, XYZTileSource) else "mbtiles"
            self.source_changed.emit(mode, str(source.directory if isinstance(source, XYZTileSource) else source.database_path))

    def _apply_tile_config(self) -> None:
        if not self._ready:
            return
        mode, template, attribution, max_zoom = self._tile_config
        self.view.page().runJavaScript(
            "GeoTagMap.setTileSource("
            f"{json.dumps(mode)}, {json.dumps(template)}, "
            f"{json.dumps(attribution)}, {max_zoom});"
        )
        if mode == "online":
            self._status_label.setText(
                "Online map · requests only tiles in the visible map area"
            )

    def _on_map_ready(self) -> None:
        self._ready = True
        self._apply_tile_config()
        self.set_default_zoom(self._default_zoom)
        self._send_photos()
        self._send_gpx_preview()
        self._status_label.setText(self._map_status_text())
        self.map_ready.emit()

    def _map_status_text(self) -> str:
        if self._tile_config[0] == "online":
            return "Online map · requests only tiles in the visible map area"
        return f"Offline map · {self._tile_config[2]} · tiles are read locally"

    def _on_load_finished(self, success: bool) -> None:
        if not success:
            message = "The interactive map could not be loaded."
            self._status_label.setText(message)
            self.error_occurred.emit(message)

    def _show_error(self, message: str) -> None:
        self._status_label.setText(message)
        self.error_occurred.emit(message)
