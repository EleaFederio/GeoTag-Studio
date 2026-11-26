"""Dark, keyboard-accessible desktop workspace for GeoTag Studio."""

from __future__ import annotations

import csv
import importlib.util
import logging
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Callable

from PySide6.QtCore import (
    QObject,
    QDateTime,
    QSignalBlocker,
    QRunnable,
    QSize,
    Qt,
    QSettings,
    QThreadPool,
    Signal,
)
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDoubleSpinBox,
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QStatusBar,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from PIL import Image

from app.photo_manager import SUPPORTED_EXTENSIONS, PhotoManager, PhotoRecord
from app.camera_profiles import (
    CameraProfile,
    builtin_profiles,
    custom_profiles_from_json,
    custom_profiles_to_json,
    normalize_camera_formats,
)
from app.date_time_editor import DateTimeCorrection
from app.batch_processor import (
    BatchFileResult,
    BatchJob,
    BatchProcessor,
    BatchSummary,
    BatchWorker,
    build_output_path_map,
)
from app.database import ProcessingHistory
from app.gps_editor import GPSCoordinates, GpsEditor
from app.ui.metadata_editor_dialog import MetadataEditorDialog
from app.ui.metadata_inspector import MetadataInspector
from app.ui.map_panel import MapPanel
from app.ui.photo_gallery import PhotoGallery
from app.ui.batch_processing_panel import BatchProcessingPanel
from app.ui.gpx_track_dialog import GPXTrackDialog
from app.ui.processing_history_dialog import ProcessingHistoryDialog
from app.services.geocoding_service import (
    GeocodedPlace,
    GeocodingError,
    NominatimService,
)
from app.services.metadata_service import (
    MetadataDocument,
    MetadataError,
    MetadataService,
    MetadataWriteResult,
)
from app.services.exiftool_service import ExifToolError, ExifToolService
from app.post_capture import OverlayOptions
from app.services.post_capture_export import ExportOptions, ExportOutcome, PostCaptureExportService
from app.services.static_map_service import StaticMapService
from app.ui.post_capture_editor import PostCaptureEditor
from app.settings_service import check_directory, normalize_retention_days, validate_utc_offset
from app.runtime_paths import apply_packaged_defaults, resource_path

logger = logging.getLogger(__name__)


class _ImportSignals(QObject):
    """Deliver photo import progress and results to the Qt main thread."""

    progress = Signal(int, int)
    completed = Signal(object)
    failed = Signal(str)


class _PhotoImportWorker(QRunnable):
    """Discover and read photo metadata without blocking the interface."""

    def __init__(self, sources: list[Path]) -> None:
        super().__init__()
        self.sources = sources
        self.signals = _ImportSignals()
        self.errors: list[str] = []

    def run(self) -> None:
        photos: list[PhotoRecord] = []
        discovered: dict[str, Path] = {}
        errors: list[str] = []

        for source in self.sources:
            if source.is_file():
                if source.suffix.lower() in SUPPORTED_EXTENSIONS:
                    discovered[str(source.resolve()).casefold()] = source
                continue
            if not source.is_dir():
                errors.append(f"Path does not exist: {source}")
                continue
            try:
                for path in source.rglob("*"):
                    if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS:
                        discovered[str(path.resolve()).casefold()] = path
            except OSError as error:
                logger.exception("Could not scan photo folder %s", source)
                errors.append(f"Could not scan {source}: {error}")

        candidates = list(discovered.values())
        manager = PhotoManager()
        import_result = manager.import_files(
            candidates,
            progress_callback=self.signals.progress.emit,
        )
        errors.extend(import_result.warnings)
        photos.extend(import_result.photos)

        self.errors = errors
        for error in errors:
            self.signals.failed.emit(error)
        self.signals.completed.emit(photos)


class _MetadataTaskSignals(QObject):
    """Deliver a metadata operation result from a worker to the UI thread."""

    completed = Signal(object)
    failed = Signal(str)


class _MetadataTask(QRunnable):
    """Run one metadata read, write, or restore without blocking the interface."""

    def __init__(
        self,
        path: Path,
        kind: str,
        operation: Callable[[], object],
    ) -> None:
        super().__init__()
        self.path = path
        self.kind = kind
        self.operation = operation
        self.signals = _MetadataTaskSignals()

    def run(self) -> None:
        try:
            self.signals.completed.emit(self.operation())
        except MetadataError as error:
            logger.warning(
                "Metadata %s operation failed for %s: %s",
                self.kind,
                self.path,
                error,
            )
            self.signals.failed.emit(str(error))
        except Exception as error:
            logger.exception(
                "Metadata %s operation failed for %s", self.kind, self.path
            )
            self.signals.failed.emit(str(error))


class _GpsLookupSignals(QObject):
    """Deliver geocoding results to the Qt main thread."""

    completed = Signal(object)
    failed = Signal(str)


class _GpsLookupTask(QRunnable):
    """Run one user-requested place search or reverse-geocoding lookup."""

    def __init__(
        self,
        kind: str,
        generation: int,
        context: object,
        operation: Callable[[], object],
    ) -> None:
        super().__init__()
        self.kind = kind
        self.generation = generation
        self.context = context
        self.operation = operation
        self.signals = _GpsLookupSignals()

    def run(self) -> None:
        try:
            self.signals.completed.emit(self.operation())
        except GeocodingError as error:
            self.signals.failed.emit(str(error))
        except Exception as error:
            logger.exception("GPS %s request failed", self.kind)
            self.signals.failed.emit(str(error))


class _GpsBatchSignals(QObject):
    """Deliver GPS batch progress and per-photo outcomes to the UI thread."""

    progress = Signal(int, int)
    completed = Signal(object)


class _GpsBatchTask(QRunnable):
    """Apply a verified GPS metadata operation to photos independently."""

    def __init__(
        self,
        kind: str,
        paths: list[Path],
        operation: Callable[[Path], tuple[MetadataDocument, MetadataWriteResult]],
    ) -> None:
        super().__init__()
        self.kind = kind
        self.paths = paths
        self.operation = operation
        self.signals = _GpsBatchSignals()

    def run(self) -> None:
        outcomes: list[tuple[Path, tuple[MetadataDocument, MetadataWriteResult] | str]] = []
        total = len(self.paths)
        for index, path in enumerate(self.paths, start=1):
            try:
                outcomes.append((path, self.operation(path)))
            except Exception as error:
                logger.exception("GPS %s failed for %s", self.kind, path)
                outcomes.append((path, str(error)))
            self.signals.progress.emit(index, total)
        self.signals.completed.emit((self.kind, outcomes))


class _DateTimeTaskSignals(QObject):
    completed = Signal(object)


class _DateTimePreviewTask(QRunnable):
    """Read selected photos and prepare a date correction preview off-thread."""

    def __init__(self, paths: list[Path], service: MetadataService,
                 correction: DateTimeCorrection) -> None:
        super().__init__()
        self.paths = paths
        self.service = service
        self.correction = correction
        self.signals = _DateTimeTaskSignals()

    def run(self) -> None:
        results: list[tuple[Path, MetadataDocument | None, dict[str, str], str]] = []
        for path in self.paths:
            try:
                document = self.service.load(path)
                changes = self.correction.corrected_values(document)
                results.append((path, document, changes, ""))
            except Exception as error:
                logger.exception("Could not preview date correction for %s", path)
                results.append((path, None, {}, str(error)))
        self.signals.completed.emit((self.correction, results))


class _DependencyCheckSignals(QObject):
    completed = Signal(str)


class _DependencyCheckTask(QRunnable):
    """Verify Python modules and ExifTool away from the GUI thread."""

    def __init__(self, service: ExifToolService) -> None:
        super().__init__()
        self.service = service
        self.signals = _DependencyCheckSignals()

    def run(self) -> None:
        modules = ("PySide6", "PySide6.QtWebEngineWidgets", "PySide6.QtWebChannel", "PIL", "sqlite3")
        missing = [name for name in modules if importlib.util.find_spec(name) is None]
        if missing:
            self.signals.completed.emit("Missing Python modules: " + ", ".join(missing))
            return
        try:
            version = self.service.version()
            executable = self.service.executable
        except (ExifToolError, OSError) as error:
            self.signals.completed.emit(f"Python dependencies are available. ExifTool check failed: {error}")
        else:
            self.signals.completed.emit(f"Python dependencies are available. ExifTool {version} detected at {executable}.")


class _DateTimeWriteTask(QRunnable):
    """Write and verify a prepared date correction independently per photo."""

    def __init__(self, entries: list[tuple[Path, MetadataDocument, dict[str, str]], ...],
                 service: MetadataService) -> None:
        super().__init__()
        self.entries = list(entries)
        self.service = service
        self.signals = _GpsBatchSignals()

    def run(self) -> None:
        outcomes: list[tuple[Path, MetadataWriteResult | str]] = []
        total = len(self.entries)
        for index, (path, document, changes) in enumerate(self.entries, start=1):
            try:
                result = self.service.write(path, document, changes)
                outcomes.append((path, result))
            except Exception as error:
                logger.exception("Date/time correction failed for %s", path)
                outcomes.append((path, str(error)))
            self.signals.progress.emit(index, total)
        self.signals.completed.emit(("date/time correction", outcomes))


class _PostCaptureExportSignals(QObject):
    progress = Signal(int, int)
    completed = Signal(object)


class _PostCaptureExportTask(QRunnable):
    """Render selected photo derivatives away from the UI thread."""

    def __init__(self, photos: list[PhotoRecord], options: ExportOptions,
                 overlay: OverlayOptions, names: dict[str, str],
                 service: MetadataService, map_service: StaticMapService) -> None:
        super().__init__()
        self.photos, self.options, self.overlay = photos, options, overlay
        self.names, self.service, self.map_service = names, service, map_service
        self.signals = _PostCaptureExportSignals()

    def run(self) -> None:
        exporter = PostCaptureExportService(self.service)
        logo = None
        if self.overlay.show_logo and self.overlay.logo_path:
            try:
                with Image.open(self.overlay.logo_path) as image:
                    logo = image.convert("RGBA").copy()
            except (OSError, ValueError):
                logger.warning("Could not load post-capture watermark: %s", self.overlay.logo_path)
        outcomes: list[tuple[Path, ExportOutcome | str]] = []
        total = len(self.photos)
        for index, photo in enumerate(self.photos, start=1):
            try:
                result = exporter.export_one(
                    photo.path, self.options, self.overlay,
                    map_provider=self.map_service.render, logo=logo,
                    output_name=self.names.get(str(photo.path)),
                )
                outcomes.append((photo.path, result))
            except Exception as error:
                logger.exception("Post-capture export failed for %s", photo.path)
                outcomes.append((photo.path, str(error)))
            self.signals.progress.emit(index, total)
        self.signals.completed.emit(outcomes)


