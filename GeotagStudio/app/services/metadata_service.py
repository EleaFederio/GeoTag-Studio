"""Reusable EXIF metadata reading, validation, writing, and backup operations."""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import Callable, Mapping, Sequence

from app.photo_manager import SUPPORTED_EXTENSIONS
from app.services.exiftool_service import (
    ExifToolError,
    ExifToolService,
    TagValue,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class MetadataField:
    """A user-editable metadata field and its display category."""

    key: str
    label: str
    category: str
    multiline: bool = False


METADATA_FIELDS = (
    MetadataField("camera_make", "Make", "Camera"),
    MetadataField("camera_model", "Model", "Camera"),
    MetadataField("camera_serial", "Serial Number", "Camera"),
    MetadataField("lens_make", "Lens Make", "Camera"),
    MetadataField("lens_model", "Lens Model", "Camera"),
    MetadataField("iso", "ISO", "Exposure"),
    MetadataField("aperture", "Aperture", "Exposure"),
    MetadataField("shutter_speed", "Shutter Speed", "Exposure"),
    MetadataField("exposure_compensation", "Exposure Compensation", "Exposure"),
    MetadataField("focal_length", "Focal Length (mm)", "Exposure"),
    MetadataField("flash", "Flash", "Exposure"),
    MetadataField("image_description", "Image Description", "Image"),
    MetadataField("artist", "Artist", "Image"),
    MetadataField("copyright", "Copyright", "Image"),
    MetadataField("software", "Software", "Image"),
    MetadataField("keywords", "Keywords", "Image", multiline=True),
    MetadataField("gps_latitude", "Latitude", "GPS"),
    MetadataField("gps_longitude", "Longitude", "GPS"),
    MetadataField("gps_altitude", "Altitude (m)", "GPS"),
    MetadataField("gps_direction", "Direction (degrees and T/M)", "GPS"),
    MetadataField("gps_date_stamp", "GPS Date Stamp", "GPS"),
    MetadataField("gps_time_stamp", "GPS Time Stamp", "GPS"),
    MetadataField("datetime_original", "DateTimeOriginal", "Date"),
    MetadataField("create_date", "CreateDate", "Date"),
    MetadataField("modify_date", "ModifyDate", "Date"),
    MetadataField("offset_time_original", "OffsetTimeOriginal", "Date"),
    MetadataField("offset_time_digitized", "OffsetTimeDigitized", "Date"),
    MetadataField("offset_time", "OffsetTime (modified date)", "Date"),
)

_FIELDS_BY_KEY = {field.key: field for field in METADATA_FIELDS}
_DATE_FIELDS = {"datetime_original", "create_date", "modify_date"}
_OFFSET_FIELDS = {"offset_time_original", "offset_time_digitized", "offset_time"}
_NUMERIC_FIELDS = {
    "aperture",
    "exposure_compensation",
    "focal_length",
    "gps_latitude",
    "gps_longitude",
    "gps_altitude",
}
_XMP_GPS_TAGS = (
    "GPSVersionID",
    "GPSLatitude",
    "GPSLongitude",
    "GPSAltitude",
    "GPSTimeStamp",
    "GPSSatellites",
    "GPSStatus",
    "GPSMeasureMode",
    "GPSDOP",
    "GPSSpeedRef",
    "GPSSpeed",
    "GPSTrackRef",
    "GPSTrack",
    "GPSImgDirectionRef",
    "GPSImgDirection",
    "GPSMapDatum",
    "GPSDestLatitudeRef",
    "GPSDestLatitude",
    "GPSDestLongitudeRef",
    "GPSDestLongitude",
    "GPSDestBearingRef",
    "GPSDestBearing",
    "GPSDestDistanceRef",
    "GPSDestDistance",
    "GPSProcessingMethod",
    "GPSAreaInformation",
    "GPSDateStamp",
    "GPSDifferential",
    "GPSHPositioningError",
)


class MetadataError(RuntimeError):
    """Base error for metadata editing operations."""


class MetadataValidationError(MetadataError):
    """Raised when one or more proposed metadata values are invalid."""

    def __init__(self, errors: Mapping[str, str]) -> None:
        self.errors = dict(errors)
        details = "\n".join(
            f"{_FIELDS_BY_KEY[key].label if key in _FIELDS_BY_KEY else key}: {message}"
            for key, message in self.errors.items()
        )
        super().__init__(details)


class MetadataVerificationError(MetadataError):
    """Raised when ExifTool could not verify a requested metadata change."""


@dataclass(frozen=True, slots=True)
class MetadataDocument:
    """Normalized editable metadata read from one image."""

    path: Path
    values: dict[str, str]


@dataclass(frozen=True, slots=True)
class PreparedMetadata:
    """Validated ExifTool tag updates and expected normalized field values."""

    tag_updates: dict[str, TagValue]
    expected_values: dict[str, str]


@dataclass(frozen=True, slots=True)
class MetadataWriteResult:
    """Verified metadata and the backup created before writing it."""

    document: MetadataDocument
    backup_path: Path | None
    modified_fields: tuple[str, ...]


class MetadataService:
    """Read, validate, write, verify, and restore image metadata with ExifTool."""

    def __init__(
        self,
        exiftool: ExifToolService | None = None,
        backup_directory: Path | None = None,
        automatic_backup: bool = True,
    ) -> None:
        self.exiftool = exiftool or ExifToolService()
        if backup_directory is None:
            local_app_data = Path(
                os.environ.get("LOCALAPPDATA", str(Path.home()))
            )
            backup_directory = local_app_data / "GeoTag Studio" / "backups"
        self.backup_directory = backup_directory
        # A safety snapshot is always made before a write. When archival backup
        # retention is disabled it is removed only after a successful verification.
        self.automatic_backup = automatic_backup

    def prune_backups(
        self,
        retention_days: int | None,
        *,
        now: float | None = None,
        preserve: set[Path] | None = None,
    ) -> int:
        """Remove expired service backups; None keeps every backup."""
        if retention_days is None or not self.backup_directory.is_dir():
            return 0
        import time

        cutoff = (time.time() if now is None else now) - retention_days * 86400
        protected = {path.resolve() for path in (preserve or set())}
        removed = 0
        for backup in self.backup_directory.glob("*.bak"):
            try:
                if backup.resolve() in protected:
                    continue
                if backup.stat().st_mtime < cutoff:
                    backup.unlink()
                    removed += 1
            except OSError:
                logger.warning("Could not prune metadata backup %s", backup, exc_info=True)
        return removed

    def load(self, path: Path) -> MetadataDocument:
        """Read all supported editor fields from a photo through ExifTool."""
        self._validate_path(path)
        try:
            entries = self.exiftool.read_metadata([path])
        except ExifToolError as error:
            raise MetadataError(f"ExifTool could not read {path.name}: {error}") from error
        tags = entries.get(self._path_key(path))
        if tags is None:
            raise MetadataError(f"ExifTool returned no metadata for {path.name}.")
        return MetadataDocument(path=path, values=self._values_from_tags(tags))

    def prepare_changes(
        self,
        original: MetadataDocument,
        changes: Mapping[str, str],
    ) -> PreparedMetadata:
        """Validate modified values and map only changed fields to EXIF tags."""
        errors: dict[str, str] = {}
        tag_updates: dict[str, TagValue] = {}
        expected_values: dict[str, str] = {}

        for key in changes.keys() - _FIELDS_BY_KEY.keys():
            errors[key] = "This metadata field is not supported."

        for key, value in changes.items():
            field = _FIELDS_BY_KEY.get(key)
            if field is None:
                continue
            if not isinstance(value, str):
                errors[key] = "Enter a text value."
                continue
            if value == original.values.get(key, ""):
                continue
            try:
                normalized = self._normalize_input(key, value)
                self._add_tag_updates(key, normalized, tag_updates)
            except ValueError as error:
                errors[key] = str(error)
                continue
            expected_values[key] = normalized

        if errors:
            raise MetadataValidationError(errors)
        return PreparedMetadata(tag_updates, expected_values)

    def write(
        self,
        path: Path,
        original: MetadataDocument,
        changes: Mapping[str, str],
        backup_callback: Callable[[Path], None] | None = None,
    ) -> MetadataWriteResult:
        """Back up, write changed fields, verify them, and roll back on failure."""
        self._validate_path(path)
        if self._path_key(original.path) != self._path_key(path):
            raise MetadataError("The metadata snapshot belongs to a different photo.")
        prepared = self.prepare_changes(original, changes)
        if not prepared.tag_updates:
            return MetadataWriteResult(original, None, ())

        current = self.load(path)
        stale_fields = [
            _FIELDS_BY_KEY[key].label
            for key in prepared.expected_values
            if original.values.get(key, "") != current.values.get(key, "")
        ]
        if stale_fields:
            raise MetadataError(
                "The file changed while the editor was open. Reload it before "
                "editing these field(s): " + ", ".join(stale_fields)
            )

        return self._write_and_verify(
            path,
            prepared.tag_updates,
            prepared.expected_values,
            backup_callback,
        )

    def write_xmp_sidecar(
        self,
        path: Path,
        original: MetadataDocument,
        changes: Mapping[str, str],
        backup_callback: Callable[[Path, Path | None], None] | None = None,
    ) -> tuple[Path, Path | None]:
        """Write requested fields to a neighboring XMP sidecar, not the image."""
        self._validate_path(path)
        if self._path_key(original.path) != self._path_key(path):
            raise MetadataError("The metadata snapshot belongs to a different photo.")
        prepared = self.prepare_changes(original, changes)
        if not prepared.expected_values:
            raise MetadataError("There are no changed metadata fields to place in a sidecar.")
        xmp_tags: dict[str, TagValue] = {}
        text_map = {
            "camera_make": "XMP-tiff:Make",
            "camera_model": "XMP-tiff:Model",
            "camera_serial": "XMP-aux:SerialNumber",
            "lens_make": "XMP-aux:LensMake",
            "lens_model": "XMP-aux:Lens",
            "iso": "XMP-exif:ISOSpeedRatings",
            "aperture": "XMP-exif:FNumber",
            "shutter_speed": "XMP-exif:ExposureTime",
            "exposure_compensation": "XMP-exif:ExposureCompensation",
            "focal_length": "XMP-exif:FocalLength",
            "flash": "XMP-exif:Flash",
            "image_description": "XMP-dc:Description",
            "artist": "XMP-dc:Creator",
            "copyright": "XMP-dc:Rights",
            "software": "XMP-xmp:CreatorTool",
            "datetime_original": "XMP-exif:DateTimeOriginal",
            "create_date": "XMP-xmp:CreateDate",
            "modify_date": "XMP-xmp:ModifyDate",
            "offset_time_original": "XMP-exif:OffsetTimeOriginal",
            "offset_time_digitized": "XMP-exif:OffsetTimeDigitized",
            "offset_time": "XMP-exif:OffsetTime",
            "gps_latitude": "XMP-exif:GPSLatitude",
            "gps_longitude": "XMP-exif:GPSLongitude",
            "gps_altitude": "XMP-exif:GPSAltitude",
            "gps_direction": "XMP-exif:GPSImgDirection",
            "gps_date_stamp": "XMP-exif:GPSDateStamp",
            "gps_time_stamp": "XMP-exif:GPSTimeStamp",
        }
        for key, value in prepared.expected_values.items():
            tag = text_map.get(key)
            if tag is not None:
                xmp_tags[tag] = value
        if "keywords" in prepared.expected_values:
            xmp_tags["XMP-dc:Subject"] = [
                item for item in prepared.expected_values["keywords"].splitlines() if item
            ]
        if len(xmp_tags) != len(prepared.expected_values):
            missing = set(prepared.expected_values) - set(text_map) - {"keywords"}
            if missing:
                raise MetadataError("No XMP sidecar mapping exists for: " + ", ".join(sorted(missing)))
        try:
            sidecar = self.exiftool.write_xmp_sidecar(
                path, xmp_tags, backup_callback=backup_callback
            )
        except ExifToolError as error:
            raise MetadataError(f"Could not write XMP sidecar for {path.name}: {error}") from error
        sidecar_path, sidecar_backup = sidecar
        if not sidecar_path.is_file() or sidecar_path.stat().st_size == 0:
            raise MetadataError(f"ExifTool did not verify a non-empty sidecar for {path.name}.")
        if not self.automatic_backup and backup_callback is None and sidecar_backup is not None:
            try:
                sidecar_backup.unlink(missing_ok=True)
                sidecar_backup = None
            except OSError:
                logger.warning("Could not remove temporary sidecar backup %s", sidecar_backup, exc_info=True)
        return sidecar_path, sidecar_backup

    def remove_gps(
        self,
        path: Path,
        original: MetadataDocument,
        backup_callback: Callable[[Path], None] | None = None,
    ) -> MetadataWriteResult:
        """Remove GPS groups, back up the source, and verify GPS fields are clear."""
        self._validate_path(path)
        if self._path_key(original.path) != self._path_key(path):
            raise MetadataError("The metadata snapshot belongs to a different photo.")
        current = self.load(path)
        gps_fields = (
            "gps_latitude",
            "gps_longitude",
            "gps_altitude",
            "gps_direction",
            "gps_date_stamp",
            "gps_time_stamp",
        )
        stale_fields = [
            _FIELDS_BY_KEY[key].label
            for key in gps_fields
            if original.values.get(key, "") != current.values.get(key, "")
        ]
        if stale_fields:
            raise MetadataError(
                "The GPS metadata changed while the editor was open. Reload before "
                "removing it: " + ", ".join(stale_fields)
            )
        updates = {"GPS:all": ""}
        updates.update(
            {f"XMP-exif:{tag}": "" for tag in _XMP_GPS_TAGS}
        )
        return self._write_and_verify(
            path,
            updates,
            {key: "" for key in gps_fields},
            backup_callback,
        )

    def _write_and_verify(
        self,
        path: Path,
        tag_updates: Mapping[str, TagValue],
        expected_values: Mapping[str, str],
        backup_callback: Callable[[Path], None] | None = None,
    ) -> MetadataWriteResult:
        """Back up a source, write selected tags, and roll back on failed verification."""
        backup_path = self._create_backup(path)
        try:
            if backup_callback is not None:
                backup_callback(backup_path)
            self.exiftool.write_tags(path, tag_updates)
            verified = self.load(path)
            mismatched = [
                _FIELDS_BY_KEY[key].label
                for key, expected in expected_values.items()
                if not self._values_match(key, expected, verified.values.get(key, ""))
            ]
            if mismatched:
                raise MetadataVerificationError(
                    "ExifTool did not verify these field(s): "
                    + ", ".join(mismatched)
                )
        except (ExifToolError, OSError, MetadataError) as error:
            try:
                self._restore_bytes(path, backup_path)
            except OSError as restore_error:
                logger.exception("Could not roll back metadata write for %s", path)
                raise MetadataError(
                    f"Metadata write failed ({error}), and automatic restoration "
                    f"also failed ({restore_error}). The backup is at {backup_path}."
                ) from restore_error
            raise MetadataError(
                f"Metadata write failed; the original file was restored. "
                f"Details: {error}. Backup: {backup_path}"
            ) from error

        retained_backup = backup_path
        if not self.automatic_backup and backup_callback is None:
            try:
                backup_path.unlink(missing_ok=True)
                retained_backup = None
            except OSError:
                logger.warning("Could not remove temporary safety backup %s", backup_path, exc_info=True)
        return MetadataWriteResult(
            document=verified,
            backup_path=retained_backup,
            modified_fields=tuple(expected_values),
        )

    def list_backups(self, path: Path) -> list[Path]:
        """List backups created for this exact source image, newest first."""
        prefix = self._backup_prefix(path)
        if not self.backup_directory.is_dir():
            return []
        return sorted(
            self.backup_directory.glob(f"{prefix}_*.bak"),
            key=lambda backup: backup.name,
            reverse=True,
        )

    def restore_latest(self, path: Path) -> MetadataDocument:
        """Restore the newest known backup and reload its verified metadata."""
        self._validate_path(path)
        backups = self.list_backups(path)
        if not backups:
            raise MetadataError(f"No backup is available for {path.name}.")
        return self.restore(path, backups[0])

    def restore(self, path: Path, backup_path: Path) -> MetadataDocument:
        """Restore a backup made by this service, then reload the image metadata."""
        self._validate_path(path)
        self._validate_backup_path(path, backup_path)
        safety_backup = self._create_backup(path)
        try:
            self._restore_bytes(path, backup_path)
        except OSError as error:
            try:
                self._restore_bytes(path, safety_backup)
            except OSError as rollback_error:
                logger.exception("Could not roll back failed restore for %s", path)
                raise MetadataError(
                    f"Restore failed ({error}), and the safety backup could not be "
                    f"restored ({rollback_error}). Backup: {safety_backup}"
                ) from rollback_error
            logger.exception("Could not restore %s from %s", path, backup_path)
            raise MetadataError(
                f"Could not restore {path.name}: {error}. "
                f"The current file was recovered from {safety_backup}."
            ) from error
        return self.load(path)

    def _values_from_tags(self, tags: Mapping[str, object]) -> dict[str, str]:
        values = {field.key: "" for field in METADATA_FIELDS}
        values["camera_make"] = self._text(tags.get("Make"))
        values["camera_model"] = self._text(tags.get("Model"))
        values["camera_serial"] = self._text(
            tags.get("BodySerialNumber") or tags.get("SerialNumber")
        )
        values["lens_make"] = self._text(tags.get("LensMake"))
        values["lens_model"] = self._text(tags.get("LensModel") or tags.get("Lens"))
        values["iso"] = self._text(tags.get("ISO"))
        values["aperture"] = self._text(tags.get("FNumber"))
        values["shutter_speed"] = self._format_shutter(tags.get("ExposureTime"))
        values["exposure_compensation"] = self._text(
            tags.get("ExposureCompensation")
        )
        values["focal_length"] = self._text(tags.get("FocalLength"))
        values["flash"] = self._text(tags.get("Flash"))
        values["image_description"] = self._text(tags.get("ImageDescription"))
        values["artist"] = self._text(tags.get("Artist"))
        values["copyright"] = self._text(tags.get("Copyright"))
        values["software"] = self._text(tags.get("Software"))
        values["keywords"] = self._keywords(tags.get("Keywords"), tags.get("Subject"))
        values["gps_latitude"] = self._format_coordinate(
            tags.get("GPSLatitude"), tags.get("GPSLatitudeRef")
        )
        values["gps_longitude"] = self._format_coordinate(
            tags.get("GPSLongitude"), tags.get("GPSLongitudeRef")
        )
        values["gps_altitude"] = self._format_altitude(
            tags.get("GPSAltitude"), tags.get("GPSAltitudeRef")
        )
        values["gps_direction"] = self._format_direction(
            tags.get("GPSImgDirection"), tags.get("GPSImgDirectionRef")
        )
        values["gps_date_stamp"] = self._format_date(tags.get("GPSDateStamp"))
        values["gps_time_stamp"] = self._format_gps_time(tags.get("GPSTimeStamp"))
        for key, tag in (
            ("datetime_original", "DateTimeOriginal"),
            ("create_date", "CreateDate"),
            ("modify_date", "ModifyDate"),
        ):
            values[key] = self._format_datetime(tags.get(tag))
        values["offset_time_original"] = self._text(
            tags.get("OffsetTimeOriginal")
        )
        values["offset_time_digitized"] = self._text(
            tags.get("OffsetTimeDigitized")
        )
        values["offset_time"] = self._text(tags.get("OffsetTime"))
        return values

    def _normalize_input(self, key: str, raw_value: str) -> str:
        value = raw_value.strip()
        if "\x00" in value:
            raise ValueError("Null characters are not allowed.")
        if key == "keywords":
            return "\n".join(item.strip() for item in value.splitlines() if item.strip())
        if not value:
            return ""
        if key in {"iso", "flash"}:
            if not re.fullmatch(r"\d+", value):
                raise ValueError("Enter a whole number.")
            number = int(value)
            if key == "iso" and number < 1:
                raise ValueError("ISO must be greater than zero.")
            if key == "flash" and number > 65535:
                raise ValueError("Flash must be between 0 and 65535.")
            return str(number)
        if key in _NUMERIC_FIELDS:
            number = self._finite_number(value)
            if key in {"aperture", "focal_length"} and number <= 0:
                raise ValueError("Enter a number greater than zero.")
            if key == "gps_latitude" and not -90 <= number <= 90:
                raise ValueError("Latitude must be between -90 and 90.")
            if key == "gps_longitude" and not -180 <= number <= 180:
                raise ValueError("Longitude must be between -180 and 180.")
            return self._format_number(number)
        if key == "shutter_speed":
            try:
                exposure = Fraction(value)
            except (ValueError, ZeroDivisionError, OverflowError) as error:
                raise ValueError("Use a positive decimal or fraction, e.g. 1/125.") from error
            if exposure <= 0:
                raise ValueError("Shutter speed must be greater than zero.")
            return self._format_shutter(exposure)
        if key == "gps_direction":
            match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s+([TM])\s*", value.upper())
            if not match:
                raise ValueError("Enter a direction from 0 to 360 followed by T or M.")
            direction = self._finite_number(match.group(1))
            if not 0 <= direction <= 360:
                raise ValueError("Direction must be between 0 and 360 degrees.")
            return f"{self._format_number(direction)} {match.group(2)}"
        if key in _DATE_FIELDS:
            return self._normalize_datetime(value)
        if key == "gps_date_stamp":
            for date_format in ("%Y-%m-%d", "%Y:%m:%d"):
                try:
                    return datetime.strptime(value, date_format).strftime("%Y-%m-%d")
                except ValueError:
                    continue
            raise ValueError("Use a date in YYYY-MM-DD format.")
        if key == "gps_time_stamp":
            for time_format in ("%H:%M:%S", "%H:%M:%S.%f"):
                try:
                    parsed_time = datetime.strptime(value, time_format)
                    if "." not in value:
                        return parsed_time.strftime("%H:%M:%S")
                    return parsed_time.strftime("%H:%M:%S.%f").rstrip("0").rstrip(".")
                except ValueError:
                    continue
            raise ValueError("Use a time in HH:MM:SS format.")
        if key in _OFFSET_FIELDS:
            match = re.fullmatch(r"([+-])(\d{2}):(\d{2})", value)
            if not match or int(match.group(2)) > 23 or int(match.group(3)) > 59:
                raise ValueError("Use a UTC offset such as +02:00 or -07:00.")
            return value
        return value

    @staticmethod
    def _add_tag_updates(
        key: str,
        value: str,
        updates: dict[str, TagValue],
    ) -> None:
        simple_tags = {
            "camera_make": "EXIF:Make",
            "camera_model": "EXIF:Model",
            "camera_serial": "EXIF:BodySerialNumber",
            "lens_make": "EXIF:LensMake",
            "lens_model": "EXIF:LensModel",
            "iso": "EXIF:ISO",
            "aperture": "EXIF:FNumber",
            "shutter_speed": "EXIF:ExposureTime",
            "exposure_compensation": "EXIF:ExposureCompensation",
            "focal_length": "EXIF:FocalLength",
            "flash": "EXIF:Flash",
            "image_description": "EXIF:ImageDescription",
            "artist": "EXIF:Artist",
            "copyright": "EXIF:Copyright",
            "software": "EXIF:Software",
            "datetime_original": "EXIF:DateTimeOriginal",
            "create_date": "EXIF:CreateDate",
            "modify_date": "EXIF:ModifyDate",
            "offset_time_original": "EXIF:OffsetTimeOriginal",
            "offset_time_digitized": "EXIF:OffsetTimeDigitized",
            "offset_time": "EXIF:OffsetTime",
            "gps_date_stamp": "GPS:GPSDateStamp",
            "gps_time_stamp": "GPS:GPSTimeStamp",
        }
        if key in simple_tags:
            tag = simple_tags[key]
            if key in _DATE_FIELDS and value:
                value = datetime.strptime(value, "%Y-%m-%d %H:%M:%S").strftime(
                    "%Y:%m:%d %H:%M:%S"
                )
            elif key == "gps_date_stamp" and value:
                value = datetime.strptime(value, "%Y-%m-%d").strftime("%Y:%m:%d")
            updates[tag] = value
        elif key == "gps_latitude":
            updates["GPS:GPSLatitude"] = value
            updates["GPS:GPSLatitudeRef"] = (
                "S" if value and float(value) < 0 else "N" if value else ""
            )
        elif key == "gps_longitude":
            updates["GPS:GPSLongitude"] = value
            updates["GPS:GPSLongitudeRef"] = (
                "W" if value and float(value) < 0 else "E" if value else ""
            )
        elif key == "gps_altitude":
            if value:
                altitude = float(value)
                updates["GPS:GPSAltitude"] = MetadataService._format_number(
                    abs(altitude)
                )
                updates["GPS:GPSAltitudeRef"] = "1" if altitude < 0 else "0"
            else:
                updates["GPS:GPSAltitude"] = ""
                updates["GPS:GPSAltitudeRef"] = ""
        elif key == "gps_direction":
            if value:
                direction, reference = value.split()
                updates["GPS:GPSImgDirection"] = direction
                updates["GPS:GPSImgDirectionRef"] = reference
            else:
                updates["GPS:GPSImgDirection"] = ""
                updates["GPS:GPSImgDirectionRef"] = ""
        elif key == "keywords":
            keywords = [item for item in value.splitlines() if item]
            updates["IPTC:Keywords"] = keywords
            updates["XMP-dc:Subject"] = keywords

    @staticmethod
    def _values_match(key: str, expected: str, actual: str) -> bool:
        if key in _NUMERIC_FIELDS:
            if not expected or not actual:
                return expected == actual
            try:
                return math.isclose(
                    float(expected), float(actual), rel_tol=1e-7, abs_tol=1e-7
                )
            except ValueError:
                return False
        if key == "shutter_speed":
            if not expected or not actual:
                return expected == actual
            try:
                return math.isclose(
                    float(Fraction(expected)),
                    float(Fraction(actual)),
                    rel_tol=1e-7,
                    abs_tol=1e-9,
                )
            except (ValueError, ZeroDivisionError, OverflowError):
                return expected == actual
        if key == "keywords":
            return [item for item in expected.splitlines() if item] == [
                item for item in actual.splitlines() if item
            ]
        return expected == actual

    def _create_backup(self, path: Path) -> Path:
        try:
            self.backup_directory.mkdir(parents=True, exist_ok=True)
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
            backup_path = self.backup_directory / (
                f"{self._backup_prefix(path)}_{timestamp}_{uuid.uuid4().hex[:8]}.bak"
            )
            shutil.copy2(path, backup_path)
        except OSError as error:
            logger.exception("Could not back up %s before editing", path)
            raise MetadataError(
                f"Could not create a backup before editing {path.name}: {error}"
            ) from error
        return backup_path

    def _restore_bytes(self, path: Path, backup_path: Path) -> None:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".restore",
            dir=path.parent,
        )
        os.close(descriptor)
        temporary_path = Path(temporary_name)
        try:
            shutil.copy2(backup_path, temporary_path)
            os.replace(temporary_path, path)
        finally:
            if temporary_path.exists():
                temporary_path.unlink()

    def _validate_path(self, path: Path) -> None:
        if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            raise MetadataError(f"Metadata editing is not supported for {path.name}.")
        if not path.is_file():
            raise MetadataError(f"Photo file does not exist: {path}")

    def _validate_backup_path(self, path: Path, backup_path: Path) -> None:
        expected_parent = self.backup_directory.resolve()
        try:
            resolved_backup = backup_path.resolve(strict=True)
        except OSError as error:
            raise MetadataError(f"Backup file does not exist: {backup_path}") from error
        if (
            resolved_backup.parent != expected_parent
            or not resolved_backup.name.startswith(self._backup_prefix(path) + "_")
            or resolved_backup.suffix != ".bak"
        ):
            raise MetadataError("That backup does not belong to this photo.")

    def _backup_prefix(self, path: Path) -> str:
        digest = hashlib.sha256(self._path_key(path).encode("utf-8")).hexdigest()
        return digest[:20]

    @staticmethod
    def _path_key(path: Path) -> str:
        return str(path.resolve()).casefold()

    @staticmethod
    def _text(value: object) -> str:
        if value is None:
            return ""
        if isinstance(value, (tuple, list)):
            return "\n".join(str(item) for item in value)
        return str(value).strip()

    @staticmethod
    def _finite_number(value: str) -> float:
        try:
            number = float(value)
        except ValueError as error:
            raise ValueError("Enter a valid number.") from error
        if not math.isfinite(number):
            raise ValueError("Enter a finite number.")
        return number

    @staticmethod
    def _format_number(number: float) -> str:
        return f"{number:.10g}"

    @classmethod
    def _format_shutter(cls, value: object) -> str:
        if value in (None, ""):
            return ""
        try:
            fraction = Fraction(str(value)).limit_denominator(1_000_000)
        except (ValueError, ZeroDivisionError, OverflowError):
            return cls._text(value)
        if fraction <= 0:
            return ""
        return (
            f"1/{fraction.denominator}"
            if fraction.numerator == 1
            else cls._format_number(float(fraction))
        )

    @classmethod
    def _format_coordinate(cls, value: object, reference: object) -> str:
        if value in (None, ""):
            return ""
        try:
            number = cls._finite_number(str(value))
        except ValueError:
            return cls._text(value)
        if cls._text(reference).upper() in {"S", "W"}:
            number = -abs(number)
        return cls._format_number(number)

    @classmethod
    def _format_altitude(cls, value: object, reference: object) -> str:
        if value in (None, ""):
            return ""
        try:
            number = cls._finite_number(str(value))
        except ValueError:
            return cls._text(value)
        if cls._text(reference).casefold() in {"1", "below sea level", "belowsealevel"}:
            number = -abs(number)
        return cls._format_number(number)

    @classmethod
    def _format_direction(cls, value: object, reference: object) -> str:
        if value in (None, ""):
            return ""
        try:
            number = cls._format_number(cls._finite_number(str(value)))
        except ValueError:
            return cls._text(value)
        direction_reference = cls._text(reference).upper()
        return f"{number} {direction_reference}" if direction_reference else number

    @staticmethod
    def _format_date(value: object) -> str:
        text = MetadataService._text(value)
        for date_format in ("%Y:%m:%d", "%Y-%m-%d"):
            try:
                return datetime.strptime(text, date_format).strftime("%Y-%m-%d")
            except ValueError:
                continue
        return text

    @staticmethod
    def _format_datetime(value: object) -> str:
        text = MetadataService._text(value)
        for date_format in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(text, date_format).strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
            except ValueError:
                continue
        return text

    @staticmethod
    def _format_gps_time(value: object) -> str:
        if isinstance(value, (tuple, list)) and len(value) >= 3:
            try:
                hour, minute, seconds = (float(part) for part in value[:3])
                second_text = f"{seconds:09.6f}".rstrip("0").rstrip(".")
                return f"{int(hour):02d}:{int(minute):02d}:{second_text.zfill(2)}"
            except (TypeError, ValueError, OverflowError):
                return MetadataService._text(value)
        text = MetadataService._text(value)
        for time_format in ("%H:%M:%S", "%H:%M:%S.%f"):
            try:
                parsed_time = datetime.strptime(text, time_format)
                if "." not in text:
                    return parsed_time.strftime("%H:%M:%S")
                return parsed_time.strftime("%H:%M:%S.%f").rstrip("0").rstrip(".")
            except ValueError:
                continue
        return text

    @staticmethod
    def _keywords(*values: object) -> str:
        result: list[str] = []
        for value in values:
            items = value if isinstance(value, (tuple, list)) else (value,)
            for item in items:
                text = str(item).strip() if item is not None else ""
                if text and text not in result:
                    result.append(text)
        return "\n".join(result)

    @staticmethod
    def _normalize_datetime(value: str) -> str:
        for date_format in (
            "%Y-%m-%d %H:%M:%S",
            "%Y:%m:%d %H:%M:%S",
        ):
            try:
                return datetime.strptime(value, date_format).strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
            except ValueError:
                continue
        raise ValueError("Use YYYY-MM-DD HH:MM:SS.")
