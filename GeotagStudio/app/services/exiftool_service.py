"""Safe subprocess adapter for ExifTool metadata and embedded previews."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from app.runtime_paths import resource_path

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

        bundled_executable = resource_path("tools/exiftool.exe")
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

    def version(self) -> str:
        """Return the installed ExifTool version string."""
        result = self._run_text([self.executable, "-ver"])
        if result.returncode != 0:
            raise ExifToolError(result.stderr.strip() or "ExifTool version check failed.")
        version = result.stdout.strip()
        if not version:
            raise ExifToolError("ExifTool returned an empty version string.")
        return version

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

    def copy_metadata(self, source: Path, destination: Path) -> None:
        """Copy writable EXIF/IPTC/XMP metadata to a rendered derivative.

        Pixel dimensions are discovered from the destination image. Orientation
        is reset because the renderer applies the source orientation to pixels.
        """
        if not source.is_file() or not destination.is_file():
            raise ExifToolError("Source and destination images must both exist.")
        arguments = [
            self.executable,
            "-overwrite_original",
            "-P",
            "-TagsFromFile",
            str(source.resolve()),
            "-all:all",
            "-unsafe",
            "-Orientation#=1",
            str(destination.resolve()),
        ]
        result = self._run_text(arguments)
        if result.returncode != 0:
            raise ExifToolError(
                result.stderr.strip() or "ExifTool could not preserve source metadata."
            )
        if result.stderr.strip():
            logger.warning("ExifTool reported while copying metadata: %s", result.stderr.strip())

    def write_xmp_sidecar(
        self, source: Path, updates: Mapping[str, TagValue],
        backup_callback: Callable[[Path, Path | None], None] | None = None,
    ) -> tuple[Path, Path | None]:
        """Write an XMP sidecar while leaving the source image bytes untouched."""
        sidecar = source.with_name(source.name + ".xmp")
        temporary = sidecar.with_name(f".{sidecar.stem}.{uuid.uuid4().hex}.tmp.xmp")
        backup: Path | None = None
        try:
            if sidecar.is_file():
                import shutil

                shutil.copy2(sidecar, temporary)
            else:
                arguments = [
                    self.executable,
                    "-tagsFromFile",
                    str(source.resolve()),
                    "-o",
                    str(temporary.resolve()),
                    "-XMP:all",
                ]
                result = self._run_text(arguments)
                if result.returncode != 0:
                    raise ExifToolError(result.stderr.strip() or "ExifTool could not create the XMP sidecar.")
            self.write_tags(temporary, updates)
            if not temporary.is_file() or temporary.stat().st_size == 0:
                raise ExifToolError("ExifTool did not create a non-empty XMP sidecar.")
            verify_arguments = [
                self.executable, "-json", "-G1", "-a", "-n",
                *[f"-{tag}" for tag in updates], str(temporary.resolve()),
            ]
            verified = self._run_text(verify_arguments)
            if verified.returncode != 0:
                raise ExifToolError(verified.stderr.strip() or "ExifTool could not verify the XMP sidecar.")
            try:
                records = json.loads(verified.stdout)
            except json.JSONDecodeError as error:
                raise ExifToolError(f"ExifTool returned invalid sidecar verification data: {error}") from error
            if not isinstance(records, list) or not records or not isinstance(records[0], dict):
                raise ExifToolError("ExifTool returned no sidecar metadata for verification.")
            record = records[0]
            for tag, expected in updates.items():
                actual = next(
                    (value for key, value in record.items() if key == tag or key.endswith(":" + tag.split(":", 1)[-1])),
                    None,
                )
                expected_values = expected if isinstance(expected, (list, tuple)) else [expected]
                actual_values = actual if isinstance(actual, list) else [actual]
                if actual is None or sorted(map(str, expected_values)) != sorted(map(str, actual_values)):
                    raise ExifToolError(f"ExifTool did not verify sidecar tag {tag}.")
            if sidecar.exists():
                from datetime import datetime, timezone
                import shutil

                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
                backup = sidecar.with_name(f"{sidecar.name}.{stamp}.bak")
                shutil.copy2(sidecar, backup)
            if backup_callback is not None:
                backup_callback(sidecar, backup)
            os.replace(temporary, sidecar)
        finally:
            temporary.unlink(missing_ok=True)
        return sidecar, backup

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
