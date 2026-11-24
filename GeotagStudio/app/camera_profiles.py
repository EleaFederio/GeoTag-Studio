"""Camera profile catalog and EXIF model identification helpers."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from typing import Iterable

from app.photo_manager import SUPPORTED_EXTENSIONS

MAKER_NOTE_GROUPS = {
    "canon": "Canon",
    "fujifilm": "FujiFilm",
    "nikon": "Nikon",
    "olympus": "Olympus",
    "panasonic": "Panasonic",
    "sony": "Sony",
}


@dataclass(frozen=True, slots=True)
class CameraProfile:
    profile_id: str
    manufacturer: str
    model: str
    exif_models: tuple[str, ...] = ()
    camera_raw_formats: tuple[str, ...] = ()
    custom: bool = False

    @property
    def maker_note_group(self) -> str | None:
        return MAKER_NOTE_GROUPS.get(self.manufacturer.casefold())

    @property
    def application_formats(self) -> tuple[str, ...]:
        return tuple(sorted(SUPPORTED_EXTENSIONS))

    def matches(self, make: str, model: str) -> bool:
        make_text, model_text = make.casefold(), model.casefold()
        if make_text and self.manufacturer.casefold() not in make_text:
            return False
        if not self.exif_models:
            return True
        if self.exif_models:
            return any(alias.casefold() in model_text for alias in self.exif_models)
        return self.model.casefold() in model_text


def builtin_profiles() -> tuple[CameraProfile, ...]:
    """Profiles for requested models and manufacturer-level fallback profiles."""
    return (
        CameraProfile("sony-a7m3", "Sony", "A7 III", ("ILCE-7M3",), ("ARW",)),
        CameraProfile("sony-a7m4", "Sony", "A7 IV", ("ILCE-7M4",), ("ARW",)),
        CameraProfile("sony-a7r", "Sony", "A7R series", ("ILCE-7RM",), ("ARW",)),
        CameraProfile("sony-a6000", "Sony", "A6000 series", ("ILCE-6000", "ILCE-6100", "ILCE-6300", "ILCE-6500", "ILCE-6600"), ("ARW",)),
        CameraProfile("sony-a6400", "Sony", "A6400", ("ILCE-6400",), ("ARW",)),
        CameraProfile("sony-a6700", "Sony", "A6700", ("ILCE-6700",), ("ARW",)),
        CameraProfile("canon", "Canon", "Canon cameras", (), ("CR2", "CR3")),
        CameraProfile("nikon", "Nikon", "Nikon cameras", (), ("NEF", "NRW")),
        CameraProfile("fujifilm", "Fujifilm", "Fujifilm cameras", (), ("RAF",)),
        CameraProfile("panasonic", "Panasonic", "Panasonic cameras", (), ("RW2",)),
        CameraProfile("olympus", "Olympus", "Olympus cameras", (), ("ORF",)),
    )


def custom_profiles_from_json(value: str) -> tuple[CameraProfile, ...]:
    """Load user profiles defensively from a QSettings JSON string."""
    try:
        raw = json.loads(value or "[]")
    except (TypeError, json.JSONDecodeError):
        return ()
    if not isinstance(raw, list):
        return ()
    profiles = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        manufacturer = str(item.get("manufacturer", "")).strip()
        model = str(item.get("model", "")).strip()
        profile_id = str(item.get("profile_id", "")).strip()
        if not (manufacturer and model and profile_id):
            continue
        profiles.append(CameraProfile(
            profile_id, manufacturer, model,
            tuple(str(alias) for alias in item.get("exif_models", []) if str(alias).strip()),
            tuple(str(ext).upper().lstrip(".") for ext in item.get("camera_raw_formats", []) if str(ext).strip()),
            True,
        ))
    return tuple(profiles)


def custom_profiles_to_json(profiles: Iterable[CameraProfile]) -> str:
    """Serialize custom profiles for persistent settings storage."""
    return json.dumps([asdict(profile) for profile in profiles if profile.custom], ensure_ascii=False)


def detect_camera_profile(make: str, model: str, custom: Iterable[CameraProfile] = ()) -> CameraProfile | None:
    """Find the most specific requested or custom profile matching EXIF values."""
    profiles = (*custom, *builtin_profiles())
    matching = [profile for profile in profiles if profile.matches(make, model)]
    if not matching:
        return None
    return min(matching, key=lambda profile: (not bool(profile.exif_models), -max(map(len, profile.exif_models), default=0)))


def normalize_camera_formats(value: str) -> tuple[str, ...]:
    """Parse comma/space separated camera RAW extensions for a custom profile."""
    values = re.split(r"[,;\s]+", value.strip())
    return tuple(dict.fromkeys(item.upper().lstrip(".") for item in values if item))
