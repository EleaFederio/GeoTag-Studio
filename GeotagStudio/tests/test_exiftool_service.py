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
