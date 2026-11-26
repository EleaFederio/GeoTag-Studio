"""Safe flattened-photo export with optional ExifTool metadata preservation."""

from __future__ import annotations

import logging
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from PIL import Image

from app.post_capture import OverlayOptions
from app.services.image_renderer import ImageRenderer, MapProvider
from app.services.metadata_service import MetadataDocument, MetadataError, MetadataService

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ExportOptions:
    output_directory: Path
    image_format: str = "JPEG"
    quality: int = 94
    max_dimension: int | None = None
    preserve_metadata: bool = True
    filename_suffix: str = "_geotag"

    @property
    def extension(self) -> str:
        return ".png" if self.image_format.upper() == "PNG" else ".jpg"


@dataclass(slots=True)
class ExportOutcome:
    source: Path
    destination: Path | None
    message: str


class PostCaptureExportService:
    """Render new image files; never mutate or overwrite the selected source."""

    _PRESERVED_FIELDS = (
        "camera_make", "camera_model", "camera_serial", "lens_make", "lens_model",
        "iso", "aperture", "shutter_speed", "exposure_compensation", "focal_length",
        "flash", "image_description", "artist", "copyright", "keywords",
        "gps_latitude", "gps_longitude", "gps_altitude", "gps_direction",
        "gps_date_stamp", "gps_time_stamp", "datetime_original", "create_date",
        "modify_date", "offset_time_original", "offset_time_digitized", "offset_time",
    )

    def __init__(self, metadata_service: MetadataService, renderer: ImageRenderer | None = None) -> None:
        self.metadata_service = metadata_service
        self.renderer = renderer or ImageRenderer(metadata_service.exiftool)

    def export_one(
        self,
        source: Path,
        options: ExportOptions,
        overlay: OverlayOptions,
        *,
        metadata_values: Mapping[str, object] | None = None,
        map_provider: MapProvider | None = None,
        logo: Image.Image | None = None,
        output_name: str | None = None,
    ) -> ExportOutcome:
        source = Path(source)
        if not source.is_file():
            raise FileNotFoundError(f"Source photo does not exist: {source}")
        if options.image_format.upper() not in {"JPEG", "JPG", "PNG"}:
            raise ValueError("Choose JPEG or PNG output.")
        options.output_directory.mkdir(parents=True, exist_ok=True)
        try:
            document = self.metadata_service.load(source)
            current_values: Mapping[str, object] = document.values
        except MetadataError:
            if options.preserve_metadata:
                raise
            current_values = metadata_values or {}
        if metadata_values:
            current_values = {**current_values, **metadata_values}

        name = output_name or f"{source.stem}{options.filename_suffix}{options.extension}"
        destination = self._available_output(options.output_directory / name, source)
        temporary = destination.with_name(f".{destination.stem}.{uuid.uuid4().hex}.tmp{destination.suffix}")
        try:
            frame = self.renderer.render(
                source, current_values, overlay, map_provider=map_provider,
                logo=logo, max_dimension=options.max_dimension,
            )
            output_image = frame.image
            if options.image_format.upper() in {"JPEG", "JPG"}:
                if output_image.mode == "RGBA":
                    flattened = Image.new("RGB", output_image.size, "white")
                    flattened.paste(output_image, mask=output_image.getchannel("A"))
                    output_image = flattened
                else:
                    output_image = output_image.convert("RGB")
                output_image.save(temporary, format="JPEG", quality=max(1, min(100, options.quality)), optimize=True)
            else:
                output_image.save(temporary, format="PNG", optimize=True)

            if options.preserve_metadata:
                self.metadata_service.exiftool.copy_metadata(source, temporary)
                self._verify_preserved_metadata(source, temporary)
            os.replace(temporary, destination)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        return ExportOutcome(source, destination, "Rendered derivative saved; source file remains unchanged.")

    def _verify_preserved_metadata(self, source: Path, destination: Path) -> None:
        original = self.metadata_service.load(source)
        copied = self.metadata_service.load(destination)
        differences = [
            key for key in self._PRESERVED_FIELDS
            if original.values.get(key, "") and copied.values.get(key, "") != original.values.get(key, "")
        ]
        if differences:
            names = ", ".join(differences[:8])
            raise MetadataError(f"Metadata readback differs for {names}; export was not finalized.")

    @staticmethod
    def _available_output(candidate: Path, source: Path) -> Path:
        source_key = str(source.resolve()).casefold()
        path = candidate
        index = 2
        while path.exists() or str(path.resolve()).casefold() == source_key:
            path = candidate.with_name(f"{candidate.stem}_{index}{candidate.suffix}")
            index += 1
        return path
