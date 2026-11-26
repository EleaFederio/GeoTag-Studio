"""Application entry point for GeoTag Studio."""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from app.main_window import MainWindow
from app.ui.map_panel import register_map_url_scheme
from app.runtime_paths import resource_path


def _configure_logging() -> None:
    """Configure a rotating log file in the user's local application data."""
    app_data = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "GeoTag Studio"
    log_directory = app_data / "logs"
    log_directory.mkdir(parents=True, exist_ok=True)

    handler = RotatingFileHandler(
        log_directory / "geotag-studio.log",
        maxBytes=2_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[handler],
    )


def main() -> int:
    """Create and run the GeoTag Studio application."""
    application: QApplication | None = None
    try:
        _configure_logging()
        logging.info("Starting GeoTag Studio")

        register_map_url_scheme()
        application = QApplication(sys.argv)
        application.setApplicationName("GeoTag Studio")
        application.setOrganizationName("GeoTag Studio")
        application.setWindowIcon(QIcon(str(resource_path("resources/icons/geotag-studio.ico"))))

        window = MainWindow()
        window.show()
        return application.exec()
    except Exception as error:
        logging.exception("GeoTag Studio could not start")
        message = f"The application could not start.\n\n{error}"
        if application is not None:
            QMessageBox.critical(None, "GeoTag Studio", message)
        else:
            print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
