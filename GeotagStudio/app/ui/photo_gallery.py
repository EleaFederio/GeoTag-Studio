"""Selectable thumbnail gallery for a local photo workspace."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QFont,
    QImageReader,
    QMouseEvent,
    QPainter,
    QPixmap,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.photo_formats import RAW_EXTENSIONS
from app.photo_manager import SUPPORTED_EXTENSIONS, PhotoRecord

_PHOTO_PATH_ROLE = int(Qt.ItemDataRole.UserRole)
_SORT_KEY_ROLE = _PHOTO_PATH_ROLE + 1


class _PhotoListItem(QListWidgetItem):
    """Compare gallery items by the current normalized per-item sort key."""

    def __lt__(self, other: QListWidgetItem) -> bool:
        left = self.data(_SORT_KEY_ROLE)
        right = other.data(_SORT_KEY_ROLE)
        if left is None or right is None:
            return self.text().casefold() < other.text().casefold()
        return left < right


class _PhotoListWidget(QListWidget):
    """Accept local image files and folders dropped into the gallery."""

    files_dropped = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._contains_supported_photo(event):
            event.acceptProposedAction()
            return
        event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if self._contains_supported_photo(event):
            event.acceptProposedAction()
            return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [
            Path(url.toLocalFile())
            for url in event.mimeData().urls()
            if url.isLocalFile()
        ]
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()
            return
        event.ignore()

    @staticmethod
    def _contains_supported_photo(
        event: QDragEnterEvent | QDragMoveEvent | QDropEvent,
    ) -> bool:
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            path = Path(url.toLocalFile())
            if path.is_dir() or path.suffix.lower() in SUPPORTED_EXTENSIONS:
                return True
        return False


class PhotoCard(QFrame):
    """Render a thumbnail and key photo details inside a selectable card."""

    activated = Signal()

    def __init__(self, photo: PhotoRecord, thumbnail_size: int = 170) -> None:
        super().__init__()
        self.setObjectName("photoCard")
        self.setProperty("selected", False)
        self._photo = photo
        self.setToolTip(str(photo.path))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 11)
        layout.setSpacing(6)

        self.thumbnail = QLabel()
        self.thumbnail.setObjectName("photoThumbnail")
        self.thumbnail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumbnail.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(self.thumbnail, 0, Qt.AlignmentFlag.AlignHCenter)

        name_row = QHBoxLayout()
        name_row.setSpacing(4)
        self.name_label = QLabel(photo.path.name)
        self.name_label.setObjectName("photoName")
        self.name_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.name_label.setToolTip(str(photo.path))
        self.name_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.name_label.setWordWrap(False)
        self.checkbox = QCheckBox()
        self.checkbox.setObjectName("photoCheckbox")
        self.checkbox.setToolTip("Select this photo")
        name_row.addWidget(self.name_label, 1)
        name_row.addWidget(self.checkbox)
        layout.addLayout(name_row)

        self.camera_label = QLabel(photo.camera)
        self.camera_label.setObjectName("photoDetails")
        self.camera_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.date_label = QLabel(photo.display_capture_date)
        self.date_label.setObjectName("photoDetails")
        self.date_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.dimensions_label = QLabel(
            f"{photo.display_dimensions}  ·  {photo.display_file_size}"
        )
        self.dimensions_label.setObjectName("photoDetails")
        self.dimensions_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )

        gps_row = QHBoxLayout()
        gps_row.setContentsMargins(0, 0, 0, 0)
        gps_row.setSpacing(5)
        self.gps_indicator = QLabel("●")
        self.gps_indicator.setObjectName(
            "photoGpsLocated"
            if photo.latitude is not None and photo.longitude is not None
            else "photoGpsMissing"
        )
        self.gps_indicator.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )
        self.gps_label = QLabel(
            "GPS tagged"
            if photo.latitude is not None and photo.longitude is not None
            else "No GPS"
        )
        self.gps_label.setObjectName("photoDetails")
        self.gps_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        gps_row.addWidget(self.gps_indicator)
        gps_row.addWidget(self.gps_label)
        gps_row.addStretch(1)

        layout.addWidget(self.camera_label)
        layout.addWidget(self.date_label)
        layout.addWidget(self.dimensions_label)
        layout.addLayout(gps_row)
        self.set_thumbnail_size(thumbnail_size)

    def _load_thumbnail(self, path: Path, size: int) -> None:
        image_height = max(72, round(size * 0.59))
        if self._photo.thumbnail_data:
            thumbnail = QPixmap()
            if thumbnail.loadFromData(self._photo.thumbnail_data):
                self.thumbnail.setPixmap(
                    thumbnail.scaled(
                        size,
                        image_height,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
                return
        if path.suffix.lower() not in RAW_EXTENSIONS:
            reader = QImageReader(str(path))
            reader.setAutoTransform(True)
            original_size = reader.size()
            if original_size.isValid():
                reader.setScaledSize(
                    original_size.scaled(
                        size,
                        image_height,
                        Qt.AspectRatioMode.KeepAspectRatio,
                    )
                )
            thumbnail = reader.read()
            if not thumbnail.isNull():
                self.thumbnail.setPixmap(QPixmap.fromImage(thumbnail))
                return

        image = QPixmap(size, image_height)
        image.fill(QColor("#18263a"))
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#213853"))
        mark_size = min(64, image_height - 12)
        mark_x = (size - mark_size) // 2
        mark_y = (image_height - mark_size) // 2
        painter.drawRoundedRect(mark_x, mark_y, mark_size, mark_size, 14, 14)
        painter.setPen(QColor("#79bfff"))
        painter.setFont(QFont("Segoe UI", 13, QFont.Weight.Bold))
        painter.drawText(image.rect(), Qt.AlignmentFlag.AlignCenter, path.suffix[1:].upper())
        painter.end()
        self.thumbnail.setPixmap(image)

    def set_thumbnail_size(self, size: int) -> None:
        """Resize the preview and card to match the user's gallery preference."""
        image_height = max(72, round(size * 0.59))
        self.thumbnail.setFixedSize(size, image_height)
        self._load_thumbnail(self._photo.path, size)
        self.setFixedSize(size + 24, image_height + 136)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.activated.emit()
        super().mouseReleaseEvent(event)

    def set_selected(self, selected: bool) -> None:
        """Refresh the visible selection outline without replacing the card."""
        self.setProperty("selected", selected)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()


