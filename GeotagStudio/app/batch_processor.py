"""Cancellable, per-file batch metadata operations with explicit outcomes."""

from __future__ import annotations

import logging
import os
import shutil
import threading
import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping

from PySide6.QtCore import QObject, QRunnable, Signal

from app.services.metadata_service import (
    METADATA_FIELDS,
    MetadataDocument,
    MetadataError,
    MetadataService,
    MetadataWriteResult,
)
from app.date_time_editor import DateTimeCorrection
from app.database import ProcessingHistory

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class BatchJob:
    """One photo's batch operation and optional exported destination."""

    source_path: Path
    changes: Mapping[str, str] = field(default_factory=dict)
    remove_gps: bool = False
    copy_metadata_from: Path | None = None
    output_path: Path | None = None
    date_time_correction: DateTimeCorrection | None = None

    @property
    def target_path(self) -> Path:
        return self.output_path or self.source_path


@dataclass(frozen=True, slots=True)
class BatchFileResult:
    job: BatchJob
    success: bool
    message: str = ""
    write_result: MetadataWriteResult | None = None
    sidecar_path: Path | None = None
    sidecar_metadata: Mapping[str, str] | None = None
    sidecar_backup_path: Path | None = None
    sidecar_modified_fields: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class BatchSummary:
    total_files: int
    results: tuple[BatchFileResult, ...]
    pending_jobs: tuple[BatchJob, ...]
    cancelled: bool

    @property
    def completed_files(self) -> int:
        return len(self.results)

    @property
    def successful_files(self) -> int:
        return sum(result.success for result in self.results)

    @property
    def failed_results(self) -> tuple[BatchFileResult, ...]:
        return tuple(result for result in self.results if not result.success)

    @property
    def failed_files(self) -> int:
        return len(self.failed_results)


