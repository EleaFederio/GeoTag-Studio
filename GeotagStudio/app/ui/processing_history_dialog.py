"""View processing history and compare recorded metadata snapshots."""

from __future__ import annotations

import json

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)


class ProcessingHistoryDialog(QDialog):
    restore_requested = Signal(object)

    def __init__(self, entries: list[dict[str, object]], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Processing History and Metadata Comparison")
        self.resize(980, 650)
        self._entries = entries
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Completed, failed, cancelled, and recovered file operations are recorded here."))
        self._table = QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels(("Status", "Source", "Target", "Operation", "Started"))
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.itemSelectionChanged.connect(self._show_details)
        layout.addWidget(self._table, 1)
        self._details = QPlainTextEdit()
        self._details.setReadOnly(True)
        self._details.setPlaceholderText("Select a history row to compare the recorded original and modified metadata.")
        layout.addWidget(self._details)
        buttons = QHBoxLayout()
        self._restore = QPushButton("Restore recorded backup…")
        self._restore.setEnabled(False)
        self._restore.clicked.connect(self._restore_selected)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        buttons.addWidget(self._restore)
        buttons.addStretch(1)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        for row, entry in enumerate(entries):
            self._table.insertRow(row)
            values = (
                str(entry.get("status", "")),
                str(entry.get("source_path", "")),
                str(entry.get("target_path", "")),
                str(entry.get("operation", "")),
                str(entry.get("started_at", "")),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column in (1, 2):
                    item.setToolTip(value)
                self._table.setItem(row, column, item)
        self._table.setColumnWidth(0, 110)
        self._table.setColumnWidth(1, 230)
        self._table.setColumnWidth(2, 230)

    def _selected_entry(self) -> dict[str, object] | None:
        row = self._table.currentRow()
        return self._entries[row] if 0 <= row < len(self._entries) else None

    def _show_details(self) -> None:
        entry = self._selected_entry()
        if entry is None:
            self._details.clear()
            self._restore.setEnabled(False)
            return
        try:
            before = json.loads(str(entry.get("before_json") or "{}"))
            after = json.loads(str(entry.get("after_json") or "{}"))
        except json.JSONDecodeError:
            before, after = {}, {}
        keys = sorted(set(before) | set(after))
        comparison = [
            f"{key}: {before.get(key, '(not recorded)')}  →  {after.get(key, '(not recorded)')}"
            for key in keys if before.get(key) != after.get(key)
        ]
        self._details.setPlainText(
            f"Result: {entry.get('status')} · {entry.get('message', '')}\n"
            f"Backup: {entry.get('backup_path') or '(none recorded)'}\n\n"
            "Original → modified metadata:\n" + ("\n".join(comparison) or "No metadata difference recorded.")
        )
        backup = str(entry.get("backup_path") or "")
        self._restore.setEnabled(bool(backup) or str(entry.get("target_path", "")).casefold().endswith(".xmp"))

    def _restore_selected(self) -> None:
        entry = self._selected_entry()
        if entry is None or not entry.get("backup_path"):
            return
        answer = QMessageBox.question(
            self, "Restore backup?",
            "Restore the selected file from its recorded pre-write backup? Current file bytes will be replaced.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.restore_requested.emit(entry)
