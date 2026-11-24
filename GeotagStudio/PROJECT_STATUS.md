# GeoTag Studio Project Status

Inspection date: 2026-11-24

## Completed modules

- **Application shell and interface:** PySide6 entry point, dashboard, navigation, settings, keyboard shortcuts, stylesheet, and rotating local log setup are implemented.
- **Photo library:** Imports JPG/JPEG, Sony ARW, TIFF, and PNG; validates supported files; reads metadata through ExifTool with Pillow fallback; creates thumbnails; supports folder/file/drop import, search, sorting, GPS filtering, selection, and session-only removal.
- **Metadata inspection and editing:** Inspector and editor cover camera, exposure, image, GPS, and date fields. `MetadataService` validates changes, backs up source files, writes only changed tags, checks for stale edits, reads values back, and restores the source bytes after a failed/unverified write. Backup restore is implemented.
- **Photo date/time editor:** The Date & Time page supports signed hour/minute/second corrections or setting all three EXIF timestamps to a chosen wall-clock value. It previews original and corrected timestamps for every selected photo, asks for confirmation, updates explicit EXIF timezone offset fields when requested, and preserves GPS timestamps. Confirmed changes use `MetadataService` backups and verification.
- **GPS editor and map:** Decimal coordinate validation, map selection, manual entry, optional altitude, search/reverse geocoding, copy-from-photo, marker selection, and GPS apply/remove actions are wired. Per-photo GPS operations run in background workers.
- **Map integration:** Local Leaflet assets are served through a custom `geotag://` URL scheme. A `QWebChannel` object named `gpsBridge` is registered before loading the page. JavaScript calls `mapReady`, `coordinatesSelected`, `photoSelected`, and `mapCenterChanged`; Python calls map functions with `runJavaScript`. Online OSM tiles and local XYZ/MBTiles sources are implemented.
- **Other current tools:** CSV export, camera summary/filtering, and a session-only batch GPS page are implemented in the main window.
- **Tests:** Unit tests cover import, ExifTool argument handling, metadata service validation/backup/verification using a substitute, GPS editor behavior, date/time correction and EXIF offset mapping, UI flows, tile providers, and a WebChannel bridge integration path.

## Incomplete modules

- `app/database.py` is a placeholder. The application currently has no SQLite persistence; photo-library state and edits that are described as session-only are not restored between runs.
- `app/batch_processor.py` is a placeholder. Batch workflows are implemented directly in `main_window.py`; the Batch Processing page changes in-memory GPS values only. The GPS Map page has the separate, file-writing batch flow.
- `app/metadata_editor.py` is a placeholder; the active editor is implemented in `app/services/metadata_service.py` and `app/ui/metadata_editor_dialog.py`.
- Packaging and release setup are absent: `installer/`, `output/`, and `tools/` contain only `.gitkeep`; there is no PyInstaller spec/build script, Inno Setup script, or bundled ExifTool binary.
- Camera Profiles currently summarizes camera models in the library; it is not a configurable camera-profile editor.

## Known bugs and risks

- **Real metadata writes are not verified in this checkout.** The write path invokes ExifTool and reloads metadata for verification, but there is no discoverable `exiftool.exe` in the inspected environment. The metadata service tests use an in-memory fake, so they cannot confirm ExifTool's real tag/group behavior across JPG, ARW, TIFF, and PNG.
- **The development interpreter does not match the target.** The checked-in `.venv` reports Python 3.14.2, while the project specifies Python 3.12. Compatibility and packaging on the target Python version remain unconfirmed.
- **No production bundling configuration exists.** The map assets are addressed relative to the repository, and no PyInstaller configuration was found to ensure those assets and Qt WebEngine resources are included in a frozen app.
- **Two different batch GPS behaviors may confuse users.** The Batch Processing page explicitly changes only session state, while GPS Map writes metadata to the selected files with backups. README currently calls batch adjustments session-only; clarify the product behavior before extending either path.
- **Persistence requirement is unmet.** SQLite is in the project specification, but no database schema or persistence layer is implemented.
- The map integration test exercises loading and bridge delivery, but it directly calls `gpsBridge.coordinatesSelected`; it does not synthesize an actual Leaflet click/drag or prove remote OSM access. OSM and Nominatim require network connectivity.
- The full unittest suite ran: 55 tests, 54 passed, and the existing Leaflet/WebChannel integration test failed because the direct `gpsBridge.coordinatesSelected` call did not reach Python in that run. The six new date/time correction and offset mapping tests all passed. The remaining failure is in the map integration path, not the date/time feature.

## Dependencies and imports

- `requirements.txt` declares PySide6, its Addons and WebEngine packages, and Pillow. These match the current imports found in the application and tests; geocoding uses Python's standard library.
- ExifTool is an external executable, not a Python dependency. It is not present in `tools/` or discoverable on PATH in the inspected environment. It is required for complete metadata handling, Sony ARW previews, and all metadata writes.
- PyInstaller and Inno Setup are not configured or declared. They are needed for the specified distribution workflow, not for running from source.
- The project requests Python 3.12, but only the checked-in Python 3.14.2 virtual environment was confirmed. A clean Python 3.12 dependency/import check remains outstanding.

## GPS and WebChannel findings

- The Python-to-JavaScript and JavaScript-to-Python bridge wiring is coherent: the page loads `qwebchannel.js`, creates `QWebChannel(qt.webChannelTransport, ...)`, and connects to the registered `gpsBridge`; `MapPanel` waits for `mapReady` before sending photos or map commands. An integration test exercises page load, bridge event delivery, and a local tile request.
- Applying GPS from the GPS Map page calls `GPSCoordinates.to_metadata_changes()`, then `MetadataService.write()`. The service maps signed coordinates to absolute EXIF numeric values plus N/S and E/W references, writes with ExifTool, reloads metadata, and checks expected normalized coordinates. It also backs up the file first and restores it if writing or verification fails. GPS removal clears EXIF and supported XMP GPS tags and verifies the exposed GPS fields are empty.
- Existing GPS tests prove service logic against a fake ExifTool, not a real image. Real-format read/write/verify behavior still needs an integration pass with ExifTool installed and representative sample files.

## Recommended next development steps

1. Investigate the currently failing Leaflet/WebChannel integration test and rerun the suite on the target Python 3.12 environment.
2. Install or provision a known ExifTool version, then perform real read/write/read-back checks on representative JPG, TIFF, PNG, and Sony ARW files. Confirm GPS references, altitude sign, GPS removal, and preservation of unrelated metadata.
3. Decide and document whether the Batch Processing page should remain session-only or use the verified file-writing GPS path; make the UI labels and README consistent.
4. Implement SQLite persistence for the library/session data if persistence remains in scope, with a migration/versioning plan.
5. Add reproducible PyInstaller configuration that includes Leaflet assets, Qt WebEngine resources, styles, and the chosen ExifTool distribution; then add the Inno Setup installer and verify on Windows 11.
6. Extend map integration coverage to exercise actual Leaflet map input and confirm offline behavior; keep online OSM/Nominatim checks conditional on network availability.
