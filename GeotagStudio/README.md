# GeoTag Studio

GeoTag Studio is a Windows desktop workspace for organizing photos and editing
location and metadata. The initial project scaffold provides the application
shell and navigation; photo import, map display, metadata editing, and batch
processing are planned for subsequent implementation.

## Requirements

- Windows 11 (Windows 10 where practical)
- Python 3.12
- The Python dependencies in `requirements.txt`

ExifTool will be used by the metadata services when those features are added.
It is an external executable and is not installed by `pip`.

## Set up

From this directory, open PowerShell and run:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

## Run

```powershell
python main.py
```

The application writes a rotating log to
`%LOCALAPPDATA%\GeoTag Studio\logs\geotag-studio.log`.

## Tests

```powershell
python -m unittest discover -s tests -v
```

## Project layout

- `app/`: application window and future photo, metadata, GPS, batch, and SQLite
  components.
- `app/services/`: integrations with ExifTool, Pillow, and map resources.
- `app/ui/`: reusable Qt widgets.
- `resources/`: application styles, icons, and map assets.
- `tools/`: development and packaging utilities.
- `backups/`: automatic backups (kept out of version control).
- `output/`: generated files (kept out of version control).
- `tests/`: unit tests.
- `installer/`: Windows installer assets.

