"""Photo-library records, ExifTool integration and import validation."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from PIL import ExifTags, Image

from app.photo_formats import RAW_EXTENSIONS, SUPPORTED_EXTENSIONS
from app.services.exiftool_service import (
    ExifToolError,
    ExifToolService,
    ExifToolUnavailableError,
)
from app.services.thumbnail_service import ThumbnailService

logger = logging.getLogger(__name__)

GPS_TAGS = ExifTags.GPSTAGS
IMAGE_TAGS = ExifTags.TAGS
EXIF_IFD = getattr(ExifTags, "IFD", None)
ProgressCallback = Callable[[int, int], None]


def _as_float(value: Any) -> float | None:
    """Convert an EXIF rational or numeric value to a finite float."""
    try:
        converted = float(value)
    except (TypeError, ValueError, ZeroDivisionError, OverflowError):
        return None
    return converted if converted == converted and abs(converted) != float("inf") else None


def _reference_text(reference: object) -> str:
    """Normalize an EXIF direction reference stored as text or bytes."""
    if isinstance(reference, bytes):
        return reference.decode("ascii", errors="ignore").strip().upper()
    return str(reference).strip().upper()


def _coordinate(values: object, reference: object) -> float | None:
    """Convert an EXIF degrees/minutes/seconds coordinate to signed decimal."""
    if not isinstance(values, (tuple, list)) or len(values) != 3:
        return None
    parts = [_as_float(value) for value in values]
    if any(part is None for part in parts):
        return None
    degrees, minutes, seconds = parts
    if degrees is None or minutes is None or seconds is None:
        return None
    if not (0 <= minutes < 60 and 0 <= seconds < 60 and 0 <= degrees <= 180):
        return None
    coordinate = degrees + minutes / 60 + seconds / 3600
    if _reference_text(reference) in {"S", "W"}:
        coordinate = -coordinate
    return coordinate


def _decimal_coordinate(value: object, reference: object) -> float | None:
    """Read an ExifTool numeric GPS coordinate and apply its direction."""
    coordinate = _as_float(value)
    if coordinate is None:
        return None
    direction = _reference_text(reference)
    if direction in {"S", "W"}:
        return -abs(coordinate)
    if direction in {"N", "E"}:
        return abs(coordinate)
    return coordinate


def _capture_time(exif: Mapping[str, Any]) -> datetime | None:
    """Parse common EXIF and ExifTool capture-date representations."""
    tags = {IMAGE_TAGS.get(tag_id, str(tag_id)): value for tag_id, value in exif.items()}
    if EXIF_IFD is not None and hasattr(exif, "get_ifd"):
        exif_ifd = exif.get_ifd(EXIF_IFD.Exif)
        tags.update(
            {IMAGE_TAGS.get(tag_id, str(tag_id)): value for tag_id, value in exif_ifd.items()}
        )
    raw_value = tags.get("DateTimeOriginal") or tags.get("CreateDate") or tags.get("DateTime")
    return _parse_datetime(raw_value)


def _parse_datetime(value: object) -> datetime | None:
    """Parse camera timestamps without replacing them with file timestamps."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    for date_format in (
        "%Y:%m:%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
        "%Y:%m:%d %H:%M:%S%z",
        "%Y-%m-%d %H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S%z",
    ):
        try:
            return datetime.strptime(text, date_format)
        except ValueError:
            continue
    return None


def _first_integer(tags: Mapping[str, Any], names: tuple[str, ...]) -> int | None:
    """Return the first positive image dimension present in metadata."""
    for name in names:
        value = _as_float(tags.get(name))
        if value is not None and value > 0:
            return int(value)
    return None


def _display_value(value: object) -> str:
    """Format a scalar EXIF value for the metadata inspector."""
    if isinstance(value, (tuple, list)):
        return ", ".join(str(item) for item in value)
    return str(value).strip() if value is not None else ""


