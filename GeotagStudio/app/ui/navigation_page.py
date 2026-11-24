"""Reusable empty-state page for the initial application shell."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout, QWidget


class NavigationPage(QWidget):
    """Present a consistent call to action for an unpopulated workspace page."""

    action_requested = Signal()

    def __init__(
        self,
        title: str,
        description: str,
        action_text: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        card = QFrame()
        card.setObjectName("emptyStateCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(40, 40, 40, 40)
        card_layout.setSpacing(14)

        marker = QLabel("YOUR WORKSPACE")
        marker.setObjectName("eyebrow")
        heading = QLabel(title)
        heading.setObjectName("emptyStateTitle")
        heading.setWordWrap(True)
        message = QLabel(description)
        message.setObjectName("emptyStateDescription")
        message.setWordWrap(True)
        action = QPushButton(action_text)
        action.setObjectName("primaryButton")
        action.setFixedWidth(176)
        action.clicked.connect(self.action_requested.emit)

        card_layout.addWidget(marker)
        card_layout.addWidget(heading)
        card_layout.addWidget(message)
        card_layout.addSpacing(5)
        card_layout.addWidget(action)
        card_layout.addStretch(1)

        layout.addWidget(card, 1)
