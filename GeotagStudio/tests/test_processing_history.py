"""Persistent edit history and recovery journal tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.batch_processor import BatchJob, BatchProcessor
from app.database import ProcessingHistory
from app.services.metadata_service import MetadataDocument, MetadataWriteResult


class _MemoryMetadataService:
    def load(self, path: Path) -> MetadataDocument:
        return MetadataDocument(path, {"image_description": "before"})

    def write(self, path, original, changes, backup_callback=None):
        values = dict(original.values)
        values.update(changes)
        return MetadataWriteResult(MetadataDocument(path, values), None, tuple(changes))

    def remove_gps(self, path, original, backup_callback=None):
        return MetadataWriteResult(original, None, ())


class _RecoveryService:
    def __init__(self) -> None:
        self.restored: list[tuple[Path, Path]] = []

    def restore(self, target: Path, backup: Path) -> MetadataDocument:
        self.restored.append((target, backup))
        return MetadataDocument(target, {})


class ProcessingHistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = ProcessingHistory(self.root / "history.sqlite3")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_batch_writes_before_after_snapshots_and_final_status(self) -> None:
        photo = self.root / "photo.jpg"
        photo.write_bytes(b"photo")
        processor = BatchProcessor(_MemoryMetadataService(), self.db)  # type: ignore[arg-type]
        summary = processor.process([BatchJob(photo, {"image_description": "after"})])
        self.assertEqual(summary.successful_files, 1)
        entry = self.db.entries()[0]
        self.assertEqual(entry["status"], "complete")
        self.assertIn('"before"', str(entry["before_json"]))
        self.assertIn('"after"', str(entry["after_json"]))
        self.assertEqual(entry["target_path"], str(photo))

    def test_interrupted_in_place_edit_restores_recorded_backup(self) -> None:
        photo = self.root / "photo.jpg"
        photo.write_bytes(b"modified")
        backup = self.root / "photo.bak"
        backup.write_bytes(b"original")
        job = BatchJob(photo, {"image_description": "new"})
        run = self.db.begin_run([job])
        self.db.mark_running(run, 0)
        self.db.save_backup(run, 0, backup)
        service = _RecoveryService()
        outcome = self.db.recover_interrupted(service)  # type: ignore[arg-type]
        self.assertEqual(service.restored, [(photo, backup)])
        self.assertEqual(outcome, ["Restored: photo.jpg"])
        self.assertEqual(self.db.interrupted_entries(), [])

    def test_interrupted_sidecar_without_previous_file_is_removed(self) -> None:
        photo = self.root / "photo.jpg"
        photo.write_bytes(b"original")
        sidecar = self.root / "photo.jpg.xmp"
        sidecar.write_text("<xmp/>", encoding="utf-8")
        job = BatchJob(photo, {"image_description": "new"})
        run = self.db.begin_run([job])
        self.db.mark_running(run, 0)
        self.db.record_sidecar(run, 0, sidecar, None)
        outcome = self.db.recover_interrupted(_RecoveryService())  # type: ignore[arg-type]
        self.assertFalse(sidecar.exists())
        self.assertIn("Recovered sidecar", outcome[0])
        self.assertEqual(photo.read_bytes(), b"original")


if __name__ == "__main__":
    unittest.main()
