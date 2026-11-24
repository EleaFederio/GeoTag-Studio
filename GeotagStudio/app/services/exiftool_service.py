"""Safe subprocess adapter for ExifTool metadata and embedded previews."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

logger = logging.getLogger(__name__)

METADATA_TAGS = (
    "ImageWidth",
    "ImageHeight",
    "ExifImageWidth",
    "ExifImageHeight",
    "SourceImageWidth",
    "SourceImageHeight",
    "RawImageWidth",
    "RawImageHeight",
    "Make",
    "Model",
    "BodySerialNumber",
    "SerialNumber",
    "LensMake",
    "LensModel",
    "Lens",
    "FNumber",
    "ExposureTime",
    "ExposureCompensation",
    "ISO",
    "FocalLength",
    "Flash",
    "DateTimeOriginal",
    "CreateDate",
    "ModifyDate",
    "OffsetTimeOriginal",
    "OffsetTimeDigitized",
    "OffsetTime",
    "Artist",
    "Software",
    "GPSLatitude",
    "GPSLatitudeRef",
    "GPSLongitude",
    "GPSLongitudeRef",
    "GPSAltitude",
    "GPSAltitudeRef",
    "GPSImgDirection",
    "GPSImgDirectionRef",
    "GPSDateStamp",
    "GPSTimeStamp",
    "ImageDescription",
    "Copyright",
    "IPTC:Keywords",
    "XMP-dc:Subject",
)

ProgressCallback = Callable[[int, int], None]
TagValue = str | Sequence[str]


class ExifToolError(RuntimeError):
    """Raised when an installed ExifTool cannot read the requested metadata."""


class ExifToolUnavailableError(ExifToolError):
    """Raised when no ExifTool executable is configured or discoverable."""


class ExifToolService:
    """Read, write, and extract photo metadata using bounded ExifTool calls."""

    def __init__(
        self,
        executable: str | Path | None = None,
        timeout_seconds: float = 60,
        runner: Callable[..., Any] | None = None,
    ) -> None:
        self._configured_executable = str(executable) if executable is not None else None
        self._timeout_seconds = timeout_seconds
        self._runner = runner or subprocess.run

    @property
    def executable(self) -> str:
        """Resolve an explicit, environment, PATH, or project-local executable."""
        if self._configured_executable:
            return self._configured_executable

        configured = os.environ.get("GEOTAG_STUDIO_EXIFTOOL")
        if configured and Path(configured).is_file():
            return configured
        for command in ("exiftool.exe", "exiftool"):
            discovered = shutil.which(command)
            if discovered:
                return discovered

        project_tools = Path(__file__).resolve().parents[2] / "tools"
        bundled_executable = project_tools / "exiftool.exe"
        if bundled_executable.is_file():
            return str(bundled_executable)
        raise ExifToolUnavailableError(
            "ExifTool was not found. Set GEOTAG_STUDIO_EXIFTOOL, add it to PATH, "
            "or install exiftool.exe in the project's tools folder."
        )

    def read_metadata(
        self,
        paths: Sequence[Path],
        progress_callback: ProgressCallback | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Read selected EXIF tags from photos in bounded ExifTool invocations."""
        if not paths:
            return {}

        executable = self.executable
        result_by_path: dict[str, dict[str, Any]] = {}
        batch_size = 100
        for offset in range(0, len(paths), batch_size):
            batch = paths[offset : offset + batch_size]
            arguments = [
                executable,
                "-json",
                "-n",
                "-charset",
                "filename=UTF8",
                *[f"-{tag}" for tag in METADATA_TAGS],
                *[str(path.resolve()) for path in batch],
            ]
            result = self._run_text(arguments)
            if result.returncode != 0:
                message = result.stderr.strip() or "ExifTool returned an error."
                raise ExifToolError(message)
            try:
                entries = json.loads(result.stdout)
            except json.JSONDecodeError as error:
                raise ExifToolError(
                    f"ExifTool returned invalid JSON: {error}"
                ) from error
            if not isinstance(entries, list):
                raise ExifToolError("ExifTool returned an unexpected metadata format.")
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                source_file = entry.get("SourceFile")
                if not isinstance(source_file, str):
                    logger.warning("ExifTool returned a record without SourceFile")
                    continue
                result_by_path[self._path_key(Path(source_file))] = entry

            if result.stderr.strip():
                logger.warning("ExifTool reported: %s", result.stderr.strip())
            completed = min(offset + len(batch), len(paths))
            if progress_callback is not None:
                progress_callback(completed, len(paths))
        return result_by_path

    def extract_embedded_preview(self, path: Path) -> bytes | None:
        """Extract the first usable JPEG preview embedded in a raw photo."""
        executable = self.executable
        for tag in ("PreviewImage", "JpgFromRaw", "ThumbnailImage"):
            arguments = [executable, "-b", f"-{tag}", str(path.resolve())]
            try:
                result = self._run_binary(arguments)
            except ExifToolError as error:
                logger.warning("ExifTool could not extract a preview from %s: %s", path, error)
                return None
            data = result.stdout
            if result.returncode == 0 and data.startswith(b"\xff\xd8"):
                return data
        return None

    def write_tags(self, path: Path, updates: Mapping[str, TagValue]) -> None:
        """Write only the requested tags, replacing list-valued tags as a whole."""
        if not updates:
            return
        arguments = [
            self.executable,
            "-overwrite_original",
            "-P",
            "-n",
            "-charset",
            "filename=UTF8",
        ]
        for tag, value in updates.items():
            if isinstance(value, str):
                arguments.append(f"-{tag}={value}")
                continue
            arguments.append(f"-{tag}=")
            arguments.extend(f"-{tag}+={item}" for item in value)
        arguments.append(str(path.resolve()))
        result = self._run_text(arguments)
        if result.returncode != 0:
            message = result.stderr.strip() or "ExifTool could not write metadata."
            raise ExifToolError(message)
        if result.stderr.strip():
            logger.warning(
                "ExifTool reported while writing metadata: %s", result.stderr.strip()
            )

    def _run_text(self, arguments: list[str]) -> subprocess.CompletedProcess[str]:
        try:
            return self._runner(
                arguments,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout_seconds,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as error:
            raise ExifToolError(
                f"ExifTool timed out after {self._timeout_seconds:g} seconds."
            ) from error
        except OSError as error:
            raise ExifToolError(f"Could not run ExifTool: {error}") from error

    def _run_binary(self, arguments: list[str]) -> subprocess.CompletedProcess[bytes]:
        try:
            return self._runner(
                arguments,
                capture_output=True,
                timeout=self._timeout_seconds,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as error:
            raise ExifToolError(
                f"ExifTool preview extraction timed out after "
                f"{self._timeout_seconds:g} seconds."
            ) from error
        except OSError as error:
            raise ExifToolError(f"Could not run ExifTool: {error}") from error

    @staticmethod
    def _path_key(path: Path) -> str:
        return str(path.resolve()).casefold()
