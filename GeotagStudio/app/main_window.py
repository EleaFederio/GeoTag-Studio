"""Main application window and top-level page navigation."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.ui.navigation_page import NavigationPage


class MainWindow(QMainWindow):
    """Application shell with sidebar navigation and workspace pages."""

    navigation_changed = Signal(str)

    _PAGES: tuple[tuple[str, str, str, str], ...] = (
        (
            "overview",
            "Overview",
            "Your workspace",
            "A clear view of your geotagging work.",
        ),
        (
            "library",
            "Photo Library",
            "Photo library",
            "Browse and organize your supported photos.",
        ),
        ("map", "Map", "Photo map", "Explore your photos by location."),
        ("metadata", "Metadata", "Metadata editor", "Review and edit photo metadata."),
        (
            "batch",
            "Batch Processing",
            "Batch processing",
            "Apply consistent updates to multiple photos.",
        ),
    )

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("GeoTag Studio")
        self.setMinimumSize(980, 640)
        self.resize(1240, 800)
        self._navigation_buttons: dict[str, QPushButton] = {}
        self._page_indexes: dict[str, int] = {}

        self._load_stylesheet()
        self._build_layout()

    def _load_stylesheet(self) -> None:
        stylesheet_path = (
            Path(__file__).resolve().parent.parent
            / "resources"
            / "styles"
            / "app.qss"
        )
        self.setStyleSheet(stylesheet_path.read_text(encoding="utf-8"))

    def _build_layout(self) -> None:
        central_widget = QWidget(self)
        root_layout = QHBoxLayout(central_widget)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        self._build_sidebar(root_layout)

        workspace = QWidget(central_widget)
        workspace_layout = QVBoxLayout(workspace)
        workspace_layout.setContentsMargins(40, 30, 40, 36)
        workspace_layout.setSpacing(26)

        self._build_header(workspace_layout)
        self._build_pages(workspace_layout)

        root_layout.addWidget(workspace, 1)
        self.setCentralWidget(central_widget)

    def _build_sidebar(self, root_layout: QHBoxLayout) -> None:
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(246)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(20, 26, 20, 20)
        layout.setSpacing(8)

        brand = QHBoxLayout()
        brand.setSpacing(12)
        mark = QLabel("G")
        mark.setObjectName("brandMark")
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand.addWidget(mark)

        brand_text = QVBoxLayout()
        brand_text.setSpacing(1)
        name = QLabel("GeoTag Studio")
        name.setObjectName("brandName")
        tagline = QLabel("PHOTO WORKSPACE")
        tagline.setObjectName("brandTagline")
        brand_text.addWidget(name)
        brand_text.addWidget(tagline)
        brand.addLayout(brand_text, 1)
        layout.addLayout(brand)
        layout.addSpacing(38)

        section_label = QLabel("WORKSPACE")
        section_label.setObjectName("sidebarSectionLabel")
        layout.addWidget(section_label)
        layout.addSpacing(7)

        for page_id, label, _title, _description in self._PAGES:
            button = QPushButton(label)
            button.setObjectName("navigationButton")
            button.setCheckable(True)
            button.setProperty("pageId", page_id)
            button.clicked.connect(
                lambda _checked=False, selected_page=page_id: self.navigate_to(
                    selected_page
                )
            )
            self._navigation_buttons[page_id] = button
            layout.addWidget(button)

        layout.addStretch(1)
        divider = QFrame()
        divider.setObjectName("sidebarDivider")
        divider.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(divider)

        footer = QLabel("READY TO WORK\nYour originals stay yours.")
        footer.setObjectName("sidebarFooter")
        layout.addWidget(footer)

        root_layout.addWidget(sidebar)

    def _build_header(self, workspace_layout: QVBoxLayout) -> None:
        header = QHBoxLayout()
        header.setSpacing(20)

        title_block = QVBoxLayout()
        title_block.setSpacing(5)
        self._page_title = QLabel()
        self._page_title.setObjectName("pageTitle")
        self._page_description = QLabel()
        self._page_description.setObjectName("pageDescription")
        title_block.addWidget(self._page_title)
        title_block.addWidget(self._page_description)
        header.addLayout(title_block, 1)

        self._status_badge = QLabel("  LOCAL WORKSPACE  ")
        self._status_badge.setObjectName("statusBadge")
        self._status_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self._status_badge, 0, Qt.AlignmentFlag.AlignTop)
        workspace_layout.addLayout(header)

    def _build_pages(self, workspace_layout: QVBoxLayout) -> None:
        self._pages = QStackedWidget()
        self._pages.currentChanged.connect(self._on_page_changed)

        for page_id, label, title, description in self._PAGES:
            if page_id == "overview":
                page = self._create_overview_page()
            else:
                page = NavigationPage(
                    title=f"{label} is ready for your photos",
                    description=(
                        f"{description} Add photos to your library to get started."
                    ),
                    action_text="Go to Photo Library",
                    parent=self,
                )
                page.action_requested.connect(
                    lambda selected_page="library": self.navigate_to(selected_page)
                )

            self._page_indexes[page_id] = self._pages.addWidget(page)

        workspace_layout.addWidget(self._pages, 1)
        self._on_page_changed(self._pages.currentIndex())

    def _create_overview_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(22)

        welcome = QFrame()
        welcome.setObjectName("welcomeCard")
        welcome_layout = QVBoxLayout(welcome)
        welcome_layout.setContentsMargins(32, 30, 32, 30)
        welcome_layout.setSpacing(12)

        eyebrow = QLabel("WELCOME TO YOUR PHOTO WORKSPACE")
        eyebrow.setObjectName("eyebrow")
        welcome_layout.addWidget(eyebrow)

        welcome_title = QLabel("Every place has a story.")
        welcome_title.setObjectName("welcomeTitle")
        welcome_layout.addWidget(welcome_title)

        welcome_description = QLabel(
            "Organize your photos, add precise locations, and keep your originals safe."
        )
        welcome_description.setObjectName("welcomeDescription")
        welcome_description.setWordWrap(True)
        welcome_layout.addWidget(welcome_description)

        library_button = QPushButton("Open Photo Library")
        library_button.setObjectName("primaryButton")
        library_button.setFixedWidth(176)
        library_button.clicked.connect(lambda: self.navigate_to("library"))
        welcome_layout.addSpacing(4)
        welcome_layout.addWidget(library_button)
        welcome_layout.addStretch(1)

        layout.addWidget(welcome, 2)

        section_heading = QLabel("A WORKSPACE BUILT FOR YOUR PHOTOS")
        section_heading.setObjectName("sectionHeading")
        layout.addWidget(section_heading)

        cards_layout = QHBoxLayout()
        cards_layout.setSpacing(16)
        cards = (
            ("01", "Organize", "Bring your supported photo formats together."),
            ("02", "Locate", "Add GPS coordinates and explore them on a map."),
            ("03", "Preserve", "Work confidently while keeping source files safe."),
        )
        for number, title, description in cards:
            card = QFrame()
            card.setObjectName("featureCard")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(20, 19, 20, 20)
            card_layout.setSpacing(9)

            card_number = QLabel(number)
            card_number.setObjectName("cardNumber")
            card_title = QLabel(title)
            card_title.setObjectName("cardTitle")
            card_description = QLabel(description)
            card_description.setObjectName("cardDescription")
            card_description.setWordWrap(True)

            card_layout.addWidget(card_number)
            card_layout.addWidget(card_title)
            card_layout.addWidget(card_description)
            card_layout.addStretch(1)
            cards_layout.addWidget(card, 1)

        layout.addLayout(cards_layout, 1)
        return page

    def navigate_to(self, page_id: str) -> None:
        """Display a page by its stable navigation identifier."""
        if page_id not in self._page_indexes:
            raise ValueError(f"Unknown page: {page_id}")
        self._pages.setCurrentIndex(self._page_indexes[page_id])

    def _on_page_changed(self, page_index: int) -> None:
        """Keep the sidebar and page heading in sync with the current page."""
        page_id, label, title, description = self._PAGES[page_index]
        self._page_title.setText(title)
        self._page_description.setText(description)
        for button_id, button in self._navigation_buttons.items():
            button.setChecked(button_id == page_id)
        self.navigation_changed.emit(page_id)