class MainWindow(QMainWindow):
    """Responsive photo workspace with navigable desktop sections."""

    navigation_changed = Signal(str)

    _PAGES: tuple[tuple[str, str, str, str, QStyle.StandardPixmap], ...] = (
        (
            "dashboard",
            "Dashboard",
            "Your workspace",
            "A clear overview of your photo library.",
            QStyle.StandardPixmap.SP_ComputerIcon,
        ),
        (
            "library",
            "Photo Library",
            "Photo library",
            "Browse, search and select photos in your workspace.",
            QStyle.StandardPixmap.SP_DirOpenIcon,
        ),
        (
            "gps",
            "GPS Map",
            "GPS map",
            "Inspect photo locations, edit GPS, and browse online or local maps.",
            QStyle.StandardPixmap.SP_DialogApplyButton,
        ),
        (
            "metadata",
            "Metadata Editor",
            "Metadata editor",
            "Inspect and edit camera, exposure, GPS and copyright details.",
            QStyle.StandardPixmap.SP_FileDialogDetailedView,
        ),
        (
            "date-time",
            "Date & Time",
            "Date & time",
            "Apply a capture date and time to the selected photos.",
            QStyle.StandardPixmap.SP_BrowserReload,
        ),
        (
            "post-capture",
            "Post-Capture Editor",
            "Post-capture editor",
            "Create timestamped and location-aware image derivatives.",
            QStyle.StandardPixmap.SP_DialogSaveButton,
        ),
        (
            "batch",
            "Batch Processing",
            "Batch processing",
            "Apply verified metadata changes to large photo selections.",
            QStyle.StandardPixmap.SP_ArrowRight,
        ),
        (
            "export",
            "Export Manager",
            "Export manager",
            "Export the library's photo metadata to a CSV file.",
            QStyle.StandardPixmap.SP_DialogSaveButton,
        ),
        (
            "cameras",
            "Camera Profiles",
            "Camera profiles",
            "Explore camera models represented in your library.",
            QStyle.StandardPixmap.SP_DriveHDIcon,
        ),
        (
            "settings",
            "Settings",
            "Settings",
            "Adjust the photo gallery and workspace behavior.",
            QStyle.StandardPixmap.SP_FileDialogContentsView,
        ),
    )

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("GeoTag Studio")
        self.setMinimumSize(1120, 700)
        self.resize(1440, 880)
        self._settings = QSettings("GeoTag Studio", "GeoTag Studio")
        apply_packaged_defaults(self._settings)
        configured_tool = str(self._settings.value("exiftool_path", "")).strip()
        if configured_tool and Path(configured_tool).is_file():
            os.environ["GEOTAG_STUDIO_EXIFTOOL"] = configured_tool
        backup_value = str(self._settings.value("backup_directory", "")).strip()
        backup_directory = Path(backup_value) if backup_value else self._default_backup_directory()
        self._navigation_buttons: dict[str, QPushButton] = {}
        self._page_indexes: dict[str, int] = {}
        self._workers: list[_PhotoImportWorker] = []
        self._dependency_check_task: _DependencyCheckTask | None = None
        self._metadata_service = MetadataService(
            backup_directory=backup_directory,
            automatic_backup=self._settings.value("automatic_backup", True, type=bool),
        )
        self._processing_history = ProcessingHistory()
        self._metadata_cache: dict[str, MetadataDocument] = {}
        self._metadata_workers: list[_MetadataTask] = []
        self._metadata_busy_paths: set[str] = set()
        self._gps_batch_workers: list[_GpsBatchTask] = []
        self._date_time_workers: list[QRunnable] = []
        self._batch_worker: BatchWorker | None = None
        self._batch_processor = BatchProcessor(
            self._metadata_service, self._processing_history
        )
        self._batch_retry_jobs: list[BatchJob] = []
        self._batch_locked_paths: set[str] = set()
        self._batch_failed_count = 0
        self._batch_summary: BatchSummary | None = None
        self._gps_lookup_workers: list[_GpsLookupTask] = []
        self._gps_lookup_generation = 0
        self._post_capture_import_pending = False
        self._post_capture_pick_active = False
        self._post_capture_export_task: _PostCaptureExportTask | None = None
        self._geocoding_service = NominatimService()
        self._active_metadata_dialog: MetadataEditorDialog | None = None
        self._inspected_path_key: str | None = None

        self._load_stylesheet()
        self._build_layout()
        self._create_shortcuts()
        self._restore_settings()
        self._update_library_views()

    def _load_stylesheet(self) -> None:
        stylesheet_path = resource_path("resources/styles/app.qss")
        self.setStyleSheet(stylesheet_path.read_text(encoding="utf-8"))

    def _build_layout(self) -> None:
        root = QWidget(self)
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        content_row = QHBoxLayout()
        content_row.setSpacing(0)
        self._build_sidebar(content_row)
        self._build_workspace(content_row)

        self._inspector = MetadataInspector()
        content_row.addWidget(self._inspector)
        root_layout.addLayout(content_row, 1)

        self._build_status_bar(root_layout)
        self.setCentralWidget(root)
        self._inspector.edit_requested.connect(self._edit_metadata)

    def _build_sidebar(self, content_row: QHBoxLayout) -> None:
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(235)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(17, 22, 15, 17)
        layout.setSpacing(5)
        self._navigation_group = QButtonGroup(sidebar)
        self._navigation_group.idClicked.connect(self._navigate_to_page_index)

        brand = QHBoxLayout()
        brand.setContentsMargins(4, 0, 0, 0)
        brand.setSpacing(11)
        mark = QLabel("G")
        mark.setObjectName("brandMark")
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand.addWidget(mark)
        brand_text = QVBoxLayout()
        brand_text.setSpacing(1)
        brand_name = QLabel("GeoTag Studio")
        brand_name.setObjectName("brandName")
        tagline = QLabel("PHOTO WORKSPACE")
        tagline.setObjectName("brandTagline")
        brand_text.addWidget(brand_name)
        brand_text.addWidget(tagline)
        brand.addLayout(brand_text, 1)
        layout.addLayout(brand)
        layout.addSpacing(25)

        section_label = QLabel("WORKSPACE")
        section_label.setObjectName("sidebarSectionLabel")
        layout.addWidget(section_label)
        layout.addSpacing(6)

        for page_index, (page_id, label, _, description, icon) in enumerate(
            self._PAGES
        ):
            button = QPushButton(label)
            button.setObjectName("navigationButton")
            button.setCheckable(True)
            button.setIcon(self.style().standardIcon(icon))
            button.setIconSize(self._icon_size(16))
            button.setToolTip(description)
            button.setAccessibleName(label)
            self._navigation_group.addButton(button, page_index)
            self._navigation_buttons[page_id] = button
            layout.addWidget(button)

        layout.addStretch(1)
        separator = QFrame()
        separator.setObjectName("sidebarDivider")
        separator.setFixedHeight(1)
        layout.addWidget(separator)
        footer = QLabel("LOCAL WORKSPACE\nYour original photos stay untouched.")
        footer.setObjectName("sidebarFooter")
        footer.setWordWrap(True)
        layout.addWidget(footer)
        content_row.addWidget(sidebar)

    def _build_workspace(self, content_row: QHBoxLayout) -> None:
        workspace = QWidget()
        layout = QVBoxLayout(workspace)
        layout.setContentsMargins(22, 18, 19, 13)
        layout.setSpacing(14)

        toolbar = QFrame()
        toolbar.setObjectName("topToolbar")
        toolbar_layout = QHBoxLayout(toolbar)
        toolbar_layout.setContentsMargins(15, 11, 12, 11)
        toolbar_layout.setSpacing(10)

        title_block = QVBoxLayout()
        title_block.setSpacing(2)
        self._page_title = QLabel()
        self._page_title.setObjectName("pageTitle")
        self._page_description = QLabel()
        self._page_description.setObjectName("pageDescription")
        title_block.addWidget(self._page_title)
        title_block.addWidget(self._page_description)
        toolbar_layout.addLayout(title_block, 1)

        self._search_input = QLineEdit()
        self._search_input.setObjectName("searchInput")
        self._search_input.setPlaceholderText("Search photos…  Ctrl+F")
        self._search_input.setClearButtonEnabled(True)
        self._search_input.setToolTip("Filter by file name, camera model or GPS status")
        self._search_input.setMaximumWidth(250)
        self._search_input.textChanged.connect(self._filter_photos)
        toolbar_layout.addWidget(self._search_input)

        self._import_button = QToolButton()
        self._import_button.setText("Import")
        self._import_button.setObjectName("toolbarPrimaryButton")
        self._import_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self._import_button.setIcon(
            self.style().standardIcon(QStyle.StandardPixmap.SP_DirOpenIcon)
        )
        self._import_button.setToolTip("Import photos from files or a folder (Ctrl+O)")
        self._import_button.clicked.connect(self._choose_import_source)
        toolbar_layout.addWidget(self._import_button)
        layout.addWidget(toolbar)

        self._page_stack = QStackedWidget()
        self._page_stack.currentChanged.connect(self._page_changed)
        self._page_builders = {
            "dashboard": self._create_dashboard_page,
            "library": self._create_library_page,
            "gps": self._create_gps_page,
            "metadata": self._create_metadata_page,
            "date-time": self._create_date_time_page,
            "post-capture": self._create_post_capture_page,
            "batch": self._create_batch_page,
            "export": self._create_export_page,
            "cameras": self._create_camera_profiles_page,
            "settings": self._create_settings_page,
        }
        for page_id in self._page_builders:
            self._page_indexes[page_id] = self._page_stack.addWidget(
                self._page_builders[page_id]()
            )

        layout.addWidget(self._page_stack, 1)
        content_row.addWidget(workspace, 1)

    def _build_status_bar(self, root_layout: QVBoxLayout) -> None:
        status_bar = QStatusBar()
        status_bar.setObjectName("appStatusBar")
        self._status_label = QLabel("Ready · metadata edits are backed up and verified")
        self._status_label.setObjectName("statusMessage")
        status_bar.addWidget(self._status_label, 1)
        self._selection_status = QLabel("0 selected")
        self._selection_status.setObjectName("statusDetail")
        status_bar.addPermanentWidget(self._selection_status)
        self._progress_bar = QProgressBar()
        self._progress_bar.setObjectName("importProgress")
        self._progress_bar.setFixedWidth(155)
        self._progress_bar.setMaximumHeight(14)
        self._progress_bar.setVisible(False)
        status_bar.addPermanentWidget(self._progress_bar)
        root_layout.addWidget(status_bar)

    @staticmethod
    def _icon_size(size: int) -> QSize:
        return QSize(size, size)

    def _create_dashboard_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 3, 0, 0)
        layout.setSpacing(16)

        welcome = QFrame()
        welcome.setObjectName("welcomeCard")
        welcome_layout = QVBoxLayout(welcome)
        welcome_layout.setContentsMargins(26, 22, 26, 22)
        welcome_layout.setSpacing(10)
        eyebrow = QLabel("GEO TAG STUDIO  /  PHOTO WORKSPACE")
        eyebrow.setObjectName("eyebrow")
        headline = QLabel("A little more context for every photo.")
        headline.setObjectName("welcomeTitle")
        headline.setWordWrap(True)
        description = QLabel(
            "Build a searchable library, review photo details and make explicit "
            "metadata edits with automatic backups."
        )
        description.setObjectName("welcomeDescription")
        description.setWordWrap(True)
        actions = QHBoxLayout()
        add_photos = QPushButton("Import photos")
        add_photos.setObjectName("primaryButton")
        add_photos.clicked.connect(self._choose_import_source)
        open_library = QPushButton("Open photo library")
        open_library.setObjectName("secondaryButton")
        open_library.clicked.connect(lambda: self.navigate_to("library"))
        actions.addWidget(add_photos)
        actions.addWidget(open_library)
        actions.addStretch(1)
        welcome_layout.addWidget(eyebrow)
        welcome_layout.addWidget(headline)
        welcome_layout.addWidget(description)
        welcome_layout.addLayout(actions)
        layout.addWidget(welcome)

        summary_heading = QLabel("YOUR LIBRARY")
        summary_heading.setObjectName("sectionHeading")
        layout.addWidget(summary_heading)

        summary_row = QHBoxLayout()
        summary_row.setSpacing(12)
        self._dashboard_stats: dict[str, QLabel] = {}
        for key, title, caption in (
            ("photos", "0", "Photos in library"),
            ("located", "0", "With GPS coordinates"),
            ("cameras", "0", "Camera models"),
        ):
            card = self._create_summary_card(title, caption)
            value = card.findChild(QLabel, "summaryValue")
            if value is not None:
                self._dashboard_stats[key] = value
            summary_row.addWidget(card, 1)
        layout.addLayout(summary_row)

        next_steps = QFrame()
        next_steps.setObjectName("pageCard")
        next_layout = QVBoxLayout(next_steps)
        next_layout.setContentsMargins(20, 17, 20, 17)
        next_layout.setSpacing(8)
        next_title = QLabel("A workspace that follows your workflow")
        next_title.setObjectName("cardTitle")
        next_description = QLabel(
            "Browse photo thumbnails, review the inspector, work with existing GPS "
            "coordinates or export library details for later use."
        )
        next_description.setObjectName("bodyText")
        next_description.setWordWrap(True)
        next_layout.addWidget(next_title)
        next_layout.addWidget(next_description)
        layout.addWidget(next_steps)
        layout.addStretch(1)
        return page

    def _create_library_page(self) -> QWidget:
        self._gallery = PhotoGallery()
        self._gallery.request_import.connect(self._choose_import_source)
        self._gallery.files_dropped.connect(self._import_dropped_paths)
        self._gallery.selection_changed.connect(self._selection_changed)
        self._gallery.post_capture_requested.connect(self._open_post_capture_selected)
        self._gallery.remove_requested.connect(self._remove_photos)
        return self._gallery

    def _create_post_capture_page(self) -> QWidget:
        self._post_capture_editor = PostCaptureEditor(self._metadata_service, self._settings)
        self._post_capture_editor.open_photos_requested.connect(self._open_post_capture_files)
        self._post_capture_editor.export_requested.connect(self._start_post_capture_export)
        self._post_capture_editor.gps_pick_requested.connect(self._begin_post_capture_gps_pick)
        self._post_capture_editor.address_lookup_requested.connect(self._post_capture_address_lookup)
        self._post_capture_editor.set_map_source(
            str(self._settings.value("map_source", "online")),
            Path(str(self._settings.value("offline_map_path", "")))
            if str(self._settings.value("offline_map_path", "")).strip() else None,
        )
        return self._post_capture_editor

    def _open_post_capture_selected(self, photos: object) -> None:
        selected = [photo for photo in photos if isinstance(photo, PhotoRecord)]
        if not selected:
            self._show_information("Select one or more photos in the library first.")
            return
        self._post_capture_import_pending = False
        self._post_capture_editor.set_photos(selected)
        self.navigate_to("post-capture")

    def _open_post_capture_files(self, paths: object) -> None:
        if isinstance(paths, (list, tuple)) and paths:
            self._post_capture_import_pending = True
            self._start_import([Path(path) for path in paths])

    def _begin_post_capture_gps_pick(self) -> None:
        self._post_capture_pick_active = True
        self.navigate_to("gps")
        self._status_label.setText("Click the map to choose the location shown on the photo overlay.")

    def _post_capture_address_lookup(self, latitude: float, longitude: float) -> None:
        try:
            coordinates = GPSCoordinates(latitude, longitude)
        except ValueError as error:
            self._post_capture_editor.set_export_finished(str(error))
            return
        self._start_gps_lookup(
            "post-capture-reverse", coordinates,
            lambda point=coordinates: self._geocoding_service.reverse(point),
        )

    def _start_post_capture_export(self, photos_value: object, options: object,
                                   overlay: object, names_value: object) -> None:
        if self._post_capture_export_task is not None:
            return
        photos = [photo for photo in photos_value if isinstance(photo, PhotoRecord)]
        if not isinstance(options, ExportOptions) or not isinstance(overlay, OverlayOptions) or not photos:
            self._post_capture_editor.set_export_finished("Export request was invalid.")
            return
        names = names_value if isinstance(names_value, dict) else {}
        mode = str(self._settings.value("map_source", "online"))
        map_path_text = str(self._settings.value("offline_map_path", "")).strip()
        map_service = StaticMapService.from_preference(mode, Path(map_path_text) if map_path_text else None)
        worker = _PostCaptureExportTask(photos, options, overlay, names, self._metadata_service, map_service)
        self._post_capture_export_task = worker
        worker.signals.progress.connect(self._post_capture_export_progress)
        worker.signals.completed.connect(lambda outcomes, task=worker: self._post_capture_export_completed(task, outcomes))
        self._progress_bar.setRange(0, len(photos))
        self._progress_bar.setValue(0)
        self._progress_bar.setVisible(True)
        QThreadPool.globalInstance().start(worker)

    def _post_capture_export_progress(self, current: int, total: int) -> None:
        self._progress_bar.setRange(0, total)
        self._progress_bar.setValue(current)
        self._status_label.setText(f"Rendering photo derivativesâ€¦ {current} of {total}")

    def _post_capture_export_completed(self, worker: _PostCaptureExportTask, outcomes: object) -> None:
        if self._post_capture_export_task is worker:
            self._post_capture_export_task = None
        self._progress_bar.setVisible(False)
        results = list(outcomes) if isinstance(outcomes, (list, tuple)) else []
        successes = [result for _, result in results if isinstance(result, ExportOutcome)]
        failures = [(path, result) for path, result in results if isinstance(result, str)]
        message = f"Exported {len(successes)} photo(s); {len(failures)} failed."
        self._post_capture_editor.set_export_finished(message)
        self._status_label.setText(message)
        if failures:
            detail = "\n".join(f"{path.name}: {error}" for path, error in failures[:12])
            QMessageBox.warning(self, "Post-capture export", f"{message}\n\n{detail}")
        else:
            QMessageBox.information(self, "Post-capture export", message)

    def _create_gps_page(self) -> QWidget:
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(12)
        self._gps_editor = GpsEditor()
        self._gps_editor.setMaximumWidth(360)
        self._gps_editor.coordinates_changed.connect(
            self._gps_editor_coordinates_changed
        )
        self._gps_editor.apply_requested.connect(self._apply_gps_coordinates)
        self._gps_editor.remove_requested.connect(self._remove_gps_coordinates)
        self._gps_editor.copy_requested.connect(self._copy_gps_from_photo)
        self._gps_editor.place_search_requested.connect(self._search_gps_place)
        self._gps_editor.reverse_geocode_requested.connect(
            self._reverse_geocode_location
        )
        self._gps_editor.zoom_requested.connect(self._map_panel_zoom_to_selected)
        self._map_panel = MapPanel()
        self._map_panel.source_changed.connect(self._map_source_changed)
        self._map_panel.coordinates_selected.connect(
            self._map_coordinates_selected
        )
        self._map_panel.photo_selected.connect(self._select_photo_from_map)
        gpx_button = QPushButton("Geotag from GPX…")
        gpx_button.setObjectName("secondaryButton")
        gpx_button.clicked.connect(self._open_gpx_geotagger)
        self._gps_editor.layout().addWidget(gpx_button)
        layout.addWidget(self._gps_editor)
        layout.addWidget(self._map_panel, 1)
        return page

    def _open_gpx_geotagger(self) -> None:
        """Open review-first GPX matching for selected photos or the whole library."""
        if self._batch_worker is not None or self._gps_batch_workers or self._metadata_busy_paths:
            self._show_information("Finish the active metadata operation before starting GPX geotagging.")
            return
        if not hasattr(self, "_gallery") or not self._gallery.photos:
            self._show_information("Import photos before matching them to a GPX track.")
            return
        selected = self._gallery.selected_photos
        photos = selected or self._gallery.photos
        dialog = GPXTrackDialog(photos, self._batch_processor, self._map_panel, self)
        dialog.exec()
        self._map_panel.set_photos(self._gallery.photos, self._gallery.selected_photos)

    def _create_metadata_page(self) -> QWidget:
        return self._action_page(
            "The inspector follows your selection",
            "Select a photo in the library to load its camera, lens, exposure, image, "
            "GPS and date metadata. Edit supported fields with automatic backup "
            "and write verification.",
            "Edit selected metadata",
            self._edit_metadata,
        )

    def _create_date_time_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(
            self._info_card(
                "Adjust the selected photos",
                "Correct existing EXIF timestamps for selected photos. Signed time "
                "adjustments preserve each timestamp's wall clock and GPS timestamps. "
                "Each file is backed up and verified.",
            )
        )

        card = QFrame()
        card.setObjectName("pageCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(22, 20, 22, 20)
        card_layout.setSpacing(14)
        heading = QLabel("Time correction")
        heading.setObjectName("cardTitle")
        form = QFormLayout()
        self._date_hours = self._time_delta_input()
        self._date_minutes = self._time_delta_input()
        self._date_seconds = self._time_delta_input()
        form.addRow("Add / subtract hours", self._date_hours)
        form.addRow("Add / subtract minutes", self._date_minutes)
        form.addRow("Add / subtract seconds", self._date_seconds)
        self._date_timezone_enabled = QCheckBox("Set explicit EXIF timezone offset")
        self._date_timezone_offset = QLineEdit()
        self._date_timezone_offset.setPlaceholderText("e.g. +08:00 or -05:30")
        self._date_timezone_offset.setEnabled(False)
        self._date_timezone_enabled.toggled.connect(self._date_timezone_offset.setEnabled)
        self._date_timezone_enabled.toggled.connect(self._update_date_action)
        self._date_timezone_offset.textChanged.connect(self._update_date_action)
        form.addRow(self._date_timezone_enabled)
        form.addRow("UTC offset (clock time is not converted)", self._date_timezone_offset)
        self._set_exact_timestamp = QCheckBox(
            "Set capture, digitized, and modified timestamps to one value"
        )
        self._exact_timestamp = QDateTimeEdit()
        self._exact_timestamp.setCalendarPopup(True)
        self._exact_timestamp.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self._exact_timestamp.setDateTime(QDateTime.currentDateTime())
        self._exact_timestamp.setEnabled(False)
        self._set_exact_timestamp.toggled.connect(self._exact_timestamp.setEnabled)
        self._set_exact_timestamp.toggled.connect(self._set_delta_controls_enabled)
        self._set_exact_timestamp.toggled.connect(self._update_date_action)
        form.addRow(self._set_exact_timestamp)
        form.addRow("Local wall-clock date and time", self._exact_timestamp)
        self._apply_date_button = QPushButton("Preview date and time changes…")
        self._apply_date_button.setObjectName("primaryButton")
        self._apply_date_button.setEnabled(False)
        self._apply_date_button.clicked.connect(self._preview_date_correction)
        self._date_selection_hint = QLabel("Select one or more photos first.")
        self._date_selection_hint.setObjectName("bodyText")
        card_layout.addWidget(heading)
        card_layout.addLayout(form)
        note = QLabel(
            "DateTimeOriginal, CreateDate, and ModifyDate are shifted independently. "
            "GPSDateStamp and GPSTimeStamp are preserved."
        )
        note.setWordWrap(True)
        card_layout.addWidget(note)
        card_layout.addWidget(self._date_selection_hint)
        card_layout.addWidget(self._apply_date_button, 0, Qt.AlignmentFlag.AlignLeft)
        card_layout.addStretch(1)
        layout.addWidget(card)
        layout.addStretch(1)
        return page

    def _set_delta_controls_enabled(self, enabled: bool) -> None:
        for control in (self._date_hours, self._date_minutes, self._date_seconds):
            control.setEnabled(not enabled)

    @staticmethod
    def _time_delta_input() -> QSpinBox:
        field = QSpinBox()
        field.setRange(-9999, 9999)
        field.setKeyboardTracking(False)
        return field

    def _update_date_action(self, *_: object) -> None:
        selected = bool(self._gallery.selected_photos) if hasattr(self, "_gallery") else False
        offset_valid = (
            not self._date_timezone_enabled.isChecked()
            or bool(self._date_timezone_offset.text().strip())
        )
        self._apply_date_button.setEnabled(selected and offset_valid)

    def _create_batch_page(self) -> QWidget:
        self._batch_panel = BatchProcessingPanel()
        self._batch_panel.process_requested.connect(self._start_batch_processing)
        self._batch_panel.cancel_requested.connect(self._cancel_batch_processing)
        self._batch_panel.retry_requested.connect(self._retry_batch_processing)
        self._batch_panel.report_requested.connect(self._save_batch_error_report)
        self._batch_panel.history_requested.connect(self._show_processing_history)
        self._batch_panel.recovery_requested.connect(self._recover_interrupted_batch)
        self._batch_panel.output_browse_requested.connect(self._choose_batch_output)
        return self._batch_panel

    def _create_export_page(self) -> QWidget:
        return self._action_page(
            "Export your photo metadata",
            "Create a CSV summary of every photo in the current library. The export "
            "contains file names, camera and lens details, capture dates, GPS coordinates, "
            "descriptions and copyright.",
            "Export library metadata",
            self._export_metadata,
        )

    def _create_camera_profiles_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(
            self._info_card(
                "Camera profile manager",
                "Profiles help identify camera metadata and filter photos. Selecting a profile never writes EXIF. Camera make/model changes remain an explicit action in the metadata editor.",
            )
        )
        self._camera_custom_profiles = list(
            custom_profiles_from_json(str(self._settings.value("custom_camera_profiles", "[]")))
        )
        self._camera_profile_combo = QComboBox()
        self._camera_profile_combo.setObjectName("cameraProfileCombo")
        self._camera_profiles = [*builtin_profiles(), *self._camera_custom_profiles]
        for profile in self._camera_profiles:
            suffix = " · Custom" if profile.custom else ""
            self._camera_profile_combo.addItem(
                f"{profile.manufacturer} {profile.model}{suffix}", profile
            )
        self._camera_profile_combo.currentIndexChanged.connect(
            self._camera_profile_changed
        )
        profile_row = QHBoxLayout()
        profile_row.addWidget(QLabel("Manual camera selection"))
        profile_row.addWidget(self._camera_profile_combo, 1)
        self._add_camera_profile_button = QPushButton("Add custom profile…")
        self._add_camera_profile_button.setObjectName("secondaryButton")
        self._add_camera_profile_button.clicked.connect(self._add_custom_camera_profile)
        profile_row.addWidget(self._add_camera_profile_button)
        layout.addLayout(profile_row)
        self._camera_profile_details = QLabel()
        self._camera_profile_details.setObjectName("bodyText")
        self._camera_profile_details.setWordWrap(True)
        layout.addWidget(self._camera_profile_details)
        self._camera_metadata_details = QPlainTextEdit()
        self._camera_metadata_details.setObjectName("cameraMetadataDetails")
        self._camera_metadata_details.setReadOnly(True)
        self._camera_metadata_details.setMaximumHeight(155)
        layout.addWidget(self._camera_metadata_details)
        self._camera_profile_filter_button = QPushButton("Show photos matching profile")
        self._camera_profile_filter_button.setObjectName("secondaryButton")
        self._camera_profile_filter_button.clicked.connect(self._filter_by_camera_profile)
        layout.addWidget(self._camera_profile_filter_button, 0, Qt.AlignmentFlag.AlignRight)
        layout.addWidget(
            self._info_card(
                "Detected cameras in this library",
                "Detected make and model values come from EXIF. Select a detected row to filter the library.",
            )
        )
        self._camera_table = QTableWidget(0, 2)
        self._camera_table.setObjectName("dataTable")
        self._camera_table.setHorizontalHeaderLabels(("Camera model", "Photos"))
        self._configure_table(self._camera_table)
        self._camera_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self._camera_table.itemSelectionChanged.connect(
            self._camera_table_selection_changed
        )
        self._camera_table.itemDoubleClicked.connect(self._show_camera_from_item)
        layout.addWidget(self._camera_table, 1)
        self._show_camera_button = QPushButton("Show camera photos in library")
        self._show_camera_button.setObjectName("secondaryButton")
        self._show_camera_button.setEnabled(False)
        self._show_camera_button.clicked.connect(self._show_selected_camera)
        layout.addWidget(self._show_camera_button, 0, Qt.AlignmentFlag.AlignRight)
        self._camera_profile_changed()
        return page

    def _camera_profile_changed(self, *_: object) -> None:
        profile = self._camera_profile_combo.currentData()
        if not isinstance(profile, CameraProfile):
            return
        exif_models = ", ".join(profile.exif_models) or "any model with this make"
        maker_support = (
            f"ExifTool maker-note group: {profile.maker_note_group} (decoded tag family supported)."
            if profile.maker_note_group
            else "ExifTool maker-note group: no built-in manufacturer mapping."
        )
        camera_raw = ", ".join(profile.camera_raw_formats) or "varies by model"
        app_raw = ", ".join(sorted(ext.lstrip(".").upper() for ext in SUPPORTED_EXTENSIONS))
        raw_supported = sorted(set(profile.camera_raw_formats) & {ext.lstrip(".").upper() for ext in SUPPORTED_EXTENSIONS})
        raw_status = ", ".join(raw_supported) if raw_supported else "none of this profile's listed RAW extensions"
        self._camera_profile_details.setText(
            f"EXIF make/model match: {profile.manufacturer} · {exif_models}\n"
            f"Camera RAW families (reference): {camera_raw}. Supported here: {raw_status}.\n"
            f"GeoTag Studio import formats: {app_raw}. {maker_support}"
        )
        self._update_camera_metadata_details()

    def _update_camera_metadata_details(self) -> None:
        if not hasattr(self, "_camera_metadata_details"):
            return
        selected = self._gallery.selected_photos if hasattr(self, "_gallery") else []
        if not selected:
            self._camera_metadata_details.setPlainText(
                "Select one photo in the library to inspect its detected camera and lens metadata."
            )
            return
        photo = selected[0]
        profile = self._camera_profile_combo.currentData()
        match = isinstance(profile, CameraProfile) and profile.matches(
            photo.camera_make, photo.camera_model
        )
        values = (
            f"Selected photo: {photo.path.name}\n"
            f"Detected EXIF make: {photo.camera_make or 'Not present'}\n"
            f"Detected EXIF model: {photo.camera_model or 'Not present'}\n"
            f"Lens: {photo.lens if photo.lens != 'Unknown lens' else 'Not present'}\n"
            f"ISO: {photo.iso or 'Not present'} · Aperture: {photo.aperture or 'Not present'} · "
            f"Shutter: {photo.shutter_speed or 'Not present'} · Focal length: {photo.focal_length or 'Not present'}\n"
            f"Selected profile match: {'Yes' if match else 'No'}\n"
            "Maker notes: retained in the source file; profile selection does not edit metadata."
        )
        self._camera_metadata_details.setPlainText(values)

    def _filter_by_camera_profile(self) -> None:
        profile = self._camera_profile_combo.currentData()
        if not isinstance(profile, CameraProfile):
            return
        search_value = profile.exif_models[0] if profile.exif_models else profile.manufacturer
        self._search_input.setText(search_value)
        self.navigate_to("library")

    def _add_custom_camera_profile(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Add custom camera profile")
        dialog.setMinimumWidth(430)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        manufacturer = QLineEdit()
        model = QLineEdit()
        aliases = QLineEdit()
        formats = QLineEdit()
        aliases.setPlaceholderText("Comma-separated EXIF model aliases (optional)")
        formats.setPlaceholderText("For example: CR3, NEF, RAF (informational)")
        form.addRow("Manufacturer", manufacturer)
        form.addRow("Profile name", model)
        form.addRow("EXIF model aliases", aliases)
        form.addRow("Camera RAW formats", formats)
        layout.addLayout(form)
        layout.addWidget(QLabel("A custom profile is descriptive and never changes photo metadata."))
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        make_text, model_text = manufacturer.text().strip(), model.text().strip()
        if not make_text or not model_text:
            self._show_information("Enter both a manufacturer and profile name.")
            return
        aliases_list = tuple(item.strip() for item in aliases.text().split(",") if item.strip())
        profile = CameraProfile(
            f"custom-{len(self._camera_custom_profiles) + 1}", make_text, model_text,
            aliases_list, normalize_camera_formats(formats.text()), True,
        )
        self._camera_custom_profiles.append(profile)
        self._settings.setValue(
            "custom_camera_profiles", custom_profiles_to_json(self._camera_custom_profiles)
        )
        self._camera_profiles.append(profile)
        self._camera_profile_combo.addItem(
            f"{profile.manufacturer} {profile.model} · Custom", profile
        )
        self._default_camera_combo.addItem(
            f"{profile.manufacturer} {profile.model} · Custom", profile.profile_id
        )
        self._camera_profile_combo.setCurrentIndex(self._camera_profile_combo.count() - 1)

    def _create_settings_page(self) -> QWidget:
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 2, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(12)
        layout.addWidget(
            self._info_card(
                "GeoTag Studio settings",
                "Preferences are stored for this Windows user. Metadata defaults are "
                "editor presets and are only written after you confirm a photo edit.",
            )
        )

        appearance = self._settings_card("General")
        appearance_layout = appearance.layout()
        form = QFormLayout()
        self._theme_combo = QComboBox()
        self._theme_combo.addItem("Dark", "dark")
        self._theme_combo.addItem("Light", "light")
        self._theme_combo.addItem("System", "system")
        self._theme_combo.currentIndexChanged.connect(self._save_general_settings)
        self._language_combo = QComboBox()
        self._language_combo.addItem("English", "en")
        self._language_combo.setToolTip("English is currently the only bundled interface language.")
        self._language_combo.currentIndexChanged.connect(self._save_general_settings)
        form.addRow("Theme", self._theme_combo)
        form.addRow("Language", self._language_combo)
        self._default_import_path = QLineEdit()
        self._default_export_path = QLineEdit()
        self._default_import_path.setPlaceholderText("Use the home folder when empty")
        self._default_export_path.setPlaceholderText("Use the home folder when empty")
        form.addRow("Default import directory", self._directory_setting_row(self._default_import_path, "import_directory"))
        form.addRow("Default export directory", self._directory_setting_row(self._default_export_path, "export_directory"))
        appearance_layout.addLayout(form)
        self._thumbnail_size_label = QLabel("170 px")
        self._thumbnail_size_label.setObjectName("settingValue")
        self._thumbnail_slider = QSlider(Qt.Orientation.Horizontal)
        self._thumbnail_slider.setObjectName("settingSlider")
        self._thumbnail_slider.setRange(120, 220)
        self._thumbnail_slider.setSingleStep(10)
        self._thumbnail_slider.setPageStep(20)
        self._thumbnail_slider.valueChanged.connect(self._set_thumbnail_size)
        appearance_layout.addWidget(QLabel("Gallery thumbnail size"))
        appearance_layout.addWidget(self._thumbnail_slider)
        appearance_layout.addWidget(self._thumbnail_size_label)
        layout.addWidget(appearance)

        metadata_card = self._settings_card("Metadata defaults")
        metadata_form = QFormLayout()
        self._default_copyright = QLineEdit()
        self._default_photographer = QLineEdit()
        self._default_description = QLineEdit()
        self._default_timezone = QLineEdit()
        self._default_timezone.setPlaceholderText("±HH:MM, e.g. +08:00")
        for label, widget in (("Copyright", self._default_copyright), ("Photographer name", self._default_photographer), ("Image description", self._default_description), ("Default timezone offset", self._default_timezone)):
            metadata_form.addRow(label, widget)
            widget.editingFinished.connect(self._save_metadata_defaults)
        metadata_card.layout().addLayout(metadata_form)
        layout.addWidget(metadata_card)

        map_card = self._settings_card("Map")
        map_form = QFormLayout()
        self._map_source_combo = QComboBox()
        self._map_source_combo.addItem("Online · OpenStreetMap", "online")
        self._map_source_combo.addItem("Offline · XYZ tile directory", "xyz")
        self._map_source_combo.addItem("Offline · MBTiles file", "mbtiles")
        self._map_source_combo.currentIndexChanged.connect(self._save_map_settings)
        self._offline_map_path = QLineEdit()
        map_form.addRow("Default map source", self._map_source_combo)
        map_form.addRow("Offline map directory/file", self._directory_setting_row(self._offline_map_path, "offline_map_path", map_path=True))
        self._map_zoom_spin = QSpinBox()
        self._map_zoom_spin.setRange(1, 19)
        self._map_zoom_spin.valueChanged.connect(self._save_map_settings)
        map_form.addRow("Default map zoom", self._map_zoom_spin)
        map_card.layout().addLayout(map_form)
        layout.addWidget(map_card)

        backup_card = self._settings_card("Backup")
        backup_form = QFormLayout()
        self._automatic_backup = QCheckBox("Retain a backup after successful edits")
        self._automatic_backup.setToolTip(
            "A temporary full-file snapshot is always used for rollback. In-place batch operations retain journal backups for interruption recovery."
        )
        self._automatic_backup.toggled.connect(self._save_backup_settings)
        backup_form.addRow(self._automatic_backup)
        self._backup_path = QLineEdit()
        backup_form.addRow("Backup directory", self._directory_setting_row(self._backup_path, "backup_directory"))
        self._backup_retention = QComboBox()
        for label, data in (("Keep all", "all"), ("30 days", "30"), ("90 days", "90"), ("365 days", "365")):
            self._backup_retention.addItem(label, data)
        self._backup_retention.currentIndexChanged.connect(self._save_backup_settings)
        backup_form.addRow("Retention policy", self._backup_retention)
        backup_card.layout().addLayout(backup_form)
        layout.addWidget(backup_card)

        camera_card = self._settings_card("Camera")
        camera_form = QFormLayout()
        self._default_camera_combo = QComboBox()
        self._default_camera_combo.addItem("No default profile", "")
        for profile in builtin_profiles():
            self._default_camera_combo.addItem(f"{profile.manufacturer} {profile.model}", profile.profile_id)
        for profile in custom_profiles_from_json(str(self._settings.value("custom_camera_profiles", "[]"))):
            self._default_camera_combo.addItem(f"{profile.manufacturer} {profile.model} · Custom", profile.profile_id)
        self._default_camera_combo.currentIndexChanged.connect(self._set_default_camera_profile)
        camera_form.addRow("Default camera profile", self._default_camera_combo)
        manage_profiles = QPushButton("Manage custom camera profiles…")
        manage_profiles.setObjectName("secondaryButton")
        manage_profiles.clicked.connect(lambda: self.navigate_to("cameras"))
        camera_form.addRow(manage_profiles)
        camera_card.layout().addLayout(camera_form)
        layout.addWidget(camera_card)

        tools_card = self._settings_card("Tools and dependencies")
        tools_form = QFormLayout()
        self._exiftool_path = QLineEdit()
        self._exiftool_path.setPlaceholderText("Use PATH or bundled ExifTool when empty")
        self._exiftool_path.editingFinished.connect(self._save_exiftool_path)
        executable_row = QWidget()
        executable_layout = QHBoxLayout(executable_row)
        executable_layout.setContentsMargins(0, 0, 0, 0)
        executable_layout.addWidget(self._exiftool_path, 1)
        browse_exiftool = QPushButton("Browse…")
        browse_exiftool.setObjectName("secondaryButton")
        browse_exiftool.clicked.connect(self._browse_exiftool)
        executable_layout.addWidget(browse_exiftool)
        tools_form.addRow("ExifTool executable", executable_row)
        self._dependency_status = QLabel("Dependencies have not been checked.")
        self._dependency_status.setObjectName("bodyText")
        self._dependency_status.setWordWrap(True)
        self._verify_dependencies_button = QPushButton("Verify dependencies and detect version")
        self._verify_dependencies_button.setObjectName("secondaryButton")
        self._verify_dependencies_button.clicked.connect(self._verify_dependencies)
        tools_form.addRow(self._verify_dependencies_button)
        tools_form.addRow("Status", self._dependency_status)
        tools_card.layout().addLayout(tools_form)
        layout.addWidget(tools_card)

        library = self._settings_card("Library behavior")
        library_layout = library.layout()
        self._confirm_removal_checkbox = QCheckBox(
            "Confirm before removing photos from the library"
        )
        self._confirm_removal_checkbox.setObjectName("settingCheckBox")
        self._confirm_removal_checkbox.toggled.connect(
            lambda value: self._settings.setValue("confirm_removal", value)
        )
        library_layout.addWidget(self._confirm_removal_checkbox)
        layout.addWidget(library)
        layout.addStretch(1)
        scroll.setWidget(content)
        page_layout.addWidget(scroll)
        return page

    @staticmethod
    def _settings_card(title: str) -> QFrame:
        card = QFrame()
        card.setObjectName("pageCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(21, 18, 21, 18)
        layout.setSpacing(10)
        heading = QLabel(title)
        heading.setObjectName("cardTitle")
        layout.addWidget(heading)
        return card

    def _directory_setting_row(self, edit: QLineEdit, key: str, *, map_path: bool = False) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(edit, 1)
        button = QPushButton("Browse…")
        button.setObjectName("secondaryButton")
        button.clicked.connect(lambda: self._browse_setting_path(edit, key, map_path=map_path))
        layout.addWidget(button)
        edit.editingFinished.connect(lambda: self._save_directory_setting(edit, key))
        return row

    def _browse_setting_path(self, edit: QLineEdit, key: str, *, map_path: bool = False) -> None:
        start = edit.text().strip() or str(Path.home())
        if map_path and self._map_source_combo.currentData() == "mbtiles":
            value, _ = QFileDialog.getOpenFileName(self, "Select MBTiles map", start, "MBTiles (*.mbtiles *.mbt)")
        else:
            value = QFileDialog.getExistingDirectory(self, "Select directory", start)
        if value:
            edit.setText(value)
            self._save_directory_setting(edit, key)

    def _save_directory_setting(self, edit: QLineEdit, key: str) -> None:
        value = edit.text().strip()
        if value:
            checked = check_directory(value)
            if key == "offline_map_path" and self._map_source_combo.currentData() == "mbtiles":
                if not Path(value).is_file():
                    self._show_information("Choose an existing MBTiles database file.")
                    return
            elif not checked.valid:
                self._show_information(checked.message)
                return
        self._settings.setValue(key, value)
        if key == "backup_directory":
            self._metadata_service.backup_directory = Path(value) if value else self._default_backup_directory()
        if key == "offline_map_path":
            self._save_map_settings()

    @staticmethod
    def _default_backup_directory() -> Path:
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "GeoTag Studio" / "backups"

    def _save_general_settings(self, *_: object) -> None:
        self._settings.setValue("theme", self._theme_combo.currentData())
        self._settings.setValue("language", self._language_combo.currentData())
        self._apply_theme(str(self._theme_combo.currentData()))

    def _set_default_camera_profile(self, *_: object) -> None:
        profile_id = self._default_camera_combo.currentData()
        self._settings.setValue("default_camera_profile", profile_id)
        profile = next((item for item in self._camera_profiles if item.profile_id == profile_id), None)
        if profile is not None:
            index = self._camera_profile_combo.findData(profile)
            if index >= 0:
                self._camera_profile_combo.setCurrentIndex(index)

    def _apply_theme(self, theme: str) -> None:
        if theme == "system":
            self.setStyleSheet("")
            return
        stylesheet_path = resource_path("resources/styles/app.qss")
        stylesheet = stylesheet_path.read_text(encoding="utf-8")
        if theme == "light":
            stylesheet += """
QMainWindow, QWidget { background-color: #f2f5f9; color: #1d2938; }
#sidebar, #workspace { background-color: #e9eef5; }
#pageCard, #photoCard, #metadataCard { background-color: #ffffff; border-color: #d4dde8; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateTimeEdit, QPlainTextEdit, QTableWidget { background-color: #ffffff; color: #1d2938; border-color: #c8d2df; }
QPushButton, QToolButton { background-color: #e5edf6; color: #1d2938; border-color: #c8d2df; }
QLabel#bodyText, QLabel#cardTitle, QLabel#pageTitle, QLabel#pageDescription, QLabel#settingValue { color: #253448; }
"""
        self.setStyleSheet(stylesheet)

    def _save_metadata_defaults(self) -> None:
        offset = self._default_timezone.text().strip()
        if offset:
            try:
                offset = validate_utc_offset(offset)
            except ValueError as error:
                self._show_information(str(error))
                return
            self._default_timezone.setText(offset)
        for key, widget in (("default_copyright", self._default_copyright), ("default_photographer", self._default_photographer), ("default_description", self._default_description), ("default_timezone", self._default_timezone)):
            self._settings.setValue(key, widget.text().strip())
        if hasattr(self, "_batch_panel"):
            self._batch_panel.copyright_input.setText(self._default_copyright.text())
            self._batch_panel.description_input.setText(self._default_description.text())
            if offset:
                self._batch_panel.date_timezone_offset.setText(offset)
                self._batch_panel.date_timezone_enabled.setChecked(True)

    def _save_map_settings(self, *_: object) -> None:
        mode = str(self._map_source_combo.currentData())
        path = self._offline_map_path.text().strip()
        self._settings.setValue("map_source", mode)
        self._settings.setValue("offline_map_path", path)
        self._settings.setValue("map_default_zoom", self._map_zoom_spin.value())
        if hasattr(self, "_map_panel"):
            try:
                self._map_panel.configure_default_source(mode, Path(path) if path else None)
                self._map_panel.set_default_zoom(self._map_zoom_spin.value())
            except (OSError, ValueError, RuntimeError) as error:
                self._dependency_status.setText(f"Map source was not applied: {error}")

    def _save_backup_settings(self, *_: object) -> None:
        self._settings.setValue("automatic_backup", self._automatic_backup.isChecked())
        self._settings.setValue("backup_retention", self._backup_retention.currentData())
        self._metadata_service.automatic_backup = self._automatic_backup.isChecked()
        try:
            retention = normalize_retention_days(self._backup_retention.currentData())
            self._prune_backups_preserving_recovery(retention)
        except OSError:
            logger.warning("Backup retention cleanup failed", exc_info=True)

    def _prune_backups_preserving_recovery(self, retention: int | None) -> None:
        preserve: set[Path] = set()
        interrupted = getattr(self._processing_history, "interrupted_entries", None)
        if callable(interrupted):
            for entry in interrupted():
                backup = entry.get("backup_path")
                if backup:
                    preserve.add(Path(str(backup)))
        self._metadata_service.prune_backups(retention, preserve=preserve)

    def _save_exiftool_path(self) -> None:
        value = self._exiftool_path.text().strip()
        if value and not Path(value).is_file():
            self._show_information("Select an existing ExifTool executable.")
            return
        if value:
            os.environ["GEOTAG_STUDIO_EXIFTOOL"] = value
        else:
            os.environ.pop("GEOTAG_STUDIO_EXIFTOOL", None)
        self._settings.setValue("exiftool_path", value)

    def _browse_exiftool(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "Select ExifTool", self._exiftool_path.text().strip() or str(Path.home()), "ExifTool (exiftool.exe);;All files (*)")
        if filename:
            self._exiftool_path.setText(filename)
            self._save_exiftool_path()

    def _verify_dependencies(self) -> None:
        if self._dependency_check_task is not None:
            return
        task = _DependencyCheckTask(self._metadata_service.exiftool)
        self._dependency_check_task = task
        task.signals.completed.connect(self._dependency_check_completed)
        self._verify_dependencies_button.setEnabled(False)
        self._dependency_status.setText("Checking Python dependencies and ExifTool…")
        QThreadPool.globalInstance().start(task)

    def _dependency_check_completed(self, message: str) -> None:
        self._dependency_status.setText(message)
        self._dependency_check_task = None
        self._verify_dependencies_button.setEnabled(True)

    def _create_shortcuts(self) -> None:
        self._add_shortcut(
            "Import photos", QKeySequence.StandardKey.Open, self._choose_import_source
        )
        self._add_shortcut(
            "Select all photos",
            QKeySequence.StandardKey.SelectAll,
            self._select_all_photos,
        )
        self._add_shortcut(
            "Remove selected photos",
            QKeySequence.StandardKey.Delete,
            self._remove_selected_photos,
        )
        self._add_shortcut(
            "Focus photo search", QKeySequence("Ctrl+F"), self._focus_search
        )
        self._add_shortcut(
            "Export library metadata",
            QKeySequence("Ctrl+Shift+E"),
            self._export_metadata,
        )

    def _add_shortcut(
        self, text: str, sequence: QKeySequence, callback: Callable[[], None]
    ) -> None:
        action = QAction(text, self)
        action.setShortcut(sequence)
        action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        action.triggered.connect(callback)
        self.addAction(action)

    def _restore_settings(self) -> None:
        values = {
            self._theme_combo: str(self._settings.value("theme", "dark")),
            self._language_combo: str(self._settings.value("language", "en")),
            self._map_source_combo: str(self._settings.value("map_source", "online")),
        }
        for combo, value in values.items():
            index = combo.findData(value)
            if index >= 0:
                with QSignalBlocker(combo):
                    combo.setCurrentIndex(index)
        self._default_import_path.setText(str(self._settings.value("import_directory", "")))
        self._default_export_path.setText(str(self._settings.value("export_directory", "")))
        self._default_copyright.setText(str(self._settings.value("default_copyright", "")))
        self._default_photographer.setText(str(self._settings.value("default_photographer", "")))
        self._default_description.setText(str(self._settings.value("default_description", "")))
        self._default_timezone.setText(str(self._settings.value("default_timezone", "")))
        self._offline_map_path.setText(str(self._settings.value("offline_map_path", "")))
        self._backup_path.setText(str(self._metadata_service.backup_directory))
        self._exiftool_path.setText(str(self._settings.value("exiftool_path", "")))
        with QSignalBlocker(self._map_zoom_spin):
            self._map_zoom_spin.setValue(int(self._settings.value("map_default_zoom", 2)))
        with QSignalBlocker(self._automatic_backup):
            self._automatic_backup.setChecked(self._settings.value("automatic_backup", True, type=bool))
        with QSignalBlocker(self._backup_retention):
            retention_index = self._backup_retention.findData(str(self._settings.value("backup_retention", "all")))
            self._backup_retention.setCurrentIndex(max(0, retention_index))
        default_profile = str(self._settings.value("default_camera_profile", ""))
        profile_index = self._default_camera_combo.findData(default_profile)
        if profile_index >= 0:
            self._default_camera_combo.setCurrentIndex(profile_index)
        if hasattr(self, "_camera_profile_combo"):
            camera_index = self._camera_profile_combo.findData(
                next((profile for profile in self._camera_profiles if profile.profile_id == default_profile), None)
            )
            if camera_index >= 0:
                self._camera_profile_combo.setCurrentIndex(camera_index)
        with QSignalBlocker(self._thumbnail_slider):
            self._thumbnail_slider.setValue(
                int(self._settings.value("thumbnail_size", 170))
            )
        with QSignalBlocker(self._confirm_removal_checkbox):
            self._confirm_removal_checkbox.setChecked(
                self._settings.value("confirm_removal", True, type=bool)
            )
        self._metadata_service.automatic_backup = self._automatic_backup.isChecked()
        self._batch_panel.copyright_input.setText(self._default_copyright.text())
        self._batch_panel.description_input.setText(self._default_description.text())
        self._apply_theme(str(self._theme_combo.currentData()))
        if self._default_timezone.text().strip():
            try:
                normalized_timezone = validate_utc_offset(self._default_timezone.text())
                self._date_timezone_offset.setText(normalized_timezone)
                self._date_timezone_enabled.setChecked(True)
                self._batch_panel.date_timezone_offset.setText(normalized_timezone)
                self._batch_panel.date_timezone_enabled.setChecked(True)
            except ValueError:
                self._status_label.setText("Saved default timezone is invalid; update it in Settings.")
        warnings = []
        for label, edit in (("import", self._default_import_path), ("export", self._default_export_path)):
            if edit.text().strip() and not check_directory(edit.text()).valid:
                warnings.append(f"{label} directory is unavailable")
        backup_path = self._metadata_service.backup_directory
        if backup_path.exists() and not backup_path.is_dir():
            warnings.append("backup path is not a directory")
        elif not backup_path.exists() and not backup_path.parent.is_dir():
            warnings.append("backup directory parent is unavailable")
        tool_path = self._exiftool_path.text().strip()
        if tool_path and not Path(tool_path).is_file():
            warnings.append("configured ExifTool path is unavailable")
        try:
            self._map_panel.configure_default_source(
                str(self._map_source_combo.currentData()),
                Path(self._offline_map_path.text()) if self._offline_map_path.text().strip() else None,
            )
            self._map_panel.set_default_zoom(self._map_zoom_spin.value())
        except (OSError, ValueError, RuntimeError) as error:
            warnings.append(f"saved map source unavailable ({error})")
            with QSignalBlocker(self._map_source_combo):
                self._map_source_combo.setCurrentIndex(self._map_source_combo.findData("online"))
            self._map_panel.configure_default_source("online")
        try:
            days = normalize_retention_days(self._backup_retention.currentData())
            self._prune_backups_preserving_recovery(days)
        except (OSError, ValueError):
            warnings.append("backup retention cleanup could not be completed")
        if warnings:
            self._status_label.setText("Settings check: " + "; ".join(warnings))
        self._verify_dependencies()

    def _map_source_changed(self, mode: str, path: str) -> None:
        index = self._map_source_combo.findData(mode)
        if index >= 0:
            with QSignalBlocker(self._map_source_combo):
                self._map_source_combo.setCurrentIndex(index)
        self._offline_map_path.setText(path)
        self._settings.setValue("map_source", mode)
        self._settings.setValue("offline_map_path", path)

    def _build_and_show_page(self, page_id: str) -> None:
        self._page_stack.setCurrentIndex(self._page_indexes[page_id])

    def navigate_to(self, page_id: str) -> None:
        """Display a workspace section by its stable navigation identifier."""
        if page_id not in self._page_indexes:
            raise ValueError(f"Unknown page: {page_id}")
        self._build_and_show_page(page_id)

    def _navigate_to_page_index(self, page_index: int) -> None:
        self.navigate_to(self._PAGES[page_index][0])

    def _page_changed(self, page_index: int) -> None:
        page_id = self._PAGES[page_index][0]
        title = self._PAGES[page_index][2]
        description = self._PAGES[page_index][3]
        self._page_title.setText(title)
        self._page_description.setText(description)
        self._search_input.setVisible(page_id in {"dashboard", "library"})
        for button_id, button in self._navigation_buttons.items():
            button.setChecked(button_id == page_id)
        self.navigation_changed.emit(page_id)

    def _choose_import_source(self) -> None:
        menu = self._import_button.menu()
        if menu is None:
            from PySide6.QtWidgets import QMenu

            menu = QMenu(self._import_button)
            menu.addAction("Choose photos…", self._import_photo_files)
            menu.addAction("Import folder…", self._import_photo_folder)
            self._import_button.setMenu(menu)
            self._import_button.setPopupMode(
                QToolButton.ToolButtonPopupMode.MenuButtonPopup
            )
        menu.exec(
            self._import_button.mapToGlobal(self._import_button.rect().bottomLeft())
        )

    def _import_photo_files(self) -> None:
        initial = self._default_import_path.text().strip() or str(Path.home())
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Add photos to GeoTag Studio",
            initial,
            "Supported photos (" + " ".join(f"*{extension}" for extension in sorted(SUPPORTED_EXTENSIONS)) + ");;All files (*)",
        )
        if files:
            self._start_import([Path(path) for path in files])

    def _import_photo_folder(self) -> None:
        initial = self._default_import_path.text().strip() or str(Path.home())
        folder = QFileDialog.getExistingDirectory(
            self, "Add a photo folder to GeoTag Studio", initial
        )
        if folder:
            self._start_import([Path(folder)])

    def _import_dropped_paths(self, paths: list[Path]) -> None:
        if paths:
            self._start_import(paths)

    def _start_import(self, sources: list[Path]) -> None:
        if self._workers:
            self._status_label.setText("A photo import is already in progress.")
            return
        worker = _PhotoImportWorker(sources)
        self._workers.append(worker)
        worker.signals.progress.connect(self._update_import_progress)
        worker.signals.failed.connect(self._import_failed)
        worker.signals.completed.connect(
            lambda photos, finished_worker=worker: self._import_completed(
                photos, finished_worker
            )
        )
        self._progress_bar.setRange(0, 0)
        self._progress_bar.setVisible(True)
        self._status_label.setText("Scanning photos…")
        QThreadPool.globalInstance().start(worker)

    def _update_import_progress(self, current: int, total: int) -> None:
        if total > 0:
            self._progress_bar.setRange(0, total)
            self._progress_bar.setValue(current)
            self._status_label.setText(f"Reading photo details… {current} of {total}")
        else:
            self._progress_bar.setRange(0, 0)

    def _import_completed(
        self, photos: object, worker: _PhotoImportWorker
    ) -> None:
        self._workers.remove(worker)
        records = [photo for photo in photos if isinstance(photo, PhotoRecord)]
        added = self._gallery.add_photos(records)
        self._progress_bar.setVisible(False)
        self._update_library_views()
        if not records:
            status = "No supported photos were found."
        elif not added:
            status = "All discovered photos are already in the library."
        else:
            status = (
                f"Imported {added} photo{'s' if added != 1 else ''} "
                "· originals are unchanged"
            )
        if worker.errors:
            status += f" · {len(worker.errors)} warning(s): {worker.errors[0]}"
        self._status_label.setText(status)
        if self._post_capture_import_pending:
            self._post_capture_import_pending = False
            if records:
                selected = [photo for photo in records if self._photo_for_path(photo.path) is not None]
                self._post_capture_editor.set_photos(selected or records)
                self.navigate_to("post-capture")
                return
        self.navigate_to("library")

    def _import_failed(self, message: str) -> None:
        self._status_label.setText(message)
        logger.warning("Photo import warning: %s", message)

    def _filter_photos(self, text: str) -> None:
        if hasattr(self, "_gallery"):
            self._gallery.set_filter(text)
            if (
                text
                and self._page_stack.currentIndex()
                == self._page_indexes["dashboard"]
            ):
                self.navigate_to("library")

    def _selection_changed(self, photos: list[PhotoRecord]) -> None:
        self._inspector.set_photos(photos)
        if hasattr(self, "_gps_editor"):
            self._gps_editor.set_photos(self._gallery.photos, photos)
            self._map_panel.set_photos(self._gallery.photos, photos)
            if len(photos) == 1:
                self._gps_editor.set_coordinates(
                    photos[0].latitude,
                    photos[0].longitude,
                )
            elif not photos:
                self._gps_editor.set_coordinates(None, None)
        count = len(photos)
        self._selection_status.setText(f"{count} selected")
        self._update_date_action()
        if hasattr(self, "_batch_panel"):
            self._batch_panel.set_photos(self._gallery.photos, photos)
        self._update_camera_metadata_details()
        if len(photos) == 1:
            photo = photos[0]
            key = self._metadata_key(photo.path)
            if key != self._inspected_path_key:
                self._inspected_path_key = key
                self._metadata_cache.pop(key, None)
                self._start_metadata_task(
                    photo.path,
                    "load",
                    lambda path=photo.path: self._metadata_service.load(path),
                )
        else:
            self._inspected_path_key = None
        if count:
            self._date_selection_hint.setText(
                f"A preview will be prepared for {count} selected "
                f"photo{'s' if count != 1 else ''}."
            )
        else:
            self._date_selection_hint.setText("Select one or more photos first.")

    def _remove_photos(self, photos: list[PhotoRecord]) -> None:
        if not photos:
            return
        if self._confirm_removal_checkbox.isChecked():
            answer = QMessageBox.question(
                self,
                "Remove photos from library?",
                f"Remove {len(photos)} selected photo(s) from this library?\n\n"
                "The original image files will not be deleted.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._gallery.remove_photos(photos)
        for photo in photos:
            self._metadata_cache.pop(self._metadata_key(photo.path), None)
        self._status_label.setText(
            f"Removed {len(photos)} photo(s) from the library · files were not deleted"
        )
        self._update_library_views()

    def _edit_metadata(self) -> None:
        photos = self._gallery.selected_photos
        if len(photos) != 1:
            self._show_information("Select one photo before editing its metadata.")
            return
        photo = photos[0]
        if self._metadata_key(photo.path) in self._metadata_busy_paths:
            self._show_information("A metadata operation is already running for this photo.")
            return
        metadata = self._metadata_cache.get(self._metadata_key(photo.path))
        if metadata is None:
            self._show_information(
                "Photo metadata is still loading, or ExifTool could not read it. "
                "Check the inspector message and try again."
            )
            return

        dialog = MetadataEditorDialog(metadata, self._metadata_service, self)
        dialog.set_defaults(
            {
                "artist": self._default_photographer.text().strip(),
                "copyright": self._default_copyright.text().strip(),
                "image_description": self._default_description.text().strip(),
                "offset_time_original": self._default_timezone.text().strip(),
                "offset_time_digitized": self._default_timezone.text().strip(),
                "offset_time": self._default_timezone.text().strip(),
            }
        )
        self._active_metadata_dialog = dialog
        dialog.restore_requested.connect(
            lambda selected=photo, editor=dialog: self._restore_metadata_backup(
                selected, editor
            )
        )
        dialog.pick_gps_requested.connect(
            lambda editor=dialog: self._pick_metadata_gps(editor)
        )
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            changes = dialog.changes()
            try:
                prepared = self._metadata_service.prepare_changes(metadata, changes)
            except MetadataError as error:
                QMessageBox.critical(self, "Invalid metadata", str(error))
                return
            if not prepared.tag_updates:
                self._status_label.setText("No metadata values were changed.")
                return
            answer = QMessageBox.question(
                self,
                "Overwrite original photo metadata?",
                f"Save the explicitly edited metadata fields to the original file {photo.path.name}?\n\n"
                "A full backup will be created first. JPEG image data is not recompressed.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            self._status_label.setText("Backing up and verifying metadata changes…")
            self._start_metadata_task(
                photo.path,
                "write",
                lambda selected=photo.path, original=metadata, edits=changes: (
                    self._metadata_service.write(selected, original, edits)
                ),
            )
        finally:
            self._active_metadata_dialog = None

    def _pick_metadata_gps(self, editor: MetadataEditorDialog) -> None:
        """Use the existing interactive map to fill the editor's proposed GPS fields."""
        picker = QDialog(editor)
        picker.setWindowTitle("Pick photo location")
        picker.resize(900, 650)
        layout = QVBoxLayout(picker)
        instruction = QLabel(
            "Click the map to set latitude and longitude. This only updates the metadata editor fields."
        )
        instruction.setWordWrap(True)
        instruction.setObjectName("bodyText")
        layout.addWidget(instruction)
        map_panel = MapPanel(picker)
        layout.addWidget(map_panel, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.rejected.connect(picker.reject)
        layout.addWidget(buttons)

        mode = str(self._settings.value("map_source", "online"))
        map_path_text = str(self._settings.value("offline_map_path", "")).strip()
        try:
            map_panel.configure_default_source(
                mode, Path(map_path_text) if map_path_text else None
            )
        except (OSError, ValueError, RuntimeError) as error:
            instruction.setText(
                f"Saved offline map is unavailable ({error}). Using OpenStreetMap. Click the map to choose coordinates."
            )
            map_panel.configure_default_source("online")
        selected = self._gallery.selected_photos if hasattr(self, "_gallery") else []
        map_panel.set_photos(self._gallery.photos if hasattr(self, "_gallery") else [], selected)
        initial_location: GPSCoordinates | None = None
        try:
            values = editor.changes()
            if values.get("gps_latitude") and values.get("gps_longitude"):
                initial_location = GPSCoordinates(
                    float(values["gps_latitude"]), float(values["gps_longitude"])
                )
        except (ValueError, TypeError):
            pass
        if initial_location is not None:
            def center_existing_location(
                coordinates: GPSCoordinates = initial_location,
            ) -> None:
                map_panel.set_edited_location(coordinates, zoom=True)

            map_panel.map_ready.connect(center_existing_location)
            if map_panel._ready:
                center_existing_location()

        def apply_location(latitude: float, longitude: float) -> None:
            editor.set_gps_coordinates(latitude, longitude)
            picker.accept()

        map_panel.coordinates_selected.connect(apply_location)
        picker.exec()

    def _restore_metadata_backup(
        self, photo: PhotoRecord, dialog: MetadataEditorDialog
    ) -> None:
        if self._metadata_key(photo.path) in self._metadata_busy_paths:
            self._show_information("A metadata operation is already running for this photo.")
            return
        backups = self._metadata_service.list_backups(photo.path)
        if not backups:
            self._show_information("No backup is available for this photo.")
            return
        answer = QMessageBox.question(
            dialog,
            "Restore metadata backup?",
            "Restore the newest backup for this photo? Current file contents "
            "will be replaced by that backup.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        dialog.setEnabled(False)
        self._status_label.setText("Restoring and verifying the newest backup…")
        self._start_metadata_task(
            photo.path,
            "restore",
            lambda selected=photo.path: self._metadata_service.restore_latest(selected),
        )

    def _start_metadata_task(
        self, path: Path, kind: str, operation: Callable[[], object]
    ) -> None:
        worker = _MetadataTask(path, kind, operation)
        if kind in {"write", "restore", "restore-history"}:
            self._metadata_busy_paths.add(self._metadata_key(path))
        self._metadata_workers.append(worker)
        worker.signals.completed.connect(
            lambda result, task=worker: self._metadata_task_completed(task, result)
        )
        worker.signals.failed.connect(
            lambda message, task=worker: self._metadata_task_failed(task, message)
        )
        QThreadPool.globalInstance().start(worker)

    def _metadata_task_completed(self, worker: _MetadataTask, result: object) -> None:
        if worker in self._metadata_workers:
            self._metadata_workers.remove(worker)
        self._metadata_busy_paths.discard(self._metadata_key(worker.path))
        photo = self._photo_for_path(worker.path)
        if worker.kind == "recovery" and isinstance(result, list):
            self._metadata_cache.clear()
            self._inspected_path_key = None
            self._update_library_views()
            self._status_label.setText(f"Recovery check finished · {len(result)} file operation(s) reviewed")
            QMessageBox.information(self, "Recovery finished", "\n".join(str(item) for item in result[:20]))
            return
        if worker.kind == "restore-history" and isinstance(result, MetadataDocument):
            self._accept_metadata(photo, result, set(result.values))
            self._status_label.setText(f"Restored {result.path.name} from its recorded edit-history backup")
            return
        if worker.kind == "load" and isinstance(result, MetadataDocument):
            self._accept_metadata(photo, result)
            return
        if worker.kind == "write" and isinstance(result, MetadataWriteResult):
            original = self._metadata_cache.get(self._metadata_key(result.document.path))
            if original is not None:
                try:
                    self._processing_history.record_completed_edit(
                        result.document.path, "Metadata editor", result.backup_path,
                        original.values, result.document.values,
                    )
                except Exception:
                    logger.exception("Could not record metadata edit history")
            self._accept_metadata(
                photo,
                result.document,
                set(result.modified_fields),
            )
            backup = (
                f" · backup: {result.backup_path}"
                if result.backup_path is not None
                else ""
            )
            self._status_label.setText(
                f"Saved and verified {len(result.modified_fields)} metadata "
                f"field(s){backup}"
            )
            return
        if worker.kind == "restore" and isinstance(result, MetadataDocument):
            previous = self._metadata_cache.get(self._metadata_key(result.path))
            changed_fields = (
                {
                    key
                    for key, value in result.values.items()
                    if previous is not None and previous.values.get(key, "") != value
                }
                if previous is not None
                else set(result.values)
            )
            self._accept_metadata(photo, result, changed_fields)
            if (
                self._active_metadata_dialog is not None
                and self._active_metadata_dialog.metadata.path == result.path
            ):
                self._active_metadata_dialog.setEnabled(True)
                self._active_metadata_dialog.set_metadata(result)
            self._status_label.setText(
                f"Restored metadata from the newest backup for {result.path.name}"
            )
            return
        if worker.kind == "gps-copy" and isinstance(result, MetadataDocument):
            self._metadata_cache[self._metadata_key(result.path)] = result
            if (
                not result.values.get("gps_latitude")
                or not result.values.get("gps_longitude")
            ):
                self._gps_editor.set_location_status(
                    f"{result.path.name} does not contain GPS coordinates.",
                    is_error=True,
                )
                return
            self._set_editor_location_from_metadata(result)
            self._gps_editor.set_location_status(
                f"GPS copied from {result.path.name}. Apply it to save."
            )
            return
        self._metadata_task_failed(worker, "The metadata operation returned an invalid result.")

    def _metadata_task_failed(self, worker: _MetadataTask, message: str) -> None:
        if worker in self._metadata_workers:
            self._metadata_workers.remove(worker)
        self._metadata_busy_paths.discard(self._metadata_key(worker.path))
        if worker.kind == "load":
            selected = self._gallery.selected_photos
            if len(selected) == 1 and self._metadata_key(selected[0].path) == self._metadata_key(worker.path):
                self._inspector.set_metadata_error(
                    f"Could not load metadata: {message}"
                )
                self._status_label.setText(f"Metadata read failed: {message}")
            return
        if worker.kind == "recovery":
            self._status_label.setText(f"Recovery failed: {message}")
            QMessageBox.critical(self, "Recovery failed", message)
            return
        if worker.kind == "gps-copy":
            self._gps_editor.set_location_status(
                f"Could not read the GPS source: {message}", is_error=True
            )
            self._status_label.setText(f"GPS copy failed: {message}")
            return
        if self._active_metadata_dialog is not None:
            self._active_metadata_dialog.setEnabled(True)
        self._status_label.setText(f"Metadata {worker.kind} failed: {message}")
        QMessageBox.critical(
            self,
            "Metadata operation failed",
            f"Could not {worker.kind} metadata for {worker.path.name}.\n\n{message}",
        )

    def _accept_metadata(
        self,
        photo: PhotoRecord | None,
        metadata: MetadataDocument,
        sync_fields: set[str] | None = None,
    ) -> None:
        self._metadata_cache[self._metadata_key(metadata.path)] = metadata
        if photo is not None and sync_fields is not None:
            self._sync_photo_summary(photo, metadata, sync_fields)
            self._gallery.refresh_cards()
            self._update_library_views()
        selected = self._gallery.selected_photos
        if len(selected) == 1 and self._metadata_key(selected[0].path) == self._metadata_key(metadata.path):
            self._inspector.set_metadata(metadata)
            self._set_editor_location_from_metadata(metadata)

    def _photo_for_path(self, path: Path) -> PhotoRecord | None:
        key = self._metadata_key(path)
        return next(
            (
                photo
                for photo in self._gallery.photos
                if self._metadata_key(photo.path) == key
            ),
            None,
        )

    @staticmethod
    def _metadata_key(path: Path) -> str:
        return str(path.resolve()).casefold()

    @staticmethod
    def _sync_photo_summary(
        photo: PhotoRecord,
        metadata: MetadataDocument,
        fields: set[str],
    ) -> None:
        values = metadata.values
        if fields & {"camera_make", "camera_model"}:
            if "camera_make" in fields:
                photo.camera_make = values["camera_make"]
            if "camera_model" in fields:
                photo.camera_model = values["camera_model"]
            photo.camera = " ".join(
                value for value in (photo.camera_make, photo.camera_model) if value
            ) or "Unknown camera"
        if fields & {"lens_make", "lens_model"}:
            photo.lens = values["lens_model"] or values["lens_make"] or "Unknown lens"
        for key, attribute in (
            ("iso", "iso"),
            ("aperture", "aperture"),
            ("shutter_speed", "shutter_speed"),
            ("focal_length", "focal_length"),
            ("image_description", "description"),
            ("copyright", "copyright"),
        ):
            if key in fields:
                setattr(photo, attribute, values[key])
        if "gps_latitude" in fields:
            try:
                photo.latitude = (
                    float(values["gps_latitude"]) if values["gps_latitude"] else None
                )
            except ValueError:
                logger.warning("Ignoring invalid latitude metadata for %s", photo.path)
                photo.latitude = None
        if "gps_longitude" in fields:
            try:
                photo.longitude = (
                    float(values["gps_longitude"]) if values["gps_longitude"] else None
                )
            except ValueError:
                logger.warning("Ignoring invalid longitude metadata for %s", photo.path)
                photo.longitude = None
        if fields & {"datetime_original", "create_date"}:
            capture_date = values["datetime_original"] or values["create_date"]
            photo.captured_at = None
            for date_format in ("%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M:%S"):
                try:
                    photo.captured_at = datetime.strptime(capture_date, date_format)
                    break
                except ValueError:
                    continue

    def _preview_date_correction(self) -> None:
        photos = self._gallery.selected_photos
        if not photos:
            self._show_information("Select one or more photos first.")
            return
        try:
            correction = DateTimeCorrection(
                hours=self._date_hours.value(),
                minutes=self._date_minutes.value(),
                seconds=self._date_seconds.value(),
                set_timestamp=(
                    self._exact_timestamp.dateTime().toString("yyyy-MM-dd HH:mm:ss")
                    if self._set_exact_timestamp.isChecked()
                    else None
                ),
                timezone_offset=(
                    self._date_timezone_offset.text().strip()
                    if self._date_timezone_enabled.isChecked()
                    else None
                ),
            )
        except ValueError as error:
            QMessageBox.warning(self, "Invalid timezone offset", str(error))
            return
        if (correction.delta.total_seconds() == 0 and correction.timezone_offset is None
                and correction.set_timestamp is None):
            self._show_information("Enter a time correction or enable a timezone offset.")
            return
        paths = [photo.path for photo in photos]
        busy = [path for path in paths if self._metadata_key(path) in self._metadata_busy_paths]
        if busy:
            self._show_information(
                "A metadata operation is already running for "
                + ", ".join(path.name for path in busy) + "."
            )
            return
        self._metadata_busy_paths.update(self._metadata_key(path) for path in paths)
        task = _DateTimePreviewTask(paths, self._metadata_service, correction)
        self._date_time_workers.append(task)
        task.signals.completed.connect(
            lambda result, worker=task: self._date_time_preview_completed(worker, result)
        )
        self._apply_date_button.setEnabled(False)
        self._status_label.setText("Reading timestamps for preview…")
        QThreadPool.globalInstance().start(task)

    def _date_time_preview_completed(self, task: _DateTimePreviewTask, result: object) -> None:
        if task in self._date_time_workers:
            self._date_time_workers.remove(task)
        if not isinstance(result, tuple) or len(result) != 2:
            self._release_date_time_paths(task.paths)
            self._show_information("Could not prepare the date/time preview.")
            return
        correction, raw_results = result
        if not isinstance(correction, DateTimeCorrection) or not isinstance(raw_results, list):
            self._release_date_time_paths(task.paths)
            self._show_information("Could not prepare the date/time preview.")
            return
        failures = [
            (path, error) for path, document, _changes, error in raw_results
            if error or not isinstance(document, MetadataDocument)
        ]
        if failures:
            self._release_date_time_paths(task.paths)
            details = "\n".join(f"{path.name}: {error or 'metadata unavailable'}" for path, error in failures[:8])
            QMessageBox.warning(
                self, "Preview could not be completed",
                "No files were changed because timestamps could not be read for every selected photo.",
            )
            self._status_label.setText(details)
            return
        entries = [
            (path, document, changes)
            for path, document, changes, _error in raw_results
            if isinstance(document, MetadataDocument) and changes
        ]
        if not entries:
            self._release_date_time_paths(task.paths)
            self._show_information("The selected timestamps already match this correction.")
            return
        details: list[str] = []
        for path, document, _changes in entries:
            details.append(path.name)
            details.extend(f"  {line}" for line in correction.preview_lines(document))
        box = QMessageBox(self)
        box.setWindowTitle("Confirm date and time correction")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(f"Apply the previewed correction to {len(entries)} photo(s)?")
        box.setInformativeText(
            "Original timestamps are shifted as local wall-clock values. "
            "Timezone offsets are metadata labels; no UTC conversion is performed. "
            "GPS date and time tags remain unchanged. Each file will be backed up and verified."
        )
        box.setDetailedText("\n".join(details))
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel
        )
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if box.exec() != QMessageBox.StandardButton.Yes:
            self._release_date_time_paths(task.paths)
            self._status_label.setText("Date/time correction cancelled; no files changed.")
            self._update_date_action()
            return
        writer = _DateTimeWriteTask(entries, self._metadata_service)
        self._date_time_workers.append(writer)
        writer.signals.progress.connect(self._date_time_write_progress)
        writer.signals.completed.connect(
            lambda outcome, worker=writer: self._date_time_write_completed(worker, outcome)
        )
        self._progress_bar.setRange(0, len(entries))
        self._progress_bar.setValue(0)
        self._progress_bar.setVisible(True)
        self._status_label.setText("Applying backed up and verified date/time corrections…")
        QThreadPool.globalInstance().start(writer)

    def _date_time_write_progress(self, current: int, total: int) -> None:
        self._progress_bar.setRange(0, total)
        self._progress_bar.setValue(current)
        self._status_label.setText(f"Date/time correction · {current} of {total} photo(s)")

    def _date_time_write_completed(self, task: _DateTimeWriteTask, result: object) -> None:
        if task in self._date_time_workers:
            self._date_time_workers.remove(task)
        self._progress_bar.setVisible(False)
        entries = task.entries
        self._release_date_time_paths([path for path, _document, _changes in entries])
        outcomes = result[1] if isinstance(result, tuple) and len(result) == 2 else []
        successes = 0
        failures: list[str] = []
        for path, outcome in outcomes:
            if not isinstance(path, Path) or not isinstance(outcome, MetadataWriteResult):
                if isinstance(path, Path):
                    failures.append(f"{path.name}: {outcome}")
                continue
            original = next((document for item_path, document, _changes in entries if item_path == path), None)
            if original is not None:
                try:
                    self._processing_history.record_completed_edit(
                        path, "Date/time correction", outcome.backup_path,
                        original.values, outcome.document.values,
                    )
                except Exception:
                    logger.exception("Could not record date/time edit history")
            successes += 1
            self._metadata_cache[self._metadata_key(path)] = outcome.document
            photo = self._photo_for_path(path)
            if photo is not None:
                self._sync_photo_summary(photo, outcome.document, set(outcome.modified_fields))
            selected = self._gallery.selected_photos
            if len(selected) == 1 and self._metadata_key(selected[0].path) == self._metadata_key(path):
                self._inspector.set_metadata(outcome.document)
        self._gallery.refresh_cards()
        self._update_library_views()
        self._status_label.setText(
            f"Date/time correction complete · {successes} of {len(entries)} photo(s) saved and verified"
        )
        if failures:
            QMessageBox.warning(
                self, "Some date/time corrections failed",
                f"{successes} of {len(entries)} photo(s) completed.\n\n" + "\n".join(failures[:8]),
            )

    def _release_date_time_paths(self, paths: list[Path]) -> None:
        for path in paths:
            self._metadata_busy_paths.discard(self._metadata_key(path))
        self._update_date_action()

    def _choose_batch_output(self) -> None:
        initial = self._default_export_path.text().strip() or str(Path.home())
        directory = QFileDialog.getExistingDirectory(
            self, "Choose batch output directory", initial
        )
        if directory:
            self._batch_panel.set_output_directory(Path(directory))

    def _build_batch_jobs(self) -> list[BatchJob]:
        panel = self._batch_panel
        photos = panel.selected_photos()
        if not photos:
            raise ValueError("Select one or more photos in the Photo Library first.")
        operation = panel.operation
        if operation == "export" and not panel.output_enabled.isChecked():
            raise ValueError("Enable a separate output directory for export.")
        output_root = None
        if panel.output_enabled.isChecked():
            output_text = panel.output_path.text().strip()
            if not output_text:
                raise ValueError("Choose an output directory first.")
            output_root = Path(output_text)
        changes_by_path: dict[str, dict[str, str]] = {}
        date_correction: DateTimeCorrection | None = None
        copy_from: Path | None = None

        if operation == "gps_same":
            coordinates = GPSCoordinates(
                panel.latitude.value(), panel.longitude.value()
            )
            same_changes = coordinates.to_metadata_changes()
            changes_by_path = {str(photo.path): same_changes for photo in photos}
        elif operation == "gps_per_photo":
            coordinates = panel.coordinates_by_path()
            for photo in photos:
                latitude, longitude = coordinates.get(str(photo.path), ("", ""))
                parsed = GPSCoordinates.from_text(latitude, longitude)
                changes_by_path[str(photo.path)] = parsed.to_metadata_changes()
        elif operation == "date_time":
            date_correction = DateTimeCorrection(
                hours=panel.date_hours.value(),
                minutes=panel.date_minutes.value(),
                seconds=panel.date_seconds.value(),
                set_timestamp=(
                    panel.exact_timestamp.dateTime().toString("yyyy-MM-dd HH:mm:ss")
                    if panel.set_exact_timestamp.isChecked()
                    else None
                ),
                timezone_offset=(
                    panel.date_timezone_offset.text().strip()
                    if panel.date_timezone_enabled.isChecked()
                    else None
                ),
            )
            if (
                date_correction.delta.total_seconds() == 0
                and date_correction.set_timestamp is None
                and date_correction.timezone_offset is None
            ):
                raise ValueError("Enter a date/time correction or choose an exact timestamp.")
        elif operation == "copyright":
            value = panel.copyright_input.text()
            changes_by_path = {str(photo.path): {"copyright": value} for photo in photos}
        elif operation == "description":
            value = panel.description_input.text()
            changes_by_path = {
                str(photo.path): {"image_description": value} for photo in photos
            }
        elif operation == "keywords":
            value = panel.keywords_input.toPlainText()
            changes_by_path = {str(photo.path): {"keywords": value} for photo in photos}
        elif operation == "copy_metadata":
            source = panel.copy_source.currentData()
            if not source:
                raise ValueError("Import another photo to use as a metadata source.")
            copy_from = Path(str(source))

        jobs: list[BatchJob] = []
        output_paths = (
            build_output_path_map([photo.path for photo in photos], output_root)
            if output_root is not None else {}
        )
        for index, photo in enumerate(photos, start=1):
            output_path = output_paths.get(photo.path)
            jobs.append(
                BatchJob(
                    source_path=photo.path,
                    changes=changes_by_path.get(str(photo.path), {}),
                    remove_gps=operation == "remove_gps",
                    copy_metadata_from=copy_from,
                    output_path=output_path,
                    date_time_correction=date_correction,
                )
            )
        return jobs

    def _start_batch_processing(self) -> None:
        if self._batch_worker is not None:
            return
        try:
            jobs = self._build_batch_jobs()
        except ValueError as error:
            QMessageBox.warning(self, "Batch settings", str(error))
            return
        locked = {
            self._metadata_key(job.source_path) for job in jobs
        } | {
            self._metadata_key(job.copy_metadata_from)
            for job in jobs if job.copy_metadata_from is not None
        }
        loading = {
            self._metadata_key(worker.path) for worker in self._metadata_workers
        }
        busy = locked & (self._metadata_busy_paths | loading)
        if busy:
            self._show_information("Wait for current metadata operations to finish before starting this batch.")
            return
        target_summary = (
            f"copies in {self._batch_panel.output_path.text()}"
            if self._batch_panel.output_enabled.isChecked()
            else "the selected source files (backups will be created)"
        )
        answer = QMessageBox.question(
            self,
            "Start batch processing?",
            f"Process {len(jobs)} photo(s) and write results to {target_summary}?\n\n"
            "Each file is processed independently. Cancel takes effect after the active file is verified or restored.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._run_batch_jobs(jobs)

    def _run_batch_jobs(self, jobs: list[BatchJob], clear_log: bool = True) -> None:
        if not jobs:
            self._show_information("There are no failed or remaining files to retry.")
            return
        if self._workers:
            self._show_information(
                "Wait for the current photo import to finish before processing this batch."
            )
            return
        locked = {
            self._metadata_key(job.source_path) for job in jobs
        } | {
            self._metadata_key(job.copy_metadata_from)
            for job in jobs if job.copy_metadata_from is not None
        }
        loading = {
            self._metadata_key(worker.path) for worker in self._metadata_workers
        }
        if locked & (self._metadata_busy_paths | loading):
            self._show_information(
                "Wait for current metadata operations to finish before processing this batch."
            )
            return
        self._batch_locked_paths = locked
        self._metadata_busy_paths.update(locked)
        self._batch_failed_count = 0
        if clear_log:
            self._batch_panel.log.clear()
            self._batch_panel.set_report_available(False)
        self._batch_panel.set_progress(0, len(jobs), 0)
        self._batch_panel.set_retry_available(False)
        worker = BatchWorker(self._batch_processor, jobs)
        self._batch_worker = worker
        worker.signals.progress.connect(self._batch_progress)
        worker.signals.completed.connect(
            lambda summary, task=worker: self._batch_completed(task, summary)
        )
        self._batch_panel.set_running(True)
        self._status_label.setText(f"Batch processing {len(jobs)} photo(s)…")
        QThreadPool.globalInstance().start(worker)

    def _batch_progress(self, completed: int, total: int, value: object) -> None:
        if isinstance(value, BatchFileResult):
            if not value.success:
                self._batch_failed_count += 1
            status = "OK" if value.success else "FAILED"
            self._batch_panel.add_log(
                f"{status} · {value.job.source_path.name} · "
                f"{value.message or ('Export target: ' + str(value.job.target_path))}"
            )
        self._batch_panel.set_progress(completed, total, self._batch_failed_count)

    def _cancel_batch_processing(self) -> None:
        if self._batch_worker is not None:
            self._batch_worker.cancel()
            self._batch_panel.cancel_button.setEnabled(False)
            self._batch_panel.add_log(
                "Cancel requested · waiting for the active file to finish or restore."
            )

    def _batch_completed(self, worker: BatchWorker, value: object) -> None:
        if worker is not self._batch_worker:
            return
        self._batch_worker = None
        for key in self._batch_locked_paths:
            self._metadata_busy_paths.discard(key)
        self._batch_locked_paths.clear()
        self._batch_panel.set_running(False)
        if not isinstance(value, BatchSummary):
            self._status_label.setText("Batch processing returned an invalid result.")
            return
        self._batch_summary = value
        self._batch_panel.set_report_available(True)
        retry_jobs = [item.job for item in value.failed_results] + list(value.pending_jobs)
        self._batch_retry_jobs = retry_jobs
        self._batch_panel.set_progress(
            value.completed_files, value.total_files, value.failed_files
        )
        self._batch_panel.set_retry_available(bool(retry_jobs))
        for pending in value.pending_jobs:
            self._batch_panel.add_log(
                f"NOT STARTED · {pending.source_path.name} · batch was cancelled before this file."
            )
        if value.cancelled:
            self._batch_panel.add_log(
                f"Cancelled · {value.completed_files} attempted, "
                f"{value.failed_files} failed, {len(value.pending_jobs)} not started."
            )
        for item in value.results:
            if item.success and item.write_result is not None and item.job.output_path is None:
                photo = self._photo_for_path(item.job.source_path)
                if photo is not None:
                    self._metadata_cache[self._metadata_key(photo.path)] = item.write_result.document
                    self._sync_photo_summary(
                        photo,
                        item.write_result.document,
                        set(item.write_result.modified_fields),
                    )
                    selected = self._gallery.selected_photos
                    if (
                        len(selected) == 1
                        and self._metadata_key(selected[0].path)
                        == self._metadata_key(photo.path)
                    ):
                        self._inspector.set_metadata(item.write_result.document)
        self._gallery.refresh_cards()
        self._update_library_views()
        self._status_label.setText(
            f"Batch complete · {value.successful_files} succeeded, "
            f"{value.failed_files} failed, {len(value.pending_jobs)} not started"
        )
        if value.failed_files:
            QMessageBox.warning(
                self,
                "Batch completed with errors",
                f"{value.successful_files} succeeded and {value.failed_files} failed. "
                "Use Retry failed / remaining or save the error report for details.",
            )

    def _retry_batch_processing(self) -> None:
        self._run_batch_jobs(list(self._batch_retry_jobs), clear_log=False)

    def _save_batch_error_report(self) -> None:
        summary = self._batch_summary
        if summary is None:
            return
        filename, _ = QFileDialog.getSaveFileName(
            self, "Save processing report", str(Path.home() / "geotag-processing-report.csv"),
            "CSV files (*.csv)",
        )
        if not filename:
            return
        destination = Path(filename)
        if destination.suffix.lower() != ".csv":
            destination = destination.with_suffix(".csv")
        try:
            with destination.open("w", newline="", encoding="utf-8-sig") as stream:
                writer = csv.writer(stream)
                writer.writerow(("status", "source", "target", "message", "modified_fields", "backup", "sidecar"))
                for item in summary.results:
                    writer.writerow((
                        "success" if item.success else "failed",
                        str(item.job.source_path),
                        str(item.job.target_path),
                        item.message,
                        ", ".join(item.write_result.modified_fields) if item.write_result else ", ".join(item.sidecar_modified_fields or tuple(item.job.changes.keys())),
                        str(item.write_result.backup_path) if item.write_result and item.write_result.backup_path else str(item.sidecar_backup_path) if item.sidecar_backup_path else "",
                        str(item.sidecar_path) if item.sidecar_path else "",
                    ))
                for job in summary.pending_jobs:
                    writer.writerow(("not started", str(job.source_path), str(job.target_path), "Cancelled before processing", "", "", ""))
        except OSError as error:
            QMessageBox.critical(self, "Report export failed", str(error))
            return
        self._batch_panel.add_log(f"Processing report saved · {destination}")

    def _show_processing_history(self) -> None:
        dialog = ProcessingHistoryDialog(self._processing_history.entries(), self)
        dialog.restore_requested.connect(self._restore_history_entry)
        dialog.exec()

    def _restore_history_entry(self, entry: object) -> None:
        if not isinstance(entry, dict):
            return
        target = Path(str(entry.get("target_path", "")))
        if self._metadata_key(target) in self._metadata_busy_paths:
            self._show_information("Finish the current metadata operation before restoring this history entry.")
            return
        backup_text = str(entry.get("backup_path", ""))
        if target.suffix.casefold() == ".xmp":
            try:
                backup = Path(backup_text) if backup_text else None
                if backup and backup.is_file():
                    temporary = target.with_name(f".{target.name}.restore")
                    shutil.copy2(backup, temporary)
                    os.replace(temporary, target)
                elif target.is_file():
                    target.unlink()
                else:
                    self._show_information("The sidecar and its backup are no longer available.")
                    return
            except OSError as error:
                QMessageBox.critical(self, "Sidecar restore failed", str(error))
                return
            self._status_label.setText(f"Restored sidecar history entry for {target.name}")
            return
        if not target.is_file() or not backup_text:
            self._show_information("The selected history entry has no available backup.")
            return
        self._start_metadata_task(
            target,
            "restore-history",
            lambda path=target, backup=Path(backup_text): self._metadata_service.restore(path, backup),
        )

    def _recover_interrupted_batch(self) -> None:
        if self._batch_worker is not None or self._metadata_busy_paths:
            self._show_information("Wait for current metadata operations to finish before recovery.")
            return
        entries = self._processing_history.interrupted_entries()
        if not entries:
            self._show_information("There are no interrupted batch edits to recover.")
            return
        running = sum(entry.get("status") == "running" for entry in entries)
        answer = QMessageBox.question(
            self,
            "Recover interrupted edits?",
            f"Found {len(entries)} unfinished file operation(s), including {running} that may have been writing.\n\n"
            "Recorded backups will be restored. Entries without a backup will be left untouched and marked for review.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._start_metadata_task(
            Path.home(),
            "recovery",
            lambda: self._processing_history.recover_interrupted(self._metadata_service),
        )

    def _export_metadata(self) -> None:
        if not self._gallery.photos:
            self._show_information("Add photos before exporting library metadata.")
            return
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Export photo metadata",
            str((Path(self._default_export_path.text()) if self._default_export_path.text().strip() else Path.home()) / "geotag-studio-metadata.csv"),
            "CSV files (*.csv)",
        )
        if not filename:
            return
        destination = Path(filename)
        if destination.suffix.lower() != ".csv":
            destination = destination.with_suffix(".csv")
        columns = (
            "file_name",
            "file_path",
            "camera",
            "lens",
            "aperture",
            "shutter_speed",
            "iso",
            "focal_length",
            "capture_date",
            "latitude",
            "longitude",
            "description",
            "copyright",
        )
        try:
            with destination.open("w", newline="", encoding="utf-8-sig") as file:
                writer = csv.DictWriter(file, fieldnames=columns)
                writer.writeheader()
                for photo in self._gallery.photos:
                    writer.writerow(
                        {
                            "file_name": photo.path.name,
                            "file_path": str(photo.path),
                            "camera": photo.camera,
                            "lens": photo.lens,
                            "aperture": photo.aperture,
                            "shutter_speed": photo.shutter_speed,
                            "iso": photo.iso,
                            "focal_length": photo.focal_length,
                            "capture_date": photo.display_capture_date,
                            "latitude": photo.latitude if photo.latitude is not None else "",
                            "longitude": photo.longitude if photo.longitude is not None else "",
                            "description": photo.description,
                            "copyright": photo.copyright,
                        }
                    )
        except OSError as error:
            logger.exception("Could not export photo metadata to %s", destination)
            QMessageBox.critical(
                self, "Export failed", f"Could not write the CSV file.\n\n{error}"
            )
            return
        self._status_label.setText(f"Exported metadata CSV to {destination}")
        QMessageBox.information(
            self,
            "Metadata exported",
            f"Exported {len(self._gallery.photos)} photo(s) to:\n{destination}",
        )

    def _update_library_views(self) -> None:
        photos = self._gallery.photos if hasattr(self, "_gallery") else []
        located = [
            photo
            for photo in photos
            if photo.latitude is not None and photo.longitude is not None
        ]
        if hasattr(self, "_dashboard_stats"):
            camera_count = len({photo.camera for photo in photos})
            self._dashboard_stats["photos"].setText(str(len(photos)))
            self._dashboard_stats["located"].setText(str(len(located)))
            self._dashboard_stats["cameras"].setText(str(camera_count))
        if hasattr(self, "_gps_editor"):
            selected = self._gallery.selected_photos
            self._gps_editor.set_photos(photos, selected)
            self._map_panel.set_photos(photos, selected)
        if hasattr(self, "_camera_table"):
            counts: dict[str, int] = {}
            for photo in photos:
                counts[photo.camera] = counts.get(photo.camera, 0) + 1
            self._camera_table.setRowCount(len(counts))
            for row, (camera, count) in enumerate(sorted(counts.items())):
                camera_cell = QTableWidgetItem(camera)
                count_cell = QTableWidgetItem(str(count))
                camera_cell.setData(Qt.ItemDataRole.UserRole, camera)
                self._camera_table.setItem(row, 0, camera_cell)
                self._camera_table.setItem(row, 1, count_cell)
            self._update_camera_metadata_details()

    def _gps_editor_coordinates_changed(self, value: object) -> None:
        coordinates = value if isinstance(value, GPSCoordinates) else None
        self._map_panel.set_edited_location(coordinates)

    def _map_coordinates_selected(self, latitude: float, longitude: float) -> None:
        if self._post_capture_pick_active:
            self._post_capture_pick_active = False
            self._post_capture_editor.set_manual_coordinates(latitude, longitude)
            self.navigate_to("post-capture")
            self._status_label.setText("Overlay location updated; source photo metadata was not changed.")
            return
        current = self._gps_editor.coordinates
        altitude = current.altitude if current is not None else None
        try:
            coordinates = GPSCoordinates(latitude, longitude, altitude)
        except ValueError as error:
            self._gps_editor.set_location_status(str(error), is_error=True)
            return
        self._gps_editor.set_coordinates(
            coordinates.latitude,
            coordinates.longitude,
            coordinates.altitude,
        )

    def _set_editor_location_from_metadata(self, metadata: MetadataDocument) -> None:
        values = metadata.values
        latitude_text = values.get("gps_latitude", "")
        longitude_text = values.get("gps_longitude", "")
        if not latitude_text or not longitude_text:
            self._gps_editor.set_coordinates(None, None)
            self._gps_editor.set_address("")
            return
        try:
            coordinates = GPSCoordinates(
                float(latitude_text),
                float(longitude_text),
                float(values["gps_altitude"]) if values.get("gps_altitude") else None,
            )
        except (ValueError, KeyError) as error:
            logger.warning(
                "Could not display GPS metadata for %s: %s", metadata.path, error
            )
            self._gps_editor.set_coordinates(None, None)
            self._gps_editor.set_location_status(
                "The photo contains invalid GPS coordinates.", is_error=True
            )
            return
        self._gps_editor.set_coordinates(
            coordinates.latitude,
            coordinates.longitude,
            coordinates.altitude,
        )
        self._gps_editor.set_address("")

    def _select_photo_from_map(self, path_text: str) -> None:
        photo = self._photo_for_path(Path(path_text))
        if photo is None:
            self._status_label.setText(
                "The selected map marker is no longer in the photo library."
            )
            return
        self._search_input.clear()
        if self._gallery.select_photo(photo.path):
            self.navigate_to("library")

    def _map_panel_zoom_to_selected(self) -> None:
        self._map_panel.zoom_to_selected()

    def _search_gps_place(self, query: str) -> None:
        self._start_gps_lookup(
            "search",
            self._gps_editor.coordinates,
            lambda search_text=query: self._geocoding_service.search(search_text),
        )

    def _reverse_geocode_location(self, value: object) -> None:
        if not isinstance(value, GPSCoordinates):
            self._gps_editor.set_location_status(
                "Select valid coordinates before looking up an address.",
                is_error=True,
            )
            return
        self._start_gps_lookup(
            "reverse",
            value,
            lambda coordinates=value: self._geocoding_service.reverse(coordinates),
        )

    def _start_gps_lookup(
        self,
        kind: str,
        context: object,
        operation: Callable[[], object],
    ) -> None:
        self._gps_lookup_generation += 1
        worker = _GpsLookupTask(
            kind,
            self._gps_lookup_generation,
            context,
            operation,
        )
        self._gps_lookup_workers.append(worker)
        worker.signals.completed.connect(
            lambda result, task=worker: self._gps_lookup_completed(task, result)
        )
        worker.signals.failed.connect(
            lambda message, task=worker: self._gps_lookup_failed(task, message)
        )
        QThreadPool.globalInstance().start(worker)

    def _gps_lookup_completed(self, worker: _GpsLookupTask, result: object) -> None:
        if worker in self._gps_lookup_workers:
            self._gps_lookup_workers.remove(worker)
        if worker.generation != self._gps_lookup_generation:
            return
        if worker.kind == "post-capture-reverse":
            if worker.context != self._post_capture_editor.current_coordinates:
                return
            if isinstance(result, str):
                self._post_capture_editor.set_address(result)
                self._post_capture_editor.set_export_finished("Address added to the overlay.")
                return
            self._post_capture_editor.set_export_finished("The address lookup returned no address.")
            return
        if worker.context != self._gps_editor.coordinates:
            self._gps_editor.set_location_status(
                "Coordinates changed before the lookup finished; result discarded.",
                is_error=True,
            )
            return
        if worker.kind == "search" and isinstance(result, GeocodedPlace):
            coordinates = result.coordinates
            self._gps_editor.set_coordinates(
                coordinates.latitude,
                coordinates.longitude,
                coordinates.altitude,
                result.address,
            )
            self._map_panel.set_edited_location(coordinates, zoom=True)
            self._gps_editor.set_location_status("Place found.")
            return
        if worker.kind == "reverse" and isinstance(result, str):
            self._gps_editor.set_address(result)
            self._gps_editor.set_location_status("Address found.")
            return
        self._gps_lookup_failed(
            worker, "The place search returned an invalid result."
        )

    def _gps_lookup_failed(self, worker: _GpsLookupTask, message: str) -> None:
        if worker in self._gps_lookup_workers:
            self._gps_lookup_workers.remove(worker)
        if worker.generation != self._gps_lookup_generation:
            return
        if worker.kind == "post-capture-reverse":
            if worker.context == self._post_capture_editor.current_coordinates:
                self._post_capture_editor.set_export_finished(f"Address lookup failed: {message}")
            return
        if worker.context != self._gps_editor.coordinates:
            return
        self._gps_editor.set_location_status(message, is_error=True)
        self._status_label.setText(f"GPS lookup failed: {message}")

    def _copy_gps_from_photo(self, path_value: object) -> None:
        if not isinstance(path_value, Path):
            self._gps_editor.set_location_status(
                "The selected GPS source is invalid.", is_error=True
            )
            return
        self._start_metadata_task(
            path_value,
            "gps-copy",
            lambda source=path_value: self._metadata_service.load(source),
        )

    def _apply_gps_coordinates(self, value: object) -> None:
        if not isinstance(value, GPSCoordinates):
            self._show_information("Enter or select valid GPS coordinates first.")
            return
        photos = self._gallery.selected_photos
        if not photos:
            self._show_information("Select one or more target photos first.")
            return
        answer = QMessageBox.question(
            self,
            "Overwrite original photo metadata?",
            f"Save GPS coordinates to {len(photos)} original photo(s)? Each file will be backed up and verified.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._start_gps_batch(
            "apply GPS",
            photos,
            lambda path, coordinates=value: self._write_gps_to_path(path, coordinates),
        )

    def _write_gps_to_path(
        self,
        path: Path,
        coordinates: GPSCoordinates,
    ) -> tuple[MetadataDocument, MetadataWriteResult]:
        original = self._metadata_service.load(path)
        result = self._metadata_service.write(path, original, coordinates.to_metadata_changes())
        return original, result

    def _remove_gps_coordinates(self) -> None:
        photos = self._gallery.selected_photos
        if not photos:
            self._show_information("Select one or more target photos first.")
            return
        answer = QMessageBox.question(
            self,
            "Remove GPS metadata?",
            f"Remove GPS metadata from {len(photos)} selected photo(s)?\n\n"
            "Each photo is backed up and verified. Other metadata is preserved.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._start_gps_batch(
            "remove GPS",
            photos,
            self._remove_gps_from_path,
        )

    def _remove_gps_from_path(self, path: Path) -> tuple[MetadataDocument, MetadataWriteResult]:
        original = self._metadata_service.load(path)
        return original, self._metadata_service.remove_gps(path, original)

    def _start_gps_batch(
        self,
        kind: str,
        photos: list[PhotoRecord],
        operation: Callable[[Path], MetadataWriteResult],
    ) -> None:
        if self._workers:
            self._show_information(
                "Wait for the current photo import to finish before editing GPS."
            )
            return
        paths = [photo.path for photo in photos]
        busy = [
            path
            for path in paths
            if self._metadata_key(path) in self._metadata_busy_paths
        ]
        if busy:
            self._show_information(
                "A metadata operation is already running for "
                + ", ".join(path.name for path in busy)
                + "."
            )
            return
        self._metadata_busy_paths.update(self._metadata_key(path) for path in paths)
        worker = _GpsBatchTask(kind, paths, operation)
        self._gps_batch_workers.append(worker)
        worker.signals.progress.connect(
            lambda current, total, task=worker: self._gps_batch_progress(
                task, current, total
            )
        )
        worker.signals.completed.connect(
            lambda outcomes, task=worker: self._gps_batch_completed(task, outcomes)
        )
        self._progress_bar.setRange(0, len(paths))
        self._progress_bar.setValue(0)
        self._progress_bar.setVisible(True)
        self._status_label.setText(f"{kind.capitalize()} · preparing verified writes…")
        QThreadPool.globalInstance().start(worker)

    def _gps_batch_progress(
        self,
        worker: _GpsBatchTask,
        current: int,
        total: int,
    ) -> None:
        self._progress_bar.setRange(0, total)
        self._progress_bar.setValue(current)
        self._status_label.setText(
            f"{worker.kind.capitalize()} · {current} of {total} photo(s)"
        )

    def _gps_batch_completed(
        self,
        worker: _GpsBatchTask,
        result: object,
    ) -> None:
        if worker in self._gps_batch_workers:
            self._gps_batch_workers.remove(worker)
        self._progress_bar.setVisible(False)
        outcomes = (
            result[1]
            if isinstance(result, tuple) and len(result) == 2
            else []
        )
        for path in worker.paths:
            self._metadata_busy_paths.discard(self._metadata_key(path))
        failures: list[tuple[Path, str]] = []
        successful = 0
        for item in outcomes:
            if not isinstance(item, tuple) or len(item) != 2:
                continue
            path, outcome = item
            if not isinstance(path, Path):
                continue
            if not isinstance(outcome, tuple) or len(outcome) != 2 or not isinstance(outcome[0], MetadataDocument) or not isinstance(outcome[1], MetadataWriteResult):
                failures.append((path, str(outcome)))
                continue
            original, metadata_result = outcome
            try:
                self._processing_history.record_completed_edit(
                    path, worker.kind, metadata_result.backup_path,
                    original.values, metadata_result.document.values,
                )
            except Exception:
                logger.exception("Could not record GPS edit history")
            successful += 1
            metadata = metadata_result.document
            self._metadata_cache[self._metadata_key(path)] = metadata
            photo = self._photo_for_path(path)
            if photo is not None:
                self._sync_photo_summary(
                    photo,
                    metadata,
                    set(metadata_result.modified_fields),
                )
            selected = self._gallery.selected_photos
            if len(selected) == 1 and self._metadata_key(selected[0].path) == self._metadata_key(path):
                self._inspector.set_metadata(metadata)
                self._set_editor_location_from_metadata(metadata)
        self._gallery.refresh_cards()
        self._update_library_views()
        total = len(worker.paths)
        self._status_label.setText(
            f"{worker.kind.capitalize()} complete · {successful} of {total} "
            "photo(s) saved with backup and verification"
        )
        if failures:
            details = "\n".join(
                f"• {path.name}: {message}" for path, message in failures[:5]
            )
            if len(failures) > 5:
                details += f"\n… and {len(failures) - 5} more failure(s)."
            QMessageBox.warning(
                self,
                "Some GPS changes failed",
                f"{successful} of {total} photo(s) completed successfully.\n\n{details}",
            )

    def _camera_table_selection_changed(self) -> None:
        self._show_camera_button.setEnabled(bool(self._camera_table.selectedItems()))

    def _show_camera_from_item(self, item: QTableWidgetItem) -> None:
        self._camera_table.selectRow(item.row())
        self._show_selected_camera()

    def _show_selected_camera(self) -> None:
        selected = self._camera_table.selectedItems()
        if not selected:
            self._show_information("Select a camera model first.")
            return
        camera = self._camera_table.item(selected[0].row(), 0).text()
        self._search_input.setText(camera)
        self.navigate_to("library")

    def _select_all_photos(self) -> None:
        self.navigate_to("library")
        self._gallery.select_all()

    def _remove_selected_photos(self) -> None:
        self.navigate_to("library")
        self._gallery.remove_selected()

    def _focus_search(self) -> None:
        self.navigate_to("library")
        self._search_input.setFocus()

    def _set_thumbnail_size(self, size: int) -> None:
        self._thumbnail_size_label.setText(f"{size} px")
        self._settings.setValue("thumbnail_size", size)
        if hasattr(self, "_gallery"):
            self._gallery.set_thumbnail_size(size)

    @staticmethod
    def _coordinate_input(minimum: float, maximum: float) -> QDoubleSpinBox:
        spin_box = QDoubleSpinBox()
        spin_box.setRange(minimum, maximum)
        spin_box.setDecimals(6)
        spin_box.setSingleStep(0.0001)
        spin_box.setKeyboardTracking(False)
        spin_box.setObjectName("coordinateInput")
        return spin_box

    def _action_page(
        self,
        title: str,
        description: str,
        action_label: str,
        callback: Callable[[], None],
    ) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(12)
        card = QFrame()
        card.setObjectName("pageCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(22, 21, 22, 22)
        card_layout.setSpacing(12)
        heading = QLabel(title)
        heading.setObjectName("cardTitleLarge")
        text = QLabel(description)
        text.setObjectName("bodyText")
        text.setWordWrap(True)
        button = QPushButton(action_label)
        button.setObjectName("primaryButton")
        button.clicked.connect(callback)
        card_layout.addWidget(heading)
        card_layout.addWidget(text)
        card_layout.addSpacing(2)
        card_layout.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(card)
        layout.addStretch(1)
        return page

    def _create_summary_card(self, value: str, caption: str) -> QFrame:
        card = QFrame()
        card.setObjectName("summaryCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 15, 14, 14)
        layout.setSpacing(5)
        value_label = QLabel(value)
        value_label.setObjectName("summaryValue")
        value_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        caption_label = QLabel(caption)
        caption_label.setObjectName("summaryCaption")
        caption_label.setWordWrap(True)
        layout.addWidget(value_label)
        layout.addWidget(caption_label)
        return card

    def _info_card(self, title: str, description: str) -> QFrame:
        card = QFrame()
        card.setObjectName("infoCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 13, 16, 13)
        layout.setSpacing(4)
        heading = QLabel(title)
        heading.setObjectName("cardTitle")
        body = QLabel(description)
        body.setObjectName("bodyText")
        body.setWordWrap(True)
        layout.addWidget(heading)
        layout.addWidget(body)
        return card

    @staticmethod
    def _configure_table(table: QTableWidget) -> None:
        table.setAlternatingRowColors(False)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        for column in range(1, table.columnCount()):
            table.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        table.setShowGrid(False)

    def _show_information(self, message: str) -> None:
        QMessageBox.information(self, "GeoTag Studio", message)
