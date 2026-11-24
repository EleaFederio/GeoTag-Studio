"""GPX track parsing and conservative photo-time interpolation."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.photo_manager import PhotoRecord

GPX_NAMESPACES = {"http://www.topografix.com/GPX/1/0", "http://www.topografix.com/GPX/1/1"}


@dataclass(frozen=True, slots=True)
class TrackPoint:
    latitude: float
    longitude: float
    elevation: float | None
    timestamp: datetime | None


@dataclass(frozen=True, slots=True)
class GPXTrack:
    segments: tuple[tuple[TrackPoint, ...], ...]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TrackMatch:
    photo: PhotoRecord
    corrected_time: datetime | None
    latitude: float | None
    longitude: float | None
    elevation: float | None
    reason: str = ""

    @property
    def matched(self) -> bool:
        return self.latitude is not None and self.longitude is not None


def _parse_timestamp(value: str | None, assume_naive_utc: bool) -> datetime | None:
    if not value:
        return None
    try:
        result = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if result.tzinfo is None:
        return result.replace(tzinfo=timezone.utc) if assume_naive_utc else None
    return result.astimezone(timezone.utc)


def read_gpx(path: Path, *, assume_naive_utc: bool = True) -> GPXTrack:
    """Read GPX 1.0/1.1 track segments; retain untimed points for map display."""
    root = ET.parse(path).getroot()
    namespace = root.tag.partition("}")[0].lstrip("{") if "}" in root.tag else ""
    if namespace and namespace not in GPX_NAMESPACES:
        raise ValueError(f"Unsupported GPX namespace: {namespace}")
    q = lambda name: f"{{{namespace}}}{name}" if namespace else name
    warnings: list[str] = []
    segments: list[tuple[TrackPoint, ...]] = []
    for segment in root.iter(q("trkseg")):
        points: list[TrackPoint] = []
        for element in segment.findall(q("trkpt")):
            try:
                lat, lon = float(element.attrib["lat"]), float(element.attrib["lon"])
                if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
                    raise ValueError
            except (KeyError, ValueError):
                warnings.append("Skipped a track point with invalid coordinates.")
                continue
            elevation = None
            ele_node = element.find(q("ele"))
            if ele_node is not None and ele_node.text:
                try:
                    value = float(ele_node.text)
                    elevation = value if math.isfinite(value) else None
                except ValueError:
                    pass
            time_node = element.find(q("time"))
            timestamp = _parse_timestamp(time_node.text if time_node is not None else None, assume_naive_utc)
            if time_node is not None and time_node.text and timestamp is None:
                warnings.append("A track point has an invalid or timezone-less timestamp and cannot be matched.")
            points.append(TrackPoint(lat, lon, elevation, timestamp))
        if points:
            segments.append(tuple(points))
    if not segments:
        raise ValueError("The GPX file contains no valid track points.")
    return GPXTrack(tuple(segments), tuple(dict.fromkeys(warnings)))


def match_photos(
    photos: list[PhotoRecord], track: GPXTrack, *, photo_utc_offset_minutes: int,
    correction_seconds: int = 0, maximum_gap_seconds: int = 300,
) -> tuple[TrackMatch, ...]:
    """Match photo timestamps to points; interpolate only inside short timed brackets."""
    if maximum_gap_seconds <= 0:
        raise ValueError("Maximum track gap must be positive.")
    offset = timezone(timedelta(minutes=photo_utc_offset_minutes))
    results = []
    for photo in photos:
        captured = photo.captured_at
        if captured is None:
            results.append(TrackMatch(photo, None, None, None, None, "No capture timestamp"))
            continue
        # Naive EXIF values are interpreted using the explicitly selected fixed UTC offset.
        photo_time = captured.replace(tzinfo=offset) if captured.tzinfo is None else captured
        corrected = (photo_time + timedelta(seconds=correction_seconds)).astimezone(timezone.utc)
        match: TrackMatch | None = None
        for segment in track.segments:
            for point in segment:
                if point.timestamp == corrected:
                    match = TrackMatch(photo, corrected, point.latitude, point.longitude, point.elevation)
                    break
            if match:
                break
            for left, right in zip(segment, segment[1:]):
                if left.timestamp is None or right.timestamp is None:
                    continue
                assert left.timestamp is not None and right.timestamp is not None
                span = (right.timestamp - left.timestamp).total_seconds()
                elapsed = (corrected - left.timestamp).total_seconds()
                if span <= 0 or span > maximum_gap_seconds or not 0 < elapsed < span:
                    continue
                ratio = elapsed / span
                elevation = None if left.elevation is None or right.elevation is None else left.elevation + ratio * (right.elevation - left.elevation)
                match = TrackMatch(photo, corrected, left.latitude + ratio * (right.latitude - left.latitude), left.longitude + ratio * (right.longitude - left.longitude), elevation)
                break
            if match:
                break
        results.append(match or TrackMatch(photo, corrected, None, None, None, "No timed track point brackets this photo (or track gap is too large)"))
    return tuple(results)
