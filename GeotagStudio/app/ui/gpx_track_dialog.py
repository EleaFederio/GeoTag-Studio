"""Review-first GPX track matching dialog."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem,
    QVBoxLayout,
)

from app.batch_processor import BatchJob, BatchProcessor, BatchSummary, BatchWorker
from app.gpx_geotagging import GPXTrack, TrackMatch, match_photos, read_gpx
from app.photo_manager import PhotoRecord
from app.ui.map_panel import MapPanel


class GPXTrackDialog(QDialog):
    """Load a track, preview conservative matches, and write verified GPS data."""

    def __init__(self, photos: list[PhotoRecord], processor: BatchProcessor, map_panel: MapPanel, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("GPX Track Geotagging")
        self.resize(900, 620)
        self._photos = photos
        self._processor = processor
        self._map_panel = map_panel
        self._track: GPXTrack | None = None
        self._matches: tuple[TrackMatch, ...] = ()
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Import a GPX track, review every proposed position, then confirm metadata writes. Import a complete photo folder into the library first to process that folder."))
        row = QHBoxLayout()
        self._path = QLabel("No GPX file selected")
        self._path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        browse = QPushButton("Choose GPX…")
        browse.clicked.connect(self._choose_gpx)
        row.addWidget(self._path, 1)
        row.addWidget(browse)
        layout.addLayout(row)
        form = QFormLayout()
        self._timezone = QComboBox()
        self._timezone.addItem("UTC (00:00)", 0)
        for minutes in range(-12 * 60, 14 * 60 + 1, 15):
            if minutes:
                sign = "+" if minutes > 0 else "−"
                hours, remainder = divmod(abs(minutes), 60)
                self._timezone.addItem(f"UTC{sign}{hours:02d}:{remainder:02d}", minutes)
        form.addRow("Photo capture timezone", self._timezone)
        form.addRow("GPX timestamps without an offset", QLabel("Interpreted as UTC, per GPX convention"))
        self._correction = QSpinBox()
        self._correction.setRange(-86400, 86400)
        self._correction.setSuffix(" seconds")
        self._correction.setToolTip("Added to the photo capture time before matching. GPX timestamps are compared as absolute UTC instants.")
        form.addRow("Photo time correction", self._correction)
        self._gap = QSpinBox()
        self._gap.setRange(1, 86400)
        self._gap.setValue(300)
        self._gap.setSuffix(" seconds")
        form.addRow("Maximum interpolation gap", self._gap)
        layout.addLayout(form)
        self._summary = QLabel("Choose a GPX file to preview.")
        layout.addWidget(self._summary)
        self._table = QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels(("Photo", "Capture time", "Adjusted UTC", "Proposed position", "Status"))
        self._table.setAlternatingRowColors(True)
        self._table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self._table, 1)
        controls = QHBoxLayout()
        self._preview_button = QPushButton("Preview matches")
        self._preview_button.clicked.connect(self._preview)
        self._apply_button = QPushButton("Apply matched GPS…")
        self._apply_button.setEnabled(False)
        self._apply_button.clicked.connect(self._apply)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        controls.addWidget(self._preview_button)
        controls.addWidget(self._apply_button)
        controls.addStretch(1)
        controls.addWidget(close)
        layout.addLayout(controls)

    def _choose_gpx(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "Import GPX track", "", "GPX files (*.gpx);;All files (*)")
        if not filename:
            return
        try:
            # GPX 1.1 defines timestamps in UTC; explicit timezone offsets are always honored.
            self._track = read_gpx(Path(filename), assume_naive_utc=True)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Could not read GPX", str(error))
            return
        self._path.setText(filename)
        points = sum(map(len, self._track.segments))
        self._summary.setText(f"Loaded {points} points in {len(self._track.segments)} track segment(s). " + " ".join(self._track.warnings))
        self._preview()

    def _preview(self) -> None:
        if self._track is None:
            return
        self._matches = match_photos(self._photos, self._track, photo_utc_offset_minutes=int(self._timezone.currentData()), correction_seconds=self._correction.value(), maximum_gap_seconds=self._gap.value())
        self._table.setRowCount(len(self._matches))
        for row, match in enumerate(self._matches):
            photo_time = match.photo.captured_at.isoformat(sep=" ") if match.photo.captured_at else "—"
            adjusted = match.corrected_time.isoformat(sep=" ") if match.corrected_time else "—"
            position = f"{match.latitude:.6f}, {match.longitude:.6f}" if match.matched else "—"
            status = "Matched" if match.matched else match.reason
            for column, text in enumerate((match.photo.path.name, photo_time, adjusted, position, status)):
                item = QTableWidgetItem(text)
                if column == 0:
                    item.setToolTip(str(match.photo.path))
                self._table.setItem(row, column, item)
        valid = sum(match.matched for match in self._matches)
        self._summary.setText(f"Preview: {valid} matched, {len(self._matches) - valid} unmatched. Unmatched photos will not be changed.")
        self._apply_button.setEnabled(valid > 0)
        segments = [[[point.latitude, point.longitude] for point in segment] for segment in self._track.segments]
        markers = [{"name": item.photo.path.name, "latitude": item.latitude, "longitude": item.longitude} for item in self._matches if item.matched]
        self._map_panel.set_gpx_preview(segments, markers)

    def _apply(self) -> None:
        matched = [item for item in self._matches if item.matched]
        if not matched:
            return
        answer = QMessageBox.question(self, "Confirm GPX geotagging", f"Write GPS coordinates from the reviewed GPX preview to {len(matched)} matched photo(s)? Each file will be backed up and verified.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        jobs = [BatchJob(item.photo.path, {"gps_latitude": str(item.latitude), "gps_longitude": str(item.longitude), "gps_altitude": str(item.elevation) if item.elevation is not None else ""}) for item in matched]
        worker = BatchWorker(self._processor, jobs)
        worker.signals.progress.connect(lambda done, total, result: self._summary.setText(f"Writing verified GPS metadata: {done} of {total}"))
        worker.signals.completed.connect(self._finished)
        self._apply_button.setEnabled(False)
        self._preview_button.setEnabled(False)
        QThreadPool.globalInstance().start(worker)
        self._worker = worker

    def _finished(self, summary: BatchSummary) -> None:
        self._preview_button.setEnabled(True)
        for result in summary.results:
            if not result.success:
                continue
            match = next((item for item in self._matches if item.photo.path == result.job.source_path), None)
            if match is not None and match.matched:
                match.photo.latitude = match.latitude
                match.photo.longitude = match.longitude
        self._summary.setText(f"Finished: {summary.successful_files} succeeded, {summary.failed_files} failed.")
        if summary.failed_files:
            failures = "\n".join(result.job.source_path.name + ": " + result.message for result in summary.failed_results[:12])
            QMessageBox.warning(self, "Some files could not be updated", failures)
        else:
            QMessageBox.information(self, "GPX geotagging complete", f"Verified GPS metadata on {summary.successful_files} photo(s).")