class BatchProcessor:
    """Run batch edits through MetadataService, one independently verified file at a time."""

    def __init__(
        self, metadata_service: MetadataService, history: ProcessingHistory | None = None
    ) -> None:
        self.metadata_service = metadata_service
        self.history = history
        self._owned_outputs: set[str] = set()

    def owns_output(self, path: Path) -> bool:
        """Return whether this processor created this output in its current session."""
        return str(path.resolve()).casefold() in self._owned_outputs

    def process(
        self,
        jobs: list[BatchJob],
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[int, int, BatchFileResult], None] | None = None,
    ) -> BatchSummary:
        """Process jobs in order; cancellation is observed between files."""
        cancel_event = cancel_event or threading.Event()
        results: list[BatchFileResult] = []
        copy_cache: dict[str, MetadataDocument] = {}
        run_id = self.history.begin_run(jobs) if self.history is not None else None
        for index, job in enumerate(jobs):
            if cancel_event.is_set():
                summary = BatchSummary(len(jobs), tuple(results), tuple(jobs[index:]), True)
                if self.history is not None and run_id is not None:
                    self.history.finish_run(run_id, cancelled=True)
                return summary
            if self.history is not None and run_id is not None:
                self.history.mark_running(run_id, index)
            try:
                result = self._process_one(
                    job, copy_cache,
                    (run_id, index) if run_id is not None else None,
                )
            except Exception as error:
                logger.exception("Batch operation failed for %s", job.source_path)
                result = BatchFileResult(job, False, str(error))
            if self.history is not None and run_id is not None:
                after = (
                    result.write_result.document.values
                    if result.success and result.write_result is not None
                    else result.sidecar_metadata
                )
                try:
                    self.history.finish_job(
                        run_id, index, "complete" if result.success else "failed",
                        result.message, after,
                    )
                except Exception:
                    logger.exception("Could not record batch outcome for %s", job.source_path)
            results.append(result)
            if progress_callback is not None:
                progress_callback(len(results), len(jobs), result)
        summary = BatchSummary(len(jobs), tuple(results), (), cancel_event.is_set())
        if self.history is not None and run_id is not None:
            try:
                self.history.finish_run(run_id, cancelled=summary.cancelled)
            except Exception:
                logger.exception("Could not finalize batch history run %s", run_id)
        return summary

    def _process_one(
        self, job: BatchJob, copy_cache: dict[str, MetadataDocument],
        history_context: tuple[str, int] | None = None,
    ) -> BatchFileResult:
        source = job.source_path
        target = job.target_path
        if not source.is_file():
            raise FileNotFoundError(f"Source photo does not exist: {source}")
        if job.output_path is not None:
            if source.resolve() == target.resolve():
                raise ValueError("Output photo must be different from its source.")
            target.parent.mkdir(parents=True, exist_ok=True)
            target_key = str(target.resolve()).casefold()
            if target.exists() and target_key not in self._owned_outputs:
                raise FileExistsError(f"Output file already exists: {target}")
            # Recopy on retry so a failed earlier attempt starts from the original.
            temporary = target.with_name(f".{target.name}.geotag-part")
            try:
                shutil.copy2(source, temporary)
                if _sha256(source) != _sha256(temporary):
                    raise OSError("Copied output failed byte-for-byte verification.")
                os.replace(temporary, target)
                self._owned_outputs.add(target_key)
            finally:
                temporary.unlink(missing_ok=True)

        if job.copy_metadata_from is not None:
            copy_key = str(job.copy_metadata_from.resolve()).casefold()
            source_metadata = copy_cache.get(copy_key)
            if source_metadata is None:
                source_metadata = self.metadata_service.load(job.copy_metadata_from)
                copy_cache[copy_key] = source_metadata
            changes = {
                item.key: source_metadata.values.get(item.key, "")
                for item in METADATA_FIELDS
            }
        else:
            changes = dict(job.changes)

        if not job.remove_gps and not changes and job.date_time_correction is None:
            if job.output_path is None:
                return BatchFileResult(job, True, "No metadata changes requested.")
            return BatchFileResult(
                job, True, f"Copied to {target}", None
            )

        original = self.metadata_service.load(target)
        if self.history is not None and history_context is not None:
            self.history.save_before(*history_context, original.values)

        def record_backup(backup_path: Path) -> None:
            if self.history is not None and history_context is not None:
                self.history.save_backup(*history_context, backup_path)

        if job.date_time_correction is not None:
            changes.update(job.date_time_correction.corrected_values(original))
        if job.remove_gps:
            write_result = (
                self.metadata_service.remove_gps(target, original)
                if history_context is None
                else self.metadata_service.remove_gps(
                    target, original, backup_callback=record_backup
                )
            )
        else:
            try:
                write_result = (
                    self.metadata_service.write(target, original, changes)
                    if history_context is None
                    else self.metadata_service.write(
                        target, original, changes, backup_callback=record_backup
                    )
                )
            except MetadataError as error:
                # Direct writes are rolled back by MetadataService before sidecar fallback.
                if "original file was restored" not in str(error):
                    raise
                sidecar_writer = getattr(self.metadata_service, "write_xmp_sidecar", None)
                if sidecar_writer is None:
                    raise
                if history_context is None:
                    sidecar_path, sidecar_backup = sidecar_writer(target, original, changes)
                else:
                    def record_sidecar(sidecar: Path, backup: Path | None) -> None:
                        self.history.record_sidecar(
                            history_context[0], history_context[1], sidecar, backup
                        )
                    sidecar_path, sidecar_backup = sidecar_writer(
                        target, original, changes, backup_callback=record_sidecar
                    )
                sidecar_values = dict(original.values)
                sidecar_values.update(changes)
                sidecar_modified_fields = tuple(
                    key for key, value in sidecar_values.items()
                    if original.values.get(key, "") != value
                )
                return BatchFileResult(
                    job, True,
                    f"Direct metadata write was unavailable; saved verified XMP sidecar {sidecar_path}",
                    None, sidecar_path, sidecar_values, sidecar_backup,
                    sidecar_modified_fields,
                )
        changed = len(write_result.modified_fields)
        destination_note = f"Exported to {target}" if job.output_path is not None else ""
        message = f"Verified {changed} changed field(s)"
        if destination_note:
            message += f"; {destination_note}"
        return BatchFileResult(job, True, message, write_result)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_output_path_map(source_paths: list[Path], output_root: Path) -> dict[Path, Path]:
    """Map photos into an output tree while retaining source-relative folders."""
    if not source_paths:
        return {}
    parents = [str(path.resolve().parent) for path in source_paths]
    try:
        common = Path(os.path.commonpath(parents))
        if all(Path(parent) == common for parent in parents):
            common = common.parent
        relative_paths = [path.resolve().relative_to(common) for path in source_paths]
    except (ValueError, OSError):
        relative_paths = [
            Path((path.drive.rstrip(":\\") or "volume") ) / path.parent.name / path.name
            for path in source_paths
        ]
    result: dict[Path, Path] = {}
    claimed: set[str] = set()
    for source, relative in zip(source_paths, relative_paths):
        candidate = output_root / relative
        original_candidate = candidate
        counter = 2
        while str(candidate.resolve()).casefold() in claimed or candidate.exists():
            candidate = original_candidate.with_name(
                f"{original_candidate.stem}_{counter}{original_candidate.suffix}"
            )
            counter += 1
        claimed.add(str(candidate.resolve()).casefold())
        result[source] = candidate
    return result


class BatchWorkerSignals(QObject):
    progress = Signal(int, int, object)
    completed = Signal(object)


class BatchWorker(QRunnable):
    """Qt worker wrapper; cancellation never interrupts an in-progress file write."""

    def __init__(self, processor: BatchProcessor, jobs: list[BatchJob]) -> None:
        super().__init__()
        self.processor = processor
        self.jobs = list(jobs)
        self.signals = BatchWorkerSignals()
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        """Stop before the next file; the active file finishes or is rolled back."""
        self._cancel_event.set()

    def run(self) -> None:
        summary = self.processor.process(
            self.jobs,
            self._cancel_event,
            lambda done, total, result: self.signals.progress.emit(done, total, result),
        )
        self.signals.completed.emit(summary)
