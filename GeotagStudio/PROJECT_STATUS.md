# GeoTag Studio Project Status

Inspection date: 2026-11-24

## Completed modules

- **Application shell and interface:** PySide6 entry point, dashboard, navigation, settings, keyboard shortcuts, stylesheet, and rotating local log setup are implemented.
- **Photo library:** Imports JPG/JPEG, Sony ARW, TIFF, and PNG; validates supported files; reads metadata through ExifTool with Pillow fallback; creates thumbnails; supports folder/file/drop import, search, sorting, GPS filtering, selection, and session-only removal.
- **Metadata inspection and editing:** Inspector and editor cover camera, exposure, image, GPS, and date fields. `MetadataService` validates changes, backs up source files, writes only changed tags, checks for stale edits, reads values back, and restores the source bytes after a failed/unverified write. Backup restore is implemented.
- **Photo date/time editor:** The Date & Time page supports signed hour/minute/second corrections or setting all three EXIF timestamps to a chosen wall-clock value. It previews original and corrected timestamps for every selected photo, asks for confirmation, updates explicit EXIF timezone offset fields when requested, and preserves GPS timestamps. Confirmed changes use `MetadataService` backups and verification.
- **GPS editor and map:** Decimal coordinate validation, map selection, manual entry, optional altitude, search/reverse geocoding, copy-from-photo, marker selection, and GPS apply/remove actions are wired. Per-photo GPS operations run in background workers.
- **Map integration:** Local Leaflet assets are served through a custom `geotag://` URL scheme. A `QWebChannel` object named `gpsBridge` is registered before loading the page. JavaScript calls `mapReady`, `coordinatesSelected`, `photoSelected`, and `mapCenterChanged`; Python calls map functions with `runJavaScript`. Online OSM tiles and local XYZ/MBTiles sources are implemented.
- **Batch processing:** `BatchProcessor` and a `QRunnable` worker apply GPS (shared or per photo), date/time correction, copyright, description, keywords, metadata copy, GPS removal, and output-directory copies. Work is performed per file using `MetadataService`; the UI reports progress, success/failure counts, supports cooperative cancellation and retry, prevents retrying files during an active import or metadata operation, logs per-file outcomes, and exports a CSV error report.
- **GPX track geotagging:** The GPS Map page can load GPX 1.0/1.1 track segments, display tracks and reviewed proposed positions on Leaflet, interpret timezone-less GPX values as UTC by the GPX convention, configure a fixed photo UTC offset and signed photo-time correction, and interpolate only between adjacent timed points within a configurable gap. The preview identifies unmatched photos; only confirmed matched photos are written through the existing backed-up and read-back-verified metadata service. Process an entire folder by importing that folder into the library and using the GPX tool with no photo selection.
- **Camera Profile Manager:** Built-in profiles identify Sony A7 III/A7 IV/A7R and A6000 families, A6400/A6700, and Canon, Nikon, Fujifilm, Panasonic, and Olympus cameras from existing EXIF make/model values. Profiles show ExifTool's supported maker-note family, camera RAW family, and GeoTag Studio import extensions. Custom profiles persist in QSettings and can include model aliases and RAW extensions. Profile selection filters photos and displays actual imported make/model, lens, ISO, aperture, shutter, and focal-length values; it does not change EXIF. Camera fields remain editable only through the existing explicit metadata editor. Maker-note data is not exposed as a writable profile field.
- **Other current tools:** CSV metadata export and camera summary/filtering.
- **Tests:** Unit tests cover import, ExifTool argument handling, metadata service validation/backup/verification using a substitute, GPS editor behavior, date/time correction, batch cancellation/retry/output copy, UI flows, tile providers, and a WebChannel bridge integration path.

## Incomplete modules

- `app/database.py` is a placeholder. The application currently has no SQLite persistence; photo-library state and edits that are described as session-only are not restored between runs.
- `app/metadata_editor.py` is a placeholder; the active editor is implemented in `app/services/metadata_service.py` and `app/ui/metadata_editor_dialog.py`.
- Packaging and release setup are absent: `installer/`, `output/`, and `tools/` contain only `.gitkeep`; there is no PyInstaller spec/build script, Inno Setup script, or bundled ExifTool binary.
- GeoTag Studio currently imports JPG/JPEG, TIFF, PNG, and Sony ARW only. Other listed camera RAW families (for example CR3, NEF, RAF, RW2, and ORF) are shown as profile references but are not currently import formats.
- GPX matching currently operates on photos already imported into the library; the folder workflow relies on the existing folder import rather than scanning a new folder from the GPX dialog. Photo times without EXIF timezone metadata are interpreted only according to the explicit fixed UTC offset selection (default UTC); camera-local timezone/DST history cannot be inferred from EXIF alone.

## Known bugs and risks

- **Real metadata writes are not verified in this checkout.** The write path invokes ExifTool and reloads metadata for verification, but there is no discoverable `exiftool.exe` in the inspected environment. The metadata service tests use an in-memory fake, so they cannot confirm ExifTool's real tag/group behavior across JPG, ARW, TIFF, and PNG.
- **The development interpreter does not match the target.** The checked-in `.venv` reports Python 3.14.2, while the project specifies Python 3.12. Compatibility and packaging on the target Python version remain unconfirmed.
- **No production bundling configuration exists.** The map assets are addressed relative to the repository, and no PyInstaller configuration was found to ensure those assets and Qt WebEngine resources are included in a frozen app.
- GPS batch changes are available in both the Batch Processing workflow and the focused GPS Map editor; both use verified metadata writes with backups.
- **Persistence requirement is unmet.** SQLite is in the project specification, but no database schema or persistence layer is implemented.
- The map integration test exercises loading and bridge delivery, but it directly calls `gpsBridge.coordinatesSelected`; it does not synthesize an actual Leaflet click/drag or prove remote OSM access. OSM and Nominatim require network connectivity.
- In this managed environment, GUI test execution is constrained: the existing `test_main_window` suite could not complete because tests write fixtures to the user temporary directory (access denied) and Qt WebEngine emitted an access denied fatal error. The isolated GPX service tests pass; GUI behavior still needs a run in the normal Windows development environment.
- The full unittest suite most recently ran 63 tests: 62 passed, and the existing Leaflet/WebChannel integration test failed because its direct `gpsBridge.coordinatesSelected` call did not reach Python. All date/time and batch processor tests passed; the remaining failure is in the map integration path. A subsequent focused run of the eight processor tests and batch UI job-building test passed (9 tests).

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
3. Exercise cancellation, retry, and error-report export through the live batch UI with a large photo set; the processor unit tests cover the worker and per-file accounting.
4. Implement SQLite persistence for the library/session data if persistence remains in scope, with a migration/versioning plan.
5. Add reproducible PyInstaller configuration that includes Leaflet assets, Qt WebEngine resources, styles, and the chosen ExifTool distribution; then add the Inno Setup installer and verify on Windows 11.
6. Extend map integration coverage to exercise actual Leaflet map input and confirm offline behavior; keep online OSM/Nominatim checks conditional on network availability.
7. Validate GPX writes with ExifTool on representative JPG, TIFF, PNG, and ARW photos, then exercise a large imported folder and timezone/DST edge cases on the target Python 3.12/Windows 11 environment.
8. Validate camera profile detection and MakerNotes retention against real sample photos from each supported manufacturer and confirm behavior with the target ExifTool build.
