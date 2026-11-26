"""Tests for ExifTool command construction and result handling."""

from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app.services.exiftool_service import (
    ExifToolError,
    ExifToolService,
    ExifToolUnavailableError,
)


class ExifToolServiceTests(unittest.TestCase):
    """Verify ExifTool is called safely and its output is normalized."""

    def test_detects_exiftool_version(self) -> None:
        calls: list[list[str]] = []

        def runner(arguments, **kwargs):
            _ = kwargs
            calls.append(arguments)
            return subprocess.CompletedProcess(arguments, 0, stdout="13.10\n", stderr="")

        service = ExifToolService(executable="exiftool.exe", runner=runner)
        self.assertEqual(service.version(), "13.10")
        self.assertEqual(calls, [["exiftool.exe", "-ver"]])

    def test_reads_json_metadata_for_unicode_file_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "旅行 photo.jpg"
            path.touch()
            arguments_seen: list[str] = []

            def runner(arguments, **kwargs):
                _ = kwargs
                arguments_seen.extend(arguments)
                return subprocess.CompletedProcess(
                    arguments,
                    0,
                    stdout=json.dumps(
                        [
                            {
                                "SourceFile": str(path.resolve()),
                                "Make": "Nikon",
                                "Model": "Z 8",
                                "ImageWidth": 8256,
                            }
                        ]
                    ),
                    stderr="",
                )

            progress: list[tuple[int, int]] = []
            service = ExifToolService(executable="exiftool.exe", runner=runner)

            metadata = service.read_metadata(
                [path], progress_callback=lambda current, total: progress.append((current, total))
            )

            self.assertEqual(
                metadata[service._path_key(path)]["Model"],
                "Z 8",
            )
            self.assertIn("-json", arguments_seen)
            self.assertIn("-ImageWidth", arguments_seen)
            self.assertIn(str(path.resolve()), arguments_seen)
            self.assertEqual(progress, [(1, 1)])

    def test_reads_multiple_batches_and_reports_progress(self) -> None:
        paths = [Path(f"C:\\photos\\image-{index}.jpg") for index in range(101)]
        calls: list[list[str]] = []

        def runner(arguments, **kwargs):
            _ = kwargs
            calls.append(arguments)
            return subprocess.CompletedProcess(arguments, 0, stdout="[]", stderr="")

        progress: list[tuple[int, int]] = []
        service = ExifToolService(executable="exiftool.exe", runner=runner)

        service.read_metadata(
            paths, progress_callback=lambda current, total: progress.append((current, total))
        )

        self.assertEqual(len(calls), 2)
        self.assertEqual(progress, [(100, 101), (101, 101)])

    def test_writes_only_requested_tags_without_exiftool_sidecar_backup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "photo.jpg"
            path.touch()
            arguments_seen: list[str] = []

            def runner(arguments, **kwargs):
                _ = kwargs
                arguments_seen.extend(arguments)
                return subprocess.CompletedProcess(arguments, 0, stdout="", stderr="")

            service = ExifToolService(executable="exiftool.exe", runner=runner)

            service.write_tags(
                path,
                {
                    "EXIF:ImageDescription": "coast=west",
                    "IPTC:Keywords": ["sea", "cliffs"],
                },
            )

            self.assertIn("-overwrite_original", arguments_seen)
            self.assertIn("-P", arguments_seen)
            self.assertIn("-EXIF:ImageDescription=coast=west", arguments_seen)
            self.assertIn("-IPTC:Keywords=", arguments_seen)
            self.assertIn("-IPTC:Keywords+=sea", arguments_seen)
            self.assertIn("-IPTC:Keywords+=cliffs", arguments_seen)
            self.assertEqual(arguments_seen[-1], str(path.resolve()))

    def test_xmp_sidecar_write_preserves_source_and_backs_up_existing_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "photo.arw"
            source.write_bytes(b"raw sensor data")
            sidecar = Path(str(source) + ".xmp")
            sidecar.write_text("previous sidecar", encoding="utf-8")
            commands: list[list[str]] = []

            def runner(arguments, **kwargs):
                _ = kwargs
                commands.append(arguments)
                if "-json" in arguments:
                    return subprocess.CompletedProcess(
                        arguments, 0,
                        stdout=json.dumps([{"XMP-dc:Description": "Trip"}]),
                        stderr="",
                    )
                return subprocess.CompletedProcess(arguments, 0, stdout="", stderr="")

            service = ExifToolService(executable="exiftool.exe", runner=runner)
            callbacks: list[tuple[Path, Path | None]] = []
            result_path, backup = service.write_xmp_sidecar(
                source,
                {"XMP-dc:Description": "Trip"},
                backup_callback=lambda target, previous: callbacks.append((target, previous)),
            )

            self.assertEqual(result_path, sidecar)
            self.assertEqual(source.read_bytes(), b"raw sensor data")
            self.assertEqual(backup, callbacks[0][1])
            self.assertEqual(backup.read_text(encoding="utf-8"), "previous sidecar")
            self.assertIn("-XMP-dc:Description=Trip", commands[0])
            self.assertTrue(any("-json" in command for command in commands))

    def test_xmp_sidecar_is_created_from_source_when_no_sidecar_exists(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "photo.jpg"
            source.write_bytes(b"jpeg image data")
            commands: list[list[str]] = []

            def runner(arguments, **kwargs):
                _ = kwargs
                commands.append(arguments)
                if "-o" in arguments:
                    Path(arguments[arguments.index("-o") + 1]).write_text("<xmp/>", encoding="utf-8")
                    return subprocess.CompletedProcess(arguments, 0, stdout="", stderr="")
                if "-json" in arguments:
                    return subprocess.CompletedProcess(
                        arguments, 0,
                        stdout=json.dumps([{"XMP-dc:Description": "Trip"}]),
                        stderr="",
                    )
                return subprocess.CompletedProcess(arguments, 0, stdout="", stderr="")

            service = ExifToolService(executable="exiftool.exe", runner=runner)
            sidecar, backup = service.write_xmp_sidecar(
                source, {"XMP-dc:Description": "Trip"}
            )
            self.assertTrue(sidecar.is_file())
            self.assertIsNone(backup)
            self.assertEqual(source.read_bytes(), b"jpeg image data")
            self.assertIn("-tagsFromFile", commands[0])

    def test_reports_missing_exiftool(self) -> None:
        service = ExifToolService()
        with (
            patch.dict("os.environ", {"GEOTAG_STUDIO_EXIFTOOL": ""}),
            patch("app.services.exiftool_service.shutil.which", return_value=None),
            patch.object(Path, "is_file", return_value=False),
            self.assertRaises(ExifToolUnavailableError),
        ):
            service.read_metadata([Path("missing.jpg")])

    def test_rejects_non_json_exiftool_output(self) -> None:
        def runner(arguments, **kwargs):
            _ = kwargs
            return subprocess.CompletedProcess(arguments, 0, stdout="not json", stderr="")

        service = ExifToolService(executable="exiftool.exe", runner=runner)
        with self.assertRaisesRegex(ExifToolError, "invalid JSON"):
            service.read_metadata([Path("photo.jpg")])

    def test_extracts_the_first_embedded_jpeg_preview(self) -> None:
        output = io.BytesIO()
        Image.new("RGB", (20, 12), color=(60, 110, 160)).save(output, format="JPEG")
        expected_preview = output.getvalue()
        commands: list[str] = []

        def runner(arguments, **kwargs):
            _ = kwargs
            commands.extend(arguments)
            return subprocess.CompletedProcess(
                arguments, 0, stdout=expected_preview, stderr=b""
            )

        service = ExifToolService(executable="exiftool.exe", runner=runner)

        preview = service.extract_embedded_preview(Path("sony.arw"))

        self.assertEqual(preview, expected_preview)
        self.assertIn("-PreviewImage", commands)


if __name__ == "__main__":
    unittest.main()
