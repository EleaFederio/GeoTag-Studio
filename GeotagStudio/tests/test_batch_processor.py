"""Tests for cancellable batch metadata processing and output copies."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from PySide6.QtCore import QThreadPool

from app.batch_processor import BatchJob, BatchProcessor, BatchWorker, build_output_path_map
from app.date_time_editor import DateTimeCorrection
from app.services.metadata_service import MetadataDocument, MetadataError, MetadataWriteResult


class _MemoryMetadataService:
    def __init__(self) -> None:
        self.writes: list[tuple[Path, dict[str, str]]] = []
        self.fail_once: set[Path] = set()
        self.load_values: dict[Path, dict[str, str]] = {}
        self.write_threads: list[int] = []

    def load(self, path: Path) -> MetadataDocument:
        if not path.is_file():
            raise FileNotFoundError(path)
        return MetadataDocument(
            path,
            self.load_values.get(
                path,
                {
                    "image_description": "old",
                    "gps_latitude": "",
                    "datetime_original": "2024-01-01 10:00:00",
                    "create_date": "2024-01-01 10:01:00",
                    "modify_date": "2024-01-01 10:02:00",
                },
            ),
        )

    def write(self, path: Path, original: MetadataDocument, changes, backup_callback=None):
        if path in self.fail_once:
            self.fail_once.remove(path)
            raise RuntimeError("simulated write failure")
        normalized = dict(changes)
        self.writes.append((path, normalized))
        self.write_threads.append(threading.get_ident())
        values = dict(original.values)
        values.update(normalized)
        return MetadataWriteResult(
            MetadataDocument(path, values), None, tuple(normalized)
        )

    def remove_gps(self, path: Path, original: MetadataDocument, backup_callback=None):
        self.writes.append((path, {"remove_gps": "true"}))
        return MetadataWriteResult(original, None, ("gps_latitude",))


class _SidecarFallbackService(_MemoryMetadataService):
    def write(self, path, original, changes, backup_callback=None):
        raise MetadataError("Metadata write failed; the original file was restored. Details: unsupported writer.")

    def write_xmp_sidecar(self, path, original, changes):
        sidecar = path.with_name(path.name + ".xmp")
        sidecar.write_text("<xmp/>" + str(changes), encoding="utf-8")
        return sidecar, None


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

    def test_different_gps_locations_are_kept_per_job(self) -> None:
        jobs = [
            BatchJob(self.paths[0], {"gps_latitude": "12.5", "gps_longitude": "45.25"}),
            BatchJob(self.paths[1], {"gps_latitude": "-33.9", "gps_longitude": "151.2"}),
        ]

        summary = self.processor.process(jobs)

        self.assertEqual(summary.successful_files, 2)
        self.assertEqual(self.service.writes[0][1]["gps_latitude"], "12.5")
        self.assertEqual(self.service.writes[1][1]["gps_latitude"], "-33.9")

    def test_date_correction_and_metadata_copy_use_existing_fields(self) -> None:
        correction = DateTimeCorrection(hours=8)
        date_job = BatchJob(self.paths[0], date_time_correction=correction)
        self.service.load_values[self.paths[1]] = {
            "image_description": "copied description",
            "gps_latitude": "1.5",
            "datetime_original": "2024-01-01 00:00:00",
            "create_date": "2024-01-01 00:01:00",
            "modify_date": "2024-01-01 00:02:00",
        }
        copy_job = BatchJob(self.paths[2], copy_metadata_from=self.paths[1])

        summary = self.processor.process([date_job, copy_job])

        self.assertEqual(summary.successful_files, 2)
        self.assertEqual(
            self.service.writes[0][1]["datetime_original"], "2024-01-01 18:00:00"
        )
        self.assertEqual(
            self.service.writes[1][1]["image_description"], "copied description"
        )
        self.assertEqual(self.service.writes[1][1]["gps_latitude"], "1.5")

    def test_gps_removal_routes_through_metadata_service(self) -> None:
        summary = self.processor.process([BatchJob(self.paths[0], remove_gps=True)])

        self.assertEqual(summary.successful_files, 1)
        self.assertEqual(self.service.writes[0][1], {"remove_gps": "true"})

    def test_qrunnable_executes_file_work_off_the_calling_thread(self) -> None:
        main_thread = threading.get_ident()
        worker = BatchWorker(
            self.processor,
            [BatchJob(self.paths[0], {"copyright": "Studio"})],
        )

        QThreadPool.globalInstance().start(worker)
        self.assertTrue(QThreadPool.globalInstance().waitForDone(5000))

        self.assertEqual(len(self.service.write_threads), 1)
        self.assertNotEqual(self.service.write_threads[0], main_thread)

    def test_output_mapping_preserves_folders_and_disambiguates_collisions(self) -> None:
        first = self.root / "session" / "left" / "same.jpg"
        second = self.root / "session" / "right" / "same.jpg"
        first.parent.mkdir(parents=True)
        second.parent.mkdir(parents=True)
        first.write_bytes(b"a")
        second.write_bytes(b"b")
        output = self.root / "export"
        paths = build_output_path_map([first, second], output)
        self.assertEqual(paths[first].relative_to(output), Path("left") / "same.jpg")
        self.assertEqual(paths[second].relative_to(output), Path("right") / "same.jpg")
        self.assertNotEqual(paths[first], paths[second])

    def test_output_mapping_avoids_existing_destination(self) -> None:
        output = self.root / "existing-output"
        expected = output / self.root.name / self.paths[0].name
        expected.parent.mkdir(parents=True)
        expected.write_bytes(b"keep")
        mapping = build_output_path_map([self.paths[0]], output)
        self.assertNotEqual(mapping[self.paths[0]], expected)
        self.assertEqual(expected.read_bytes(), b"keep")

    def test_direct_write_failure_falls_back_to_sidecar_without_changing_source(self) -> None:
        processor = BatchProcessor(_SidecarFallbackService())  # type: ignore[arg-type]
        summary = processor.process([BatchJob(self.paths[0], {"image_description": "Trip"})])
        self.assertEqual(summary.successful_files, 1)
        self.assertEqual(self.paths[0].read_bytes(), b"original photo bytes")
        self.assertTrue(summary.results[0].sidecar_path.is_file())
        self.assertIn("sidecar", summary.results[0].message.casefold())


if __name__ == "__main__":
    unittest.main()
