"""Resolve installed resources and seed first-run settings for frozen builds."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Protocol


class SettingsStore(Protocol):
    def contains(self, key: str) -> bool: ...

    def setValue(self, key: str, value: object) -> None: ...


def application_root() -> Path:
    """Return the source root or PyInstaller's bundled data root."""
    frozen_root = getattr(sys, "_MEIPASS", None)
    if frozen_root:
        return Path(frozen_root).resolve()
    return Path(__file__).resolve().parents[1]


def resource_path(relative_path: str | Path) -> Path:
    """Resolve an app resource in both source and PyInstaller onedir layouts."""
    return application_root() / relative_path


def apply_packaged_defaults(
    settings: SettingsStore,
    defaults_path: Path | None = None,
) -> dict[str, object]:
    """Seed missing preferences while preserving values across upgrades."""
    source = defaults_path or resource_path("resources/config/default-settings.json")
    with source.open("r", encoding="utf-8") as stream:
        defaults = json.load(stream)
    if not isinstance(defaults, dict):
        raise ValueError("The packaged default settings file must contain a JSON object.")
    applied: dict[str, object] = {}
    for key, value in defaults.items():
        if not isinstance(key, str) or not key:
            raise ValueError("Default setting names must be non-empty strings.")
        if not settings.contains(key):
            settings.setValue(key, value)
            applied[key] = value
    return applied