@dataclass(slots=True)
class PhotoRecord:
    """One photo and the metadata displayed in the current workspace.

    Session edits and thumbnail data are in-memory only. Original files are
    never modified by importing or removing a record.
    """

    path: Path
    camera: str = "Unknown camera"
    camera_make: str = ""
    camera_model: str = ""
    lens: str = "Unknown lens"
    aperture: str = ""
    shutter_speed: str = ""
    iso: str = ""
    focal_length: str = ""
    captured_at: datetime | None = None
    latitude: float | None = None
    longitude: float | None = None
    description: str = ""
    copyright: str = ""
    width: int | None = None
    height: int | None = None
    file_size_bytes: int = 0
    thumbnail_data: bytes | None = field(default=None, repr=False, compare=False)

    @classmethod
    def from_file(
        cls, path: Path, exiftool_tags: Mapping[str, Any] | None = None
    ) -> PhotoRecord:
        """Read dimensions and Pillow EXIF, then prefer available ExifTool tags."""
        record = cls(path=path)
        record.file_size_bytes = path.stat().st_size
        try:
            with Image.open(path) as image:
                record.width, record.height = image.size
                record._read_pillow_exif(image.getexif())
        except (OSError, ValueError, SyntaxError) as error:
            logger.debug("Pillow could not decode %s: %s", path, error)
        if exiftool_tags:
            record._read_exiftool(exiftool_tags)
        return record

    def _read_pillow_exif(self, exif: Any) -> None:
        tags: dict[str, Any] = {
            IMAGE_TAGS.get(tag_id, str(tag_id)): value for tag_id, value in exif.items()
        }
        exif_ifd: dict[str, Any] = {}
        if EXIF_IFD is not None:
            exif_ifd = {
                IMAGE_TAGS.get(tag_id, str(tag_id)): value
                for tag_id, value in exif.get_ifd(EXIF_IFD.Exif).items()
            }
        tags.update(exif_ifd)

        make = _display_value(tags.get("Make"))
        model = _display_value(tags.get("Model"))
        self.camera_make = make
        self.camera_model = model
        camera_name = " ".join(value for value in (make, model) if value)
        if camera_name:
            self.camera = camera_name

        self.lens = _display_value(tags.get("LensModel") or tags.get("LensMake")) or self.lens
        self.iso = _display_value(tags.get("ISOSpeedRatings"))
        self.focal_length = self._format_number(tags.get("FocalLength"), "mm")
        self.aperture = self._format_number(tags.get("FNumber"), "f/")

        exposure = _as_float(tags.get("ExposureTime"))
        if exposure is not None and exposure > 0:
            self.shutter_speed = self._format_exposure(exposure)

        self.captured_at = _capture_time(exif)
        self.description = _display_value(tags.get("ImageDescription"))
        self.copyright = _display_value(tags.get("Copyright"))

        if EXIF_IFD is not None:
            gps_info: dict[str, Any] = {
                GPS_TAGS.get(tag_id, str(tag_id)): value
                for tag_id, value in exif.get_ifd(EXIF_IFD.GPSInfo).items()
            }
            if gps_info:
                self.latitude = _coordinate(
                    gps_info.get("GPSLatitude"), gps_info.get("GPSLatitudeRef")
                )
                self.longitude = _coordinate(
                    gps_info.get("GPSLongitude"), gps_info.get("GPSLongitudeRef")
                )

    def _read_exiftool(self, tags: Mapping[str, Any]) -> None:
        """Apply ExifTool tags, preserving Pillow values when a tag is absent."""
        make = _display_value(tags.get("Make"))
        model = _display_value(tags.get("Model"))
        if make:
            self.camera_make = make
        if model:
            self.camera_model = model
        camera_name = " ".join(
            value for value in (self.camera_make, self.camera_model) if value
        )
        if camera_name:
            self.camera = camera_name

        if tags.get("LensModel") or tags.get("Lens"):
            self.lens = _display_value(tags.get("LensModel") or tags.get("Lens"))
        self.aperture = self._format_number(
            tags.get("FNumber"), "f/"
        ) or self.aperture
        exposure = _as_float(tags.get("ExposureTime"))
        if exposure is not None and exposure > 0:
            self.shutter_speed = self._format_exposure(exposure)
        self.iso = _display_value(tags.get("ISO")) or self.iso
        self.focal_length = (
            self._format_number(tags.get("FocalLength"), "mm") or self.focal_length
        )
        self.captured_at = (
            _parse_datetime(tags.get("DateTimeOriginal") or tags.get("CreateDate"))
            or self.captured_at
        )
        self.description = (
            _display_value(tags.get("ImageDescription")) or self.description
        )
        self.copyright = _display_value(tags.get("Copyright")) or self.copyright

        self.latitude = (
            _decimal_coordinate(
                tags.get("GPSLatitude"), tags.get("GPSLatitudeRef")
            )
            if tags.get("GPSLatitude") is not None
            else self.latitude
        )
        self.longitude = (
            _decimal_coordinate(
                tags.get("GPSLongitude"), tags.get("GPSLongitudeRef")
            )
            if tags.get("GPSLongitude") is not None
            else self.longitude
        )
        self.width = _first_integer(
            tags,
            ("ImageWidth", "ExifImageWidth", "SourceImageWidth", "RawImageWidth"),
        ) or self.width
        self.height = _first_integer(
            tags,
            ("ImageHeight", "ExifImageHeight", "SourceImageHeight", "RawImageHeight"),
        ) or self.height

    @staticmethod
    def _format_exposure(exposure: float) -> str:
        if exposure < 1 and round(1 / exposure) > 0:
            return f"1/{round(1 / exposure)} s"
        return f"{exposure:g} s"

    @staticmethod
    def _format_number(value: object, prefix: str = "") -> str:
        converted = _as_float(value)
        if converted is None:
            return ""
        return f"{prefix}{converted:g}"

    @property
    def gps_status(self) -> str:
        """Return a human-readable GPS availability indicator."""
        if self.latitude is None or self.longitude is None:
            return "No GPS"
        return f"{self.latitude:.5f}, {self.longitude:.5f}"

    @property
    def display_capture_date(self) -> str:
        """Return a capture date for display without substituting file dates."""
        if self.captured_at is None:
            return "Date unknown"
        return self.captured_at.strftime("%Y-%m-%d %H:%M")

    @property
    def display_dimensions(self) -> str:
        """Format pixel dimensions or provide a useful unavailable label."""
        if self.width is None or self.height is None:
            return "Dimensions unavailable"
        return f"{self.width} × {self.height}"

    @property
    def display_file_size(self) -> str:
        """Format the source file's size with a human-readable unit."""
        size = float(self.file_size_bytes)
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if size < 1024 or unit == "TB":
                return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
            size /= 1024
        return "0 B"


