from __future__ import annotations

import json
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from app.runtime_paths import apply_packaged_defaults, resource_path

_VERIFIER_SPEC = spec_from_file_location(
    "geotag_distribution_verifier", resource_path("packaging/verify_distribution.py")
)
assert _VERIFIER_SPEC is not None and _VERIFIER_SPEC.loader is not None
_VERIFIER = module_from_spec(_VERIFIER_SPEC)
_VERIFIER_SPEC.loader.exec_module(_VERIFIER)
REQUIRED_FILES = _VERIFIER.REQUIRED_FILES
missing_distribution_files = _VERIFIER.missing_distribution_files


class _Settings:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def contains(self, key: str) -> bool:
        return key in self.values

    def setValue(self, key: str, value: object) -> None:
        self.values[key] = value


def test_packaged_defaults_seed_new_settings_and_preserve_user_values(tmp_path: Path):
    defaults = tmp_path / "defaults.json"
    defaults.write_text(json.dumps({"theme": "dark", "map_source": "online", "auto": True}))
    settings = _Settings({"theme": "light"})
    applied = apply_packaged_defaults(settings, defaults)
    assert applied == {"map_source": "online", "auto": True}
    assert settings.values == {"theme": "light", "map_source": "online", "auto": True}


def test_source_resource_paths_resolve_existing_runtime_assets():
    assert resource_path("resources/maps/index.html").is_file()
    assert resource_path("resources/config/default-settings.json").is_file()


def test_frozen_resource_paths_use_pyinstaller_runtime_root(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert resource_path("resources/maps/index.html") == tmp_path / "resources/maps/index.html"


def test_distribution_verifier_checks_required_runtime_payload(tmp_path: Path):
    assert missing_distribution_files(tmp_path)
    for relative in REQUIRED_FILES:
        file_path = tmp_path / relative
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_bytes(b"generated packaging-test file")
    internal = tmp_path / "_internal"
    for filename in ("QtWebEngineProcess.exe", "qtwebengine_resources.pak"):
        (internal / filename).write_bytes(b"generated packaging-test file")
    (internal / "translations" / "qtwebengine_locales").mkdir(parents=True)
    assert missing_distribution_files(tmp_path) == []


def test_inno_script_creates_shortcuts_and_never_removes_user_data():
    installer = (resource_path("installer/GeoTagStudio.iss")).read_text(encoding="utf-8")
    assert "[UninstallDelete]" not in installer
    assert "{autoprograms}\\GeoTag Studio" in installer
    assert "{autodesktop}\\GeoTag Studio" in installer
    assert "UsePreviousAppDir=yes" in installer
    assert "LicenseFile=" in installer


def test_pyinstaller_spec_includes_app_resources_exiftool_and_webengine_imports():
    spec = resource_path("packaging/geotag_studio.spec").read_text(encoding="utf-8")
    assert '(str(ROOT / "resources"), "resources")' in spec
    assert '"tools/exiftool_files"' in spec
    assert '"PySide6.QtWebEngineWidgets"' in spec
    assert 'console=False' in spec
    assert 'icon=str(ICON)' in spec
