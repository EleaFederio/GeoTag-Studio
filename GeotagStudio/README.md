# GeoTag Studio

GeoTag Studio is a Windows desktop workspace for organizing local photos and
reviewing their metadata. Its dark, keyboard-accessible PySide6 interface
includes a thumbnail library, metadata inspector, GPS coordinate browser, and
tools for verified EXIF editing, session-only batch adjustments, and CSV export.
The Post-Capture Editor creates flattened timestamp/location derivatives while
leaving the selected source files untouched.

## Requirements

- Windows 11 (Windows 10 where practical)
- Python 3.12
- The Python dependencies in `requirements.txt`

Install ExifTool to read and write complete metadata and extract embedded Sony
ARW previews. On Windows, put `exiftool.exe` in `tools/`, add it to `PATH`, or
set `GEOTAG_STUDIO_EXIFTOOL` to its full path. The metadata editor requires
ExifTool; it reports a clear error if the executable is unavailable. Pillow is
used for supported image previews and as a metadata fallback for library import.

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
python -m pytest
```

Install the test runner before running the QA suite with
`python -m pip install -r requirements-dev.txt`. The suite uses generated,
non-personal image fixtures. File-based metadata integration tests are skipped
when ExifTool is unavailable; genuine Sony ARW read/write coverage requires a
redistributable ARW fixture and an installed ExifTool executable.

Application logs are written to
`%LOCALAPPDATA%\GeoTag Studio\logs\geotag-studio.log`.

## Interface

The workspace provides Dashboard, Photo Library, GPS Map, Metadata Editor,
Date & Time, Post-Capture Editor, Batch Processing, Export Manager, Camera
Profiles, and Settings sections. Import JPG, JPEG, Sony ARW, drone DNG, TIFF, and PNG photos from
individual files or a folder, or drag local photos and folders into the gallery.
The background import reads dimensions, file sizes, camera make/model, capture dates and GPS
status; photo cards support filename/camera search, GPS filtering, and sorting
by name, date, camera or file size. ARW and DNG thumbnails use an embedded
ExifTool preview when available and Pillow cannot decode the RAW file.

Keyboard shortcuts: `Ctrl+O` imports, `Ctrl+A` selects visible library photos,
`Delete` removes the selection from the library, `Ctrl+F` focuses photo search,
and `Ctrl+Shift+E` opens the metadata exporter. Photo cards also provide a
right-click context menu.

The GPS Map page shows markers for geotagged library photos. Click the map or
enter decimal latitude/longitude, optionally set altitude in metres, then
apply the location to the selected photos. GPS writes and removals are run in
the background, create per-photo backups, and are verified by ExifTool.
Copying a location reads it from another photo; the location is not written
until you explicitly apply it. Place search and reverse address lookup are
explicit Nominatim requests, serialized to no more than one request per second.

Online maps use Leaflet and OpenStreetMap with visible attribution and request
only tiles needed for the displayed map area. GeoTag Studio does not bulk
download public OSM tiles. Offline mode can read an existing XYZ tile folder
(`z\x\y.png`, `.jpg`, `.jpeg`, or `.webp`) or a raster MBTiles database. MBTiles
are opened read-only; the application does not create or download tile sets.

The metadata inspector loads camera, exposure, image, GPS, and date fields when
a photo is selected. The editor shows original and proposed values, validates
changes, writes only fields the user changed, and verifies the result with
ExifTool. A source-file backup is created before each write under
`%LOCALAPPDATA%\GeoTag Studio\backups`; the editor can restore the newest
backup. ExifTool updates metadata without recompressing JPEG image data and
preserves unrelated metadata where the file format allows it. If a changed tag
cannot be verified, the source file is restored from its backup.

The Date & Time page previews and confirms wall-clock corrections before saving
DateTimeOriginal, CreateDate, and ModifyDate through ExifTool. It can also set
an explicit EXIF UTC offset without converting the displayed clock to UTC; GPS
date/time tags are preserved. Each changed photo is backed up and the saved
values are verified. Batch Processing runs GPS, date/time, copyright,
description, keywords, metadata copy, and GPS removal operations in the
background. It reports per-file progress, supports cancellation and retry,
and can write results to a separate output directory to preserve source files.
Removing a photo only removes it from the current library; it does not delete
the source image.
The metadata editor's **Pick GPS from map** button opens an interactive map
with the configured map source. Clicking a point fills the proposed latitude
and longitude; save it through the normal metadata confirmation and verified
write flow. The DateTimeOriginal, CreateDate, and ModifyDate fields also have
date/time pickers. They set the displayed wall-clock value directly; timezone
offsets remain separate fields and the picker does not convert timestamps to UTC.

The Post-Capture Editor uses photo metadata as its default overlay content and
supports editable date/time display, timezone text, coordinates, GPS details,
camera/exposure details, addresses, project text, and custom lines. Eight
built-in layouts and saved custom templates control font, color, translucent
background, position, map dimensions, borders, shadows, and optional PNG
watermarks. Save, edit or rename, and delete custom templates from the template
controls; deletion requires confirmation. Drag the text card or map on the live
preview to reposition it.
The renderer automatically moves or reduces the mini map when it would overlap
the photo details card.
The map is a static, attributed image composed from the configured OSM or
offline XYZ/MBTiles tile source; choosing a location on GPS Map changes only
the visible overlay. Export opens a preview/confirmation dialog and writes
JPEG or PNG derivatives to a separate folder. Batch exports run in a worker,
disambiguate duplicate names, and report per-file failures. Metadata copying
requires ExifTool and verifies the copied camera, date/time, and GPS fields.
Sony ARW and DNG output is rendered from an embedded preview when available;
the RAW original is never modified. Without ExifTool, enable metadata-free
export to render the image only.

## Windows desktop distribution

Release builds target 64-bit Python 3.12 on Windows. Install Python 3.12,
Inno Setup 6, then create a build environment and install `requirements-build.txt`.
From PowerShell at the project root run:

```powershell
py -3.12 -m venv .venv-build
.\.venv-build\Scripts\python.exe -m pip install -r requirements-build.txt
.\packaging\build_windows.ps1
```

The PyInstaller onedir payload is written to `dist/GeoTagStudio/`; Inno Setup
writes `dist/GeoTagStudio-Setup.exe`. The build verifies Qt WebEngine's process,
resource packs and locales, Leaflet, styles, icons, first-run settings, license
notices, and the complete ExifTool Windows runtime. The installer creates
Start Menu and desktop shortcuts and an uninstaller. It installs program files
under Program Files; QSettings remain in the user's registry hive, and photos,
exports, logs, history, and backups remain in user-selected folders or
`%LOCALAPPDATA%`. It does not delete user data during uninstall.

On a clean Windows machine without Python, run
`packaging/smoke_test_installed.ps1 -InstallerPath <path-to-setup.exe>` from an
elevated PowerShell window. It checks installation, app startup, bundled
ExifTool, uninstaller, and Start Menu shortcut without invoking Python. Also
manually use generated sample photos to exercise metadata editing, GPS writing,
and batch export; verify settings and backup folders survive an upgrade and
uninstall. Windows 10 compatibility remains unverified until this acceptance
procedure passes on Windows 10.
