# PyInstaller onedir build. PySide6's PyInstaller hooks collect Qt plugins,
# QtWebEngineProcess, WebEngine .pak files, and locales for imported modules.
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent.parent
ICON = ROOT / "resources" / "icons" / "geotag-studio.ico"

datas = [
    (str(ROOT / "resources"), "resources"),
    (str(ROOT / "tools" / "exiftool.exe"), "tools"),
    (str(ROOT / "tools" / "exiftool_files"), "tools/exiftool_files"),
]

analysis = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebChannel",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="GeoTagStudio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(ICON),
)
coll = COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    name="GeoTagStudio",
)
