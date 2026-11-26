"""Check the PyInstaller folder for essential offline runtime assets."""

from __future__ import annotations

import argparse
from pathlib import Path


REQUIRED_FILES = (
    Path("GeoTagStudio.exe"),
    Path("_internal/resources/maps/index.html"),
    Path("_internal/resources/maps/leaflet/leaflet.js"),
    Path("_internal/resources/maps/leaflet/LICENSE"),
    Path("_internal/resources/styles/app.qss"),
    Path("_internal/resources/icons/geotag-studio.ico"),
    Path("_internal/resources/config/default-settings.json"),
    Path("_internal/resources/licenses/THIRD_PARTY_NOTICES.txt"),
    Path("_internal/resources/licenses/Python-LICENSE.txt"),
    Path("_internal/resources/licenses/Pillow-LICENSE.txt"),
    Path("_internal/tools/exiftool.exe"),
    Path("_internal/tools/exiftool_files/exiftool.pl"),
    Path("_internal/tools/exiftool_files/LICENSE"),
)


def missing_distribution_files(directory: Path) -> list[Path]:
    """Return missing paths and essential Qt WebEngine runtime components."""
    directory = Path(directory)
    missing = [relative for relative in REQUIRED_FILES if not (directory / relative).is_file()]
    internal = directory / "_internal"
    if not any(internal.rglob("QtWebEngineProcess.exe")):
        missing.append(Path("_internal/**/QtWebEngineProcess.exe"))
    if not any(internal.rglob("qtwebengine_resources.pak")):
        missing.append(Path("_internal/**/qtwebengine_resources.pak"))
    if not any(internal.rglob("qtwebengine_locales")):
        missing.append(Path("_internal/**/qtwebengine_locales/"))
    return missing


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="PyInstaller onedir output folder")
    arguments = parser.parse_args()
    missing = missing_distribution_files(arguments.directory)
    if missing:
        for relative in missing:
            print(f"MISSING: {arguments.directory / relative}")
        return 1
    print(f"Distribution payload verified: {arguments.directory}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
