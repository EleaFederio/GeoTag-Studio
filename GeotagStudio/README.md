# GeoTag Studio

GeoTag Studio is a Windows desktop workspace for organizing local photos and
reviewing their metadata. Its dark, keyboard-accessible PySide6 interface
includes a thumbnail library, metadata inspector, GPS coordinate browser, and
tools for verified EXIF editing, session-only batch adjustments, and CSV export.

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