@dataclass(slots=True)
class PhotoImportResult:
    """Photos successfully read and warnings that need user visibility."""

    photos: list[PhotoRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class PhotoManager:
    """Import photos, read their metadata, and generate previews."""

    def __init__(
        self,
        exiftool: ExifToolService | None = None,
        thumbnail_service: ThumbnailService | None = None,
    ) -> None:
        self.exiftool = exiftool or ExifToolService()
        self.thumbnail_service = thumbnail_service or ThumbnailService(self.exiftool)

    def import_files(
        self,
        paths: list[Path],
        progress_callback: ProgressCallback | None = None,
    ) -> PhotoImportResult:
        """Read metadata for supported paths, skipping invalid files safely."""
        result = PhotoImportResult()
        candidates: list[Path] = []
        seen: set[str] = set()

        for path in paths:
            if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
                result.warnings.append(f"Unsupported image format: {path.name}")
                continue
            try:
                if not path.is_file() or path.stat().st_size <= 0:
                    result.warnings.append(f"File is missing or empty: {path}")
                    continue
                key = self._path_key(path)
            except OSError as error:
                logger.warning("Could not access photo %s: %s", path, error)
                result.warnings.append(f"Could not access {path}: {error}")
                continue
            if key not in seen:
                candidates.append(path)
                seen.add(key)

        metadata_by_path: dict[str, Mapping[str, Any]] = {}
        progress_total = len(candidates) * 2
        if candidates:
            if progress_callback is not None:
                progress_callback(0, progress_total)

            def report_exiftool_progress(current: int, source_total: int) -> None:
                if progress_callback is not None:
                    progress_callback(current, source_total * 2)

            try:
                metadata_by_path = self.exiftool.read_metadata(
                    candidates,
                    progress_callback=(
                        report_exiftool_progress
                        if progress_callback is not None
                        else None
                    ),
                )
            except ExifToolUnavailableError as error:
                logger.warning("%s", error)
                result.warnings.append(
                    "ExifTool was not found. Pillow will read metadata for "
                    "formats it supports."
                )
            except ExifToolError as error:
                logger.exception("ExifTool could not read photo metadata")
                result.warnings.append(
                    f"ExifTool metadata could not be read; using Pillow fallback: {error}"
                )

        total = len(candidates)
        for index, path in enumerate(candidates, start=1):
            try:
                metadata = metadata_by_path.get(self._path_key(path))
                photo = PhotoRecord.from_file(path, exiftool_tags=metadata)
                photo.thumbnail_data = self.thumbnail_service.generate_thumbnail(path)
            except (OSError, TypeError, ValueError, SyntaxError) as error:
                logger.warning("Could not import photo %s: %s", path, error)
                result.warnings.append(f"Could not read {path.name}: {error}")
                if progress_callback is not None:
                    progress_callback(total + index, progress_total)
                continue
            is_raw = path.suffix.lower() in RAW_EXTENSIONS
            invalid_image = (
                photo.width is None
                or photo.height is None
                or photo.width <= 0
                or photo.height <= 0
                or (not is_raw and photo.thumbnail_data is None)
            )
            if invalid_image:
                logger.warning("Skipping invalid or unreadable image %s", path)
                result.warnings.append(f"Invalid or unreadable image: {path.name}")
            else:
                result.photos.append(photo)
            if progress_callback is not None:
                progress_callback(total + index, progress_total)
        return result

    @staticmethod
    def _path_key(path: Path) -> str:
        return str(path.resolve()).casefold()
