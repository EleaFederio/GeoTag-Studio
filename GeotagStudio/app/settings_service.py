"""Validation helpers for persistent GeoTag Studio preferences."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re


@dataclass(frozen=True)
class DirectoryCheck:
    path: Path | None
    valid: bool
    message: str


def check_directory(value: str | Path | None, *, allow_empty: bool = True) -> DirectoryCheck:
    """Validate a configured directory without creating it implicitly."""
    text = str(value or "").strip()
    if not text:
        return DirectoryCheck(None, allow_empty, "No directory is configured." if allow_empty else "Choose a directory.")
    path = Path(text).expanduser()
    if not path.exists():
        return DirectoryCheck(path, False, "The configured directory does not exist.")
    if not path.is_dir():
        return DirectoryCheck(path, False, "The configured path is not a directory.")
    return DirectoryCheck(path, True, "Directory is available.")


_UTC_OFFSET = re.compile(r"^([+-])(\d{2}):(\d{2})$")


def validate_utc_offset(value: str) -> str:
    """Return a normalized EXIF UTC offset, without converting wall-clock time."""
    match = _UTC_OFFSET.fullmatch(value.strip())
    if not match:
        raise ValueError("Enter a UTC offset in ±HH:MM format, for example +08:00.")
    hours, minutes = int(match.group(2)), int(match.group(3))
    if minutes > 59 or hours > 14 or (hours == 14 and minutes != 0):
        raise ValueError("UTC offset must be between -14:00 and +14:00.")
    return f"{match.group(1)}{hours:02d}:{minutes:02d}"


def normalize_retention_days(value: object) -> int | None:
    """Map a retention setting to days; None means keep all backups."""
    if value in (None, "", "all", "Keep all"):
        return None
    try:
        days = int(value)
    except (TypeError, ValueError) as error:
        raise ValueError("Backup retention must be Keep all, 30, 90, or 365 days.") from error
    if days not in {30, 90, 365}:
        raise ValueError("Backup retention must be Keep all, 30, 90, or 365 days.")
    return days