class PhotoGallery(QWidget):
    """Display, filter, select, and remove photos from the current workspace."""

    selection_changed = Signal(object)
    remove_requested = Signal(object)
    request_import = Signal()
    files_dropped = Signal(object)
    post_capture_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self._photos: dict[str, PhotoRecord] = {}
        self._cards: dict[str, PhotoCard] = {}
        self._items: dict[str, QListWidgetItem] = {}
        self._filter_text = ""
        self._thumbnail_size = 170
        self._build_ui()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if _PhotoListWidget._contains_supported_photo(event):
            event.acceptProposedAction()
            return
        event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if _PhotoListWidget._contains_supported_photo(event):
            event.acceptProposedAction()
            return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [
            Path(url.toLocalFile())
            for url in event.mimeData().urls()
            if url.isLocalFile()
            and (
                Path(url.toLocalFile()).is_dir()
                or Path(url.toLocalFile()).suffix.lower() in SUPPORTED_EXTENSIONS
            )
        ]
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()
            return
        event.ignore()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        toolbar = QHBoxLayout()
        self._result_count = QLabel("0 photos")
        self._result_count.setObjectName("galleryCount")
        toolbar.addWidget(self._result_count)
        toolbar.addStretch(1)
        self._select_all_button = QPushButton("Select all")
        self._select_all_button.setObjectName("subtleButton")
        self._select_all_button.setToolTip("Select every visible photo (Ctrl+A)")
        self._select_all_button.clicked.connect(self.select_all)
        toolbar.addWidget(self._select_all_button)
        self._clear_selection_button = QPushButton("Clear selection")
        self._clear_selection_button.setObjectName("subtleButton")
        self._clear_selection_button.clicked.connect(self.clear_selection)
        toolbar.addWidget(self._clear_selection_button)
        self._post_capture_button = QPushButton("Post-Capture Editor")
        self._post_capture_button.setObjectName("secondaryButton")
        self._post_capture_button.setToolTip("Create a timestamped photo derivative")
        self._post_capture_button.clicked.connect(
            lambda: self.post_capture_requested.emit(self.selected_photos)
        )
        toolbar.addWidget(self._post_capture_button)
        self._remove_button = QPushButton("Remove selected")
        self._remove_button.setObjectName("dangerButton")
        self._remove_button.setToolTip("Remove the selected photos from this library")
        self._remove_button.clicked.connect(self.remove_selected)
        toolbar.addWidget(self._remove_button)
        self._sort_combo = QComboBox()
        self._sort_combo.setObjectName("gallerySort")
        self._sort_combo.setToolTip("Sort photos in the library")
        for label, key in (
            ("Name A–Z", "name_asc"),
            ("Name Z–A", "name_desc"),
            ("Capture date: newest", "date_newest"),
            ("Capture date: oldest", "date_oldest"),
            ("Camera A–Z", "camera"),
            ("File size: largest", "size_desc"),
            ("File size: smallest", "size_asc"),
        ):
            self._sort_combo.addItem(label, key)
        self._sort_combo.currentIndexChanged.connect(self._apply_sort)
        toolbar.addWidget(self._sort_combo)
        self._gps_filter = QComboBox()
        self._gps_filter.setObjectName("gallerySort")
        self._gps_filter.setToolTip("Filter by GPS availability")
        self._gps_filter.addItem("All locations", "all")
        self._gps_filter.addItem("With GPS", "with_gps")
        self._gps_filter.addItem("Without GPS", "without_gps")
        self._gps_filter.currentIndexChanged.connect(self._apply_filter)
        toolbar.addWidget(self._gps_filter)
        layout.addLayout(toolbar)

        self._stack = QStackedWidget()

        empty_page = QWidget()
        empty_layout = QVBoxLayout(empty_page)
        empty_layout.setContentsMargins(12, 12, 12, 12)
        empty_card = QFrame()
        empty_card.setObjectName("emptyStateCard")
        empty_card_layout = QVBoxLayout(empty_card)
        empty_card_layout.setContentsMargins(35, 40, 35, 38)
        empty_card_layout.setSpacing(12)
        empty_heading = QLabel("Your photo library is ready.")
        empty_heading.setObjectName("emptyStateTitle")
        empty_heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_description = QLabel(
            "Add JPG, JPEG, ARW, DNG, TIFF or PNG photos. Your original files remain untouched."
        )
        empty_description.setObjectName("emptyStateDescription")
        empty_description.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_description.setWordWrap(True)
        add_photos_button = QPushButton("Add photos")
        add_photos_button.setObjectName("primaryButton")
        add_photos_button.clicked.connect(self.request_import.emit)
        empty_card_layout.addStretch(1)
        empty_card_layout.addWidget(empty_heading)
        empty_card_layout.addWidget(empty_description)
        empty_card_layout.addSpacing(8)
        empty_card_layout.addWidget(add_photos_button, 0, Qt.AlignmentFlag.AlignHCenter)
        empty_card_layout.addStretch(1)
        empty_layout.addWidget(empty_card)
        self._empty_page = empty_page
        self._stack.addWidget(empty_page)

        self._list = _PhotoListWidget()
        self._list.setObjectName("photoGallery")
        self._list.setViewMode(QListWidget.ViewMode.IconMode)
        self._list.setFlow(QListWidget.Flow.LeftToRight)
        self._list.setMovement(QListWidget.Movement.Static)
        self._list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self._list.setWrapping(True)
        self._list.setWordWrap(False)
        self._list.setSpacing(10)
        self._list.setGridSize(QSize(208, 250))
        self._list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.itemSelectionChanged.connect(self._selection_updated)
        self._list.customContextMenuRequested.connect(self._show_context_menu)
        self._list.files_dropped.connect(self.files_dropped.emit)
        self._stack.addWidget(self._list)

        self._filter_empty_page = QWidget()
        filtered_layout = QVBoxLayout(self._filter_empty_page)
        filtered_label = QLabel("No photos match the current filters.")
        filtered_label.setObjectName("emptyStateDescription")
        filtered_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        filtered_layout.addWidget(filtered_label)
        self._filter_empty_index = self._stack.addWidget(self._filter_empty_page)

        layout.addWidget(self._stack, 1)
        self._update_empty_state()

    @property
    def photos(self) -> list[PhotoRecord]:
        """Return the photos currently held in the library."""
        return list(self._photos.values())

    @property
    def selected_photos(self) -> list[PhotoRecord]:
        """Return photos selected by checkboxes or standard list selection."""
        return [
            self._photos[item.data(Qt.ItemDataRole.UserRole)]
            for item in self._list.selectedItems()
            if item.data(Qt.ItemDataRole.UserRole) in self._photos
        ]

    def add_photos(self, photos: list[PhotoRecord]) -> int:
        """Add photos to the gallery, ignoring duplicate absolute paths."""
        existing_paths = set(self._photos)
        added = 0
        for photo in photos:
            path_key = str(photo.path.resolve()).casefold()
            if path_key in existing_paths:
                continue
            existing_paths.add(path_key)
            item = _PhotoListItem(photo.path.name)
            item.setData(Qt.ItemDataRole.UserRole, path_key)
            item.setSizeHint(QSize(198, 242))
            self._list.addItem(item)
            card = PhotoCard(photo)
            self._photos[path_key] = photo
            self._cards[path_key] = card
            self._items[path_key] = item
            self._list.setItemWidget(item, card)
            card.activated.connect(
                lambda selected_key=path_key: self._toggle_item(
                    self._items[selected_key]
                )
            )
            card.checkbox.toggled.connect(
                lambda checked, selected_key=path_key: self._set_item_selected(
                    self._items[selected_key], checked
                )
            )
            added += 1
        self._apply_sort()
        self._apply_filter()
        return added

    def set_filter(self, query: str) -> None:
        """Filter photos by file name, camera model, or GPS status."""
        self._filter_text = query.strip().casefold()
        self._apply_filter()

    def select_all(self) -> None:
        """Select all currently visible photos."""
        with QSignalBlocker(self._list.selectionModel()):
            for path_key, card in self._cards.items():
                item = self._items[path_key]
                if not item.isHidden():
                    item.setSelected(True)
                    self._set_checkbox(card, True)
        self._selection_updated()

    def clear_selection(self) -> None:
        """Clear the current multi-selection."""
        with QSignalBlocker(self._list.selectionModel()):
            self._list.clearSelection()
        self._selection_updated()

    def select_photo(self, path: Path) -> bool:
        """Select one photo by path, clearing a filter if it currently hides it."""
        path_key = str(path.resolve()).casefold()
        item = self._items.get(path_key)
        if item is None:
            return False
        if item.isHidden():
            self.set_filter("")
        with QSignalBlocker(self._list.selectionModel()):
            self._list.clearSelection()
            item.setSelected(True)
            self._set_checkbox(self._cards[path_key], True)
        self._selection_updated()
        return True

    def remove_selected(self) -> None:
        """Request removal from the library without deleting source files."""
        selected = self.selected_photos
        if selected:
            self.remove_requested.emit(selected)

    def remove_photos(self, photos: list[PhotoRecord]) -> None:
        """Remove confirmed photos from the library and preserve their files."""
        paths = {str(photo.path.resolve()).casefold() for photo in photos}
        selected_items = [self._items[path] for path in paths if path in self._items]
        with QSignalBlocker(self._list.selectionModel()):
            for item in selected_items:
                path_key = item.data(Qt.ItemDataRole.UserRole)
                self._photos.pop(path_key, None)
                self._cards.pop(path_key, None)
                self._items.pop(path_key, None)
                self._list.takeItem(self._list.row(item))
        self._apply_filter()
        self._selection_updated()

    def refresh_cards(self) -> None:
        """Refresh card labels after in-memory metadata edits."""
        for path_key, photo in self._photos.items():
            item = self._items[path_key]
            old_card = self._cards[path_key]
            card = PhotoCard(photo, self._thumbnail_size)
            card.checkbox.toggled.connect(
                lambda checked, selected_key=path_key: self._set_item_selected(
                    self._items[selected_key], checked
                )
            )
            card.activated.connect(
                lambda selected_key=path_key: self._toggle_item(
                    self._items[selected_key]
                )
            )
            self._set_checkbox(card, item.isSelected())
            self._cards[path_key] = card
            self._list.setItemWidget(item, card)
            old_card.deleteLater()
        self._selection_updated()

    def set_thumbnail_size(self, size: int) -> None:
        """Resize visible photo cards without changing their selection."""
        self._thumbnail_size = size
        image_height = max(72, round(size * 0.59))
        card_size = QSize(size + 30, image_height + 142)
        self._list.setGridSize(QSize(card_size.width() + 10, card_size.height() + 6))
        for path_key, card in self._cards.items():
            item = self._items[path_key]
            card.set_thumbnail_size(size)
            item.setSizeHint(card_size)
        self._list.scheduleDelayedItemsLayout()

    def _toggle_item(self, item: QListWidgetItem) -> None:
        item.setSelected(not item.isSelected())

    def _set_item_selected(self, item: QListWidgetItem, selected: bool) -> None:
        item.setSelected(selected)

    @staticmethod
    def _set_checkbox(card: PhotoCard, checked: bool) -> None:
        with QSignalBlocker(card.checkbox):
            card.checkbox.setChecked(checked)

    def _selection_updated(self) -> None:
        selected_keys = {
            item.data(Qt.ItemDataRole.UserRole) for item in self._list.selectedItems()
        }
        for path_key, card in self._cards.items():
            card.set_selected(path_key in selected_keys)
            self._set_checkbox(card, path_key in selected_keys)
        selected_count = len(selected_keys)
        self._remove_button.setEnabled(selected_count > 0)
        self._clear_selection_button.setEnabled(selected_count > 0)
        self._post_capture_button.setEnabled(selected_count > 0)
        self.selection_changed.emit(self.selected_photos)

    def _apply_filter(self, index: int = -1) -> None:
        matching = 0
        gps_filter = (
            self._gps_filter.itemData(index)
            if index >= 0
            else self._gps_filter.currentData()
        )
        for path_key, photo in self._photos.items():
            item = self._items[path_key]
            searchable = f"{photo.path.name} {photo.camera} {photo.gps_status}".casefold()
            hidden = self._filter_text not in searchable
            has_gps = photo.latitude is not None and photo.longitude is not None
            if gps_filter == "with_gps" and not has_gps:
                hidden = True
            elif gps_filter == "without_gps" and has_gps:
                hidden = True
            item.setHidden(hidden)
            if not hidden:
                matching += 1
        if self._photos and matching == 0:
            self._stack.setCurrentIndex(self._filter_empty_index)
        else:
            self._stack.setCurrentWidget(self._empty_page if not self._photos else self._list)
        self._result_count.setText(
            f"{matching} photo{'s' if matching != 1 else ''}"
            if matching == len(self._photos)
            else f"{matching} of {len(self._photos)} photos"
        )

    def _update_empty_state(self) -> None:
        self._apply_filter()

    def _apply_sort(self, index: int = -1) -> None:
        mode = (
            self._sort_combo.itemData(index)
            if index >= 0
            else self._sort_combo.currentData()
        )
        for path_key, photo in self._photos.items():
            item = self._items[path_key]
            name = photo.path.name.casefold()
            if mode == "date_newest":
                date_key = photo.captured_at
                seconds = (
                    date_key.toordinal() * 86400
                    + date_key.hour * 3600
                    + date_key.minute * 60
                    + date_key.second
                    if date_key
                    else 0
                )
                sort_key = (
                    date_key is None,
                    -seconds,
                    name,
                )
            elif mode == "date_oldest":
                date_key = photo.captured_at
                seconds = (
                    date_key.toordinal() * 86400
                    + date_key.hour * 3600
                    + date_key.minute * 60
                    + date_key.second
                    if date_key
                    else 0
                )
                sort_key = (
                    date_key is None,
                    seconds,
                    name,
                )
            elif mode == "camera":
                sort_key = (photo.camera.casefold(), name)
            elif mode in {"size_desc", "size_asc"}:
                sort_key = (photo.file_size_bytes, name)
            else:
                sort_key = (name,)
            item.setData(_SORT_KEY_ROLE, sort_key)
        self._list.sortItems(
            Qt.SortOrder.DescendingOrder if mode in {"name_desc", "size_desc"}
            else Qt.SortOrder.AscendingOrder
        )

    def _show_context_menu(self, position: QPoint) -> None:
        item = self._list.itemAt(position)
        if item is not None and not item.isSelected():
            self._list.clearSelection()
            item.setSelected(True)
        menu = QMenu(self)
        select_all_action = menu.addAction("Select all visible photos")
        select_all_action.triggered.connect(self.select_all)
        clear_action = menu.addAction("Clear selection")
        clear_action.setEnabled(bool(self._list.selectedItems()))
        clear_action.triggered.connect(self.clear_selection)
        menu.addSeparator()
        remove_action = menu.addAction("Remove selected from library")
        remove_action.setEnabled(bool(self._list.selectedItems()))
        remove_action.triggered.connect(self.remove_selected)
        menu.exec(self._list.mapToGlobal(position))
