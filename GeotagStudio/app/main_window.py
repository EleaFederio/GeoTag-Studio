"""Dark, keyboard-accessible desktop workspace for GeoTag Studio."""

from __future__ import annotations

import csv
import logging
import webbrowser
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
    QDateTimeEdit,
    QDoubleSpinBox,
    QButtonGroup,
    QDialog,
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
    QPushButton,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QStatusBar,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.photo_manager import SUPPORTED_EXTENSIONS, PhotoManager, PhotoRecord
from app.ui.metadata_editor_dialog import MetadataEditorDialog
from app.ui.metadata_inspector import MetadataInspector
from app.ui.photo_gallery import PhotoGallery
from app.services.metadata_service import (
    MetadataDocument,
    MetadataError,
    MetadataService,
    MetadataWriteResult,
)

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


class MainWindow(QMainWindow):
    """Responsive photo workspace with nine navigable desktop sections."""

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
            "Find geotagged photos and open their coordinates in OpenStreetMap.",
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
            "batch",
            "Batch Processing",
            "Batch processing",
            "Apply GPS coordinates to the current multi-selection.",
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
        self._navigation_buttons: dict[str, QPushButton] = {}
        self._page_indexes: dict[str, int] = {}
        self._workers: list[_PhotoImportWorker] = []
        self._metadata_service = MetadataService()
        self._metadata_cache: dict[str, MetadataDocument] = {}
        self._metadata_workers: list[_MetadataTask] = []
        self._metadata_busy_paths: set[str] = set()
        self._active_metadata_dialog: MetadataEditorDialog | None = None
        self._inspected_path_key: str | None = None

        self._load_stylesheet()
        self._build_layout()
        self._create_shortcuts()
        self._restore_settings()
        self._update_library_views()

    def _load_stylesheet(self) -> None:
        stylesheet_path = (
            Path(__file__).resolve().parent.parent
            / "resources"
            / "styles"
            / "app.qss"
        )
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
        self._gallery.remove_requested.connect(self._remove_photos)
        return self._gallery

    def _create_gps_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(12)
        info = self._info_card(
            "GPS coordinates in your library",
            "Review photos that already contain GPS coordinates. Open a selected "
            "location in OpenStreetMap; this does not change the image.",
        )
        layout.addWidget(info)

        self._gps_table = QTableWidget(0, 4)
        self._gps_table.setObjectName("dataTable")
        self._gps_table.setHorizontalHeaderLabels(
            ("File name", "Camera", "Latitude", "Longitude")
        )
        self._configure_table(self._gps_table)
        self._gps_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self._gps_table.itemSelectionChanged.connect(self._gps_table_selection_changed)
        layout.addWidget(self._gps_table, 1)

        actions = QHBoxLayout()
        actions.addStretch(1)
        self._open_map_button = QPushButton("Open selected location in OpenStreetMap")
        self._open_map_button.setObjectName("secondaryButton")
        self._open_map_button.setEnabled(False)
        self._open_map_button.clicked.connect(self._open_selected_map_location)
        actions.addWidget(self._open_map_button)
        layout.addLayout(actions)
        return page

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
                "Set a shared capture date and time for the current selection. These "
                "changes stay in the open workspace; image files are not modified.",
            )
        )

        card = QFrame()
        card.setObjectName("pageCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(22, 20, 22, 20)
        card_layout.setSpacing(14)
        heading = QLabel("New capture date & time")
        heading.setObjectName("cardTitle")
        self._date_time_edit = QDateTimeEdit()
        self._date_time_edit.setObjectName("dateTimeEdit")
        self._date_time_edit.setCalendarPopup(True)
        self._date_time_edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self._date_time_edit.setDateTime(QDateTime.currentDateTime())
        self._apply_date_button = QPushButton("Apply to selected photos")
        self._apply_date_button.setObjectName("primaryButton")
        self._apply_date_button.setEnabled(False)
        self._apply_date_button.clicked.connect(self._apply_capture_date)
        self._date_selection_hint = QLabel("Select one or more photos first.")
        self._date_selection_hint.setObjectName("bodyText")
        card_layout.addWidget(heading)
        card_layout.addWidget(self._date_time_edit)
        card_layout.addWidget(self._date_selection_hint)
        card_layout.addWidget(self._apply_date_button, 0, Qt.AlignmentFlag.AlignLeft)
        card_layout.addStretch(1)
        layout.addWidget(card)
        layout.addStretch(1)
        return page

    def _create_batch_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(
            self._info_card(
                "Batch GPS for your selection",
                "Set GPS coordinates on several selected photos at once. The update "
                "applies to the current session only and never writes to the files.",
            )
        )

        card = QFrame()
        card.setObjectName("pageCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(22, 20, 22, 20)
        card_layout.setSpacing(14)
        heading = QLabel("Coordinates to apply")
        heading.setObjectName("cardTitle")
        form = QFormLayout()
        self._batch_latitude = self._coordinate_input(-90, 90)
        self._batch_longitude = self._coordinate_input(-180, 180)
        form.addRow("Latitude", self._batch_latitude)
        form.addRow("Longitude", self._batch_longitude)
        self._batch_gps_button = QPushButton("Set GPS on selected photos")
        self._batch_gps_button.setObjectName("primaryButton")
        self._batch_gps_button.setEnabled(False)
        self._batch_gps_button.clicked.connect(self._apply_batch_gps)
        self._batch_gps_hint = QLabel("Select one or more photos first.")
        self._batch_gps_hint.setObjectName("bodyText")
        card_layout.addWidget(heading)
        card_layout.addLayout(form)
        card_layout.addWidget(self._batch_gps_hint)
        card_layout.addWidget(self._batch_gps_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(card)
        layout.addStretch(1)
        return page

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
                "Camera models in your library",
                "Choose a camera and show its photos in the library. Camera profiles "
                "are derived from each photo's readable metadata.",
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
        return page

    def _create_settings_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(
            self._info_card(
                "Make the workspace yours",
                "Tune the thumbnail scale and decide whether photo removal needs "
                "confirmation. Removing a photo from the library never deletes its file.",
            )
        )

        appearance = QFrame()
        appearance.setObjectName("pageCard")
        appearance_layout = QVBoxLayout(appearance)
        appearance_layout.setContentsMargins(21, 19, 21, 20)
        appearance_layout.setSpacing(10)
        appearance_title = QLabel("Photo thumbnails")
        appearance_title.setObjectName("cardTitle")
        appearance_hint = QLabel("Adjust the preview size in the photo gallery.")
        appearance_hint.setObjectName("bodyText")
        self._thumbnail_size_label = QLabel("170 px")
        self._thumbnail_size_label.setObjectName("settingValue")
        self._thumbnail_slider = QSlider(Qt.Orientation.Horizontal)
        self._thumbnail_slider.setObjectName("settingSlider")
        self._thumbnail_slider.setRange(120, 220)
        self._thumbnail_slider.setSingleStep(10)
        self._thumbnail_slider.setPageStep(20)
        self._thumbnail_slider.valueChanged.connect(self._set_thumbnail_size)
        appearance_layout.addWidget(appearance_title)
        appearance_layout.addWidget(appearance_hint)
        appearance_layout.addWidget(self._thumbnail_slider)
        appearance_layout.addWidget(self._thumbnail_size_label)
        layout.addWidget(appearance)

        library = QFrame()
        library.setObjectName("pageCard")
        library_layout = QVBoxLayout(library)
        library_layout.setContentsMargins(21, 18, 21, 18)
        library_layout.setSpacing(10)
        library_title = QLabel("Library behavior")
        library_title.setObjectName("cardTitle")
        self._confirm_removal_checkbox = QCheckBox(
            "Confirm before removing photos from the library"
        )
        self._confirm_removal_checkbox.setObjectName("settingCheckBox")
        self._confirm_removal_checkbox.toggled.connect(
            lambda value: self._settings.setValue("confirm_removal", value)
        )
        library_layout.addWidget(library_title)
        library_layout.addWidget(self._confirm_removal_checkbox)
        layout.addWidget(library)
        layout.addStretch(1)
        return page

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
        with QSignalBlocker(self._thumbnail_slider):
            self._thumbnail_slider.setValue(
                int(self._settings.value("thumbnail_size", 170))
            )
        with QSignalBlocker(self._confirm_removal_checkbox):
            self._confirm_removal_checkbox.setChecked(
                self._settings.value("confirm_removal", True, type=bool)
            )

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
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Add photos to GeoTag Studio",
            "",
            "Supported photos (*.jpg *.jpeg *.arw *.tif *.tiff *.png);;All files (*)",
        )
        if files:
            self._start_import([Path(path) for path in files])

    def _import_photo_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Add a photo folder to GeoTag Studio"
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
        count = len(photos)
        self._selection_status.setText(f"{count} selected")
        self._apply_date_button.setEnabled(count > 0)
        self._batch_gps_button.setEnabled(count > 0)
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
                f"The new date and time will apply to {count} selected "
                f"photo{'s' if count != 1 else ''}."
            )
            self._batch_gps_hint.setText(
                f"GPS coordinates will apply to {count} selected "
                f"photo{'s' if count != 1 else ''}."
            )
        else:
            self._date_selection_hint.setText("Select one or more photos first.")
            self._batch_gps_hint.setText("Select one or more photos first.")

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
        self._active_metadata_dialog = dialog
        dialog.restore_requested.connect(
            lambda selected=photo, editor=dialog: self._restore_metadata_backup(
                selected, editor
            )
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
        if kind in {"write", "restore"}:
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
        if worker.kind == "load" and isinstance(result, MetadataDocument):
            self._accept_metadata(photo, result)
            return
        if worker.kind == "write" and isinstance(result, MetadataWriteResult):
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
            photo.latitude = float(values["gps_latitude"]) if values["gps_latitude"] else None
        if "gps_longitude" in fields:
            photo.longitude = float(values["gps_longitude"]) if values["gps_longitude"] else None
        if fields & {"datetime_original", "create_date"}:
            capture_date = values["datetime_original"] or values["create_date"]
            photo.captured_at = None
            for date_format in ("%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M:%S"):
                try:
                    photo.captured_at = datetime.strptime(capture_date, date_format)
                    break
                except ValueError:
                    continue

    def _apply_capture_date(self) -> None:
        photos = self._gallery.selected_photos
        if not photos:
            self._show_information("Select one or more photos first.")
            return
        timestamp = self._date_time_edit.dateTime().toPython()
        for photo in photos:
            photo.captured_at = timestamp
        self._gallery.refresh_cards()
        self._status_label.setText(
            f"Updated capture date for {len(photos)} photo(s) in this session only"
        )

    def _apply_batch_gps(self) -> None:
        photos = self._gallery.selected_photos
        if not photos:
            self._show_information("Select one or more photos first.")
            return
        latitude = self._batch_latitude.value()
        longitude = self._batch_longitude.value()
        for photo in photos:
            photo.latitude = latitude
            photo.longitude = longitude
        self._gallery.refresh_cards()
        self._update_library_views()
        self._status_label.setText(
            f"Updated GPS for {len(photos)} photo(s) in this session only"
        )

    def _export_metadata(self) -> None:
        if not self._gallery.photos:
            self._show_information("Add photos before exporting library metadata.")
            return
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Export photo metadata",
            str(Path.home() / "geotag-studio-metadata.csv"),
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
        if hasattr(self, "_gps_table"):
            self._gps_table.setRowCount(len(located))
            for row, photo in enumerate(located):
                values = (
                    photo.path.name,
                    photo.camera,
                    f"{photo.latitude:.6f}",
                    f"{photo.longitude:.6f}",
                )
                for column, value in enumerate(values):
                    cell = QTableWidgetItem(value)
                    cell.setData(Qt.ItemDataRole.UserRole, str(photo.path))
                    self._gps_table.setItem(row, column, cell)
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

    def _gps_table_selection_changed(self) -> None:
        selected = self._gps_table.selectedItems()
        self._open_map_button.setEnabled(bool(selected))

    def _open_selected_map_location(self) -> None:
        selected = self._gps_table.selectedItems()
        if not selected:
            self._show_information("Select a geotagged photo first.")
            return
        row = selected[0].row()
        latitude = self._gps_table.item(row, 2).text()
        longitude = self._gps_table.item(row, 3).text()
        url = (
            "https://www.openstreetmap.org/?mlat="
            f"{latitude}&mlon={longitude}#map=15/{latitude}/{longitude}"
        )
        if not webbrowser.open(url):
            self._show_information("Could not open OpenStreetMap in your browser.")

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
