"""Tests for cancellable batch metadata processing and output copies."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from app.batch_processor import BatchJob, BatchProcessor
from app.services.metadata_service import MetadataDocument, MetadataWriteResult


class _MemoryMetadataService:
    def __init__(self) -> None:
        self.writes: list[tuple[Path, dict[str, str]]] = []
        self.fail_once: set[Path] = set()

    def load(self, path: Path) -> MetadataDocument:
        if not path.is_file():
            raise FileNotFoundError(path)
        return MetadataDocument(path, {"image_description": "old", "gps_latitude": ""})

    def write(self, path: Path, original: MetadataDocument, changes):
        if path in self.fail_once:
            self.fail_once.remove(path)
            raise RuntimeError("simulated write failure")
        normalized = dict(changes)
        self.writes.append((path, normalized))
        values = dict(original.values)
        values.update(normalized)
        return MetadataWriteResult(
            MetadataDocument(path, values), None, tuple(normalized)
        )

    def remove_gps(self, path: Path, original: MetadataDocument):
        self.writes.append((path, {"remove_gps": "true"}))
        return MetadataWriteResult(original, None, ("gps_latitude",))


class BatchProcessorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.paths = [self.root / f"photo-{index}.jpg" for index in range(3)]
        for path in self.paths:
            path.write_bytes(b"original photo bytes")
        self.service = _MemoryMetadataService()
        self.processor = BatchProcessor(self.service)  # type: ignore[arg-type]

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_cancel_reports_finished_file_and_all_unstarted_files(self) -> None:
        jobs = [BatchJob(path, {"image_description": "changed"}) for path in self.paths]
        cancel = threading.Event()

        def on_progress(done: int, _total: int, _result: object) -> None:
            if done == 1:
                cancel.set()

        summary = self.processor.process(jobs, cancel, on_progress)

        self.assertTrue(summary.cancelled)
        self.assertEqual(summary.completed_files, 1)
        self.assertEqual(summary.successful_files, 1)
        self.assertEqual(summary.failed_files, 0)
        self.assertEqual(summary.pending_jobs, tuple(jobs[1:]))

    def test_failed_file_is_reported_and_can_be_retried(self) -> None:
        self.service.fail_once.add(self.paths[1])
        jobs = [BatchJob(path, {"copyright": "Studio"}) for path in self.paths]

        first = self.processor.process(jobs)
        self.assertEqual(first.completed_files, 3)
        self.assertEqual(first.failed_files, 1)
        self.assertEqual(first.failed_results[0].job.source_path, self.paths[1])

        retried = self.processor.process([first.failed_results[0].job])
        self.assertEqual(retried.successful_files, 1)
        self.assertEqual(retried.failed_files, 0)

    def test_output_mode_copies_source_then_applies_metadata_to_copy(self) -> None:
        destination = self.root / "output" / "photo-copy.jpg"
        job = BatchJob(
            self.paths[0],
            {"image_description": "exported description"},
            output_path=destination,
        )

        summary = self.processor.process([job])

        self.assertEqual(summary.successful_files, 1)
        self.assertEqual(self.paths[0].read_bytes(), b"original photo bytes")
        self.assertEqual(destination.read_bytes(), b"original photo bytes")
        self.assertEqual(self.service.writes[0][0], destination)
        self.assertEqual(
            self.service.writes[0][1]["image_description"], "exported description"
        )

    def test_existing_output_is_not_overwritten_by_a_new_batch(self) -> None:
        destination = self.root / "output" / "existing.jpg"
        destination.parent.mkdir()
        destination.write_bytes(b"keep existing data")

        summary = self.processor.process(
            [BatchJob(self.paths[0], {"copyright": "Studio"}, output_path=destination)]
        )

        self.assertEqual(summary.failed_files, 1)
        self.assertEqual(destination.read_bytes(), b"keep existing data")


if __name__ == "__main__":
    unittest.main()
