"""Wall-clock date and time corrections for photo EXIF metadata."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.services.metadata_service import MetadataDocument

DATE_FIELDS = ("datetime_original", "create_date", "modify_date")
OFFSET_FIELDS = ("offset_time_original", "offset_time_digitized", "offset_time")
_OFFSET_PATTERN = re.compile(r"([+-])(\d{2}):(\d{2})\Z")


@dataclass(frozen=True, slots=True)
class DateTimeCorrection:
    """A wall-clock delta and optional explicit EXIF UTC offset.

    Applying a correction never converts the stored clock values to UTC. The
    offset is metadata describing those wall-clock values.
    """

    hours: int = 0
    minutes: int = 0
    seconds: int = 0
    timezone_offset: str | None = None
    set_timestamp: str | None = None

    def __post_init__(self) -> None:
        if self.set_timestamp is not None:
            try:
                datetime.strptime(self.set_timestamp, "%Y-%m-%d %H:%M:%S")
            except ValueError as error:
                raise ValueError("Use YYYY-MM-DD HH:MM:SS for the timestamp.") from error
        if self.timezone_offset is None:
            return
        match = _OFFSET_PATTERN.fullmatch(self.timezone_offset)
        if not match:
            raise ValueError("Use an explicit UTC offset such as +08:00 or -05:30.")
        hours, minutes = int(match.group(2)), int(match.group(3))
        if minutes > 59 or hours > 14 or (hours == 14 and minutes != 0):
            raise ValueError("UTC offsets must be between -14:00 and +14:00.")

    @property
    def delta(self) -> timedelta:
        """Combined signed correction, applied directly to wall-clock time."""
        return timedelta(
            hours=self.hours, minutes=self.minutes, seconds=self.seconds
        )

    def corrected_values(self, document: MetadataDocument) -> dict[str, str]:
        """Return only the changed date and offset fields for a metadata document."""
        changes: dict[str, str] = {}
        for key in DATE_FIELDS:
            raw = document.values.get(key, "")
            if self.set_timestamp is not None:
                if raw != self.set_timestamp:
                    changes[key] = self.set_timestamp
                continue
            if not raw:
                continue
            try:
                current = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
            except ValueError as error:
                raise ValueError(f"Cannot correct invalid {key} value: {raw}") from error
            corrected = current + self.delta
            formatted = corrected.strftime("%Y-%m-%d %H:%M:%S")
            if formatted != raw:
                changes[key] = formatted

        if self.timezone_offset is not None:
            for key in OFFSET_FIELDS:
                if document.values.get(key, "") != self.timezone_offset:
                    changes[key] = self.timezone_offset
        return changes

    def preview_lines(self, document: MetadataDocument) -> list[str]:
        """Format original and corrected EXIF times for user confirmation."""
        changes = self.corrected_values(document)
        lines: list[str] = []
        labels = {
            "datetime_original": "Original capture",
            "create_date": "Digitized",
            "modify_date": "Modified",
        }
        for key in DATE_FIELDS:
            original = document.values.get(key, "") or "(not set)"
            corrected = changes.get(key, document.values.get(key, "")) or "(not set)"
            if key in changes:
                lines.append(f"{labels[key]}: {original}  →  {corrected}")
        for key in OFFSET_FIELDS:
            if key in changes:
                lines.append(
                    f"{key.replace('_', ' ')}: "
                    f"{document.values.get(key, '') or '(not set)'}  →  {changes[key]}"
                )
        return lines
