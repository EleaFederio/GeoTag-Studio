# GeoTag Studio

GeoTag Studio is a Windows desktop workspace for organizing local photos and
reviewing their metadata. Its dark, keyboard-accessible PySide6 interface
includes a thumbnail library, metadata inspector, GPS coordinate browser, and
tools for session-only metadata adjustments and CSV export.

## Requirements

- Windows 11 (Windows 10 where practical)
- Python 3.12
- The Python dependencies in `requirements.txt`

Install ExifTool to read complete metadata and extract embedded Sony ARW
previews. On Windows, put `exiftool.exe` in `tools/`, add it to `PATH`, or set
`GEOTAG_STUDIO_EXIFTOOL` to its full path. Pillow is used for supported image
previews and as a metadata fallback when ExifTool is unavailable; the import
status reports that fallback.

## Set up

Open PowerShell in this directory and run:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

## Run and test

```powershell
python main.py
python -m unittest discover -s tests -v
```

Application logs are written to
`%LOCALAPPDATA%\GeoTag Studio\logs\geotag-studio.log`.

## Interface

The workspace provides Dashboard, Photo Library, GPS Map, Metadata Editor,
Date & Time, Batch Processing, Export Manager, Camera Profiles, and Settings
sections. Import JPG, JPEG, ARW, TIFF, and PNG photos from individual files or
a folder, or drag local photos and folders into the gallery. The background
import reads dimensions, file sizes, camera make/model, capture dates and GPS
status; photo cards support filename/camera search, GPS filtering, and sorting
by name, date, camera or file size. ARW thumbnails use an embedded ExifTool
preview when available.

Keyboard shortcuts: `Ctrl+O` imports, `Ctrl+A` selects visible library photos,
`Delete` removes the selection from the library, `Ctrl+F` focuses photo search,
and `Ctrl+Shift+E` opens the metadata exporter. Photo cards also provide a
right-click context menu.

**Metadata edits are currently session-only.** GPS, date, and description
changes are reflected in the current workspace and CSV exports; this scaffold
does not write EXIF back to image files. Removing a photo only removes it from
the current library. Original image files are not changed or deleted.
