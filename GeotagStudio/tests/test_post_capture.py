from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest
from PIL import Image
from PIL import ImageChops

from app.post_capture import OverlayOptions, apply_template
from app.services.image_renderer import ImageRenderer
from app.services.metadata_service import MetadataError
from app.services.exiftool_service import ExifToolError, ExifToolService
from app.services.post_capture_export import ExportOptions, PostCaptureExportService


class _NoMetadataService:
    """Metadata-free test double: export must not require or invent EXIF."""

    exiftool = None

    def load(self, path: Path):
        raise MetadataError("ExifTool is not configured")


def _image(path: Path, size=(900, 600)) -> None:
    Image.new("RGB", size, (25, 80, 130)).save(path, format="JPEG")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_overlay_lines_use_explicit_values_and_do_not_infer_gps():
    options = OverlayOptions(show_date=True, show_time=True, show_coordinates=True,
                             show_map=True, show_timezone=True)
    options.display_overrides.update({"date": "2025-01-02", "time": "03:04:05", "timezone": "+08:00"})
    lines = ImageRenderer.overlay_lines({"datetime_original": "2024:02:03 04:05:06"}, options)
    assert lines == ["2025-01-02", "03:04:05", "UTC +08:00", "GPS location unavailable"]


def test_renderer_keeps_photo_dimensions_and_marks_only_supplied_coordinates(tmp_path: Path):
    source = tmp_path / "generated.jpg"
    _image(source)
    options = OverlayOptions(show_date=True, show_map=True)
    calls = []

    def map_provider(lat, lon, zoom, width, height):
        calls.append((lat, lon, zoom))
        return Image.new("RGB", (width, height), "#336699"), "Test map attribution"

    frame = ImageRenderer().render(source, {"datetime_original": "2025:04:03 12:13:14",
                                             "gps_latitude": "14.6", "gps_longitude": "121.0"},
                                   options, map_provider=map_provider)
    assert frame.image.size == (900, 600)
    assert frame.text_box is not None and frame.map_box is not None
    assert calls == [(14.6, 121.0, options.map_zoom)]
    assert frame.attribution == "Test map attribution"
    assert frame.preview_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def test_manual_overlay_coordinates_drive_map_without_changing_metadata(tmp_path: Path):
    source = tmp_path / "generated.jpg"
    _image(source)
    options = OverlayOptions(show_map=True, show_coordinates=True)
    options.display_overrides.update({"latitude": "-33.8688", "longitude": "151.2093"})
    calls = []
    frame = ImageRenderer().render(
        source, {}, options,
        map_provider=lambda lat, lon, zoom, width, height: (
            calls.append((lat, lon)) or Image.new("RGB", (width, height), "#234567"), "Offline attribution"
        ),
    )
    assert calls == [(-33.8688, 151.2093)]
    assert "GPS location unavailable" not in ImageRenderer.overlay_lines({}, options)
    assert options.display_overrides["latitude"] == "-33.8688"
    assert frame.map_box is not None


def test_mini_map_automatically_moves_or_shrinks_clear_of_photo_details(tmp_path: Path):
    source = tmp_path / "map-text-overlap.jpg"
    _image(source, (640, 240))
    options = OverlayOptions(
        show_map=True,
        show_date=False,
        show_time=False,
        show_coordinates=False,
        show_camera_make=False,
        show_camera_model=False,
        show_custom_text=True,
        custom_text="Palaspas, Del Gallego, Camarines Sur, Bicol Region, Philippines, Sua, Matnog, Sorsogon\nL2D-20c",
        map_anchor="top-left",
        text_anchor="top-left",
    )
    requested_map_box = ImageRenderer._map_rectangle(640, 240, options)
    frame = ImageRenderer().render(
        source,
        {},
        options,
        map_provider=lambda _lat, _lon, _zoom, width, height: (
            Image.new("RGB", (width, height), "#336699"), "Test attribution"
        ),
    )
    assert frame.text_box is not None and frame.map_box is not None
    assert ImageRenderer._rectangles_overlap(requested_map_box, frame.text_box)
    assert not ImageRenderer._rectangles_overlap(frame.map_box, frame.text_box)


def test_export_creates_collision_safe_derivative_without_changing_source(tmp_path: Path):
    source = tmp_path / "sample.jpg"
    _image(source, (1200, 800))
    original_hash = _sha(source)
    export_options = ExportOptions(tmp_path / "out", image_format="PNG", quality=88,
                                   max_dimension=500, preserve_metadata=False)
    service = PostCaptureExportService(_NoMetadataService(), ImageRenderer())
    first = service.export_one(source, export_options, OverlayOptions(show_custom_text=True,
                                   custom_text="Generated fixture"), output_name="result.png")
    second = service.export_one(source, export_options, OverlayOptions(), output_name="result.png")
    assert first.destination == tmp_path / "out" / "result.png"
    assert second.destination == tmp_path / "out" / "result_2.png"
    assert first.destination.is_file() and second.destination.is_file()
    with Image.open(first.destination) as exported:
        assert exported.size == (500, 333)
        assert exported.format == "PNG"
    assert _sha(source) == original_hash


def test_exported_pixels_match_the_preview_renderer(tmp_path: Path):
    source = tmp_path / "preview-match.jpg"
    _image(source)
    options = OverlayOptions(show_date=True, show_time=True, show_custom_text=True,
                             custom_text="Project North\nInspection")
    metadata = {"datetime_original": "2025:06:07 08:09:10", "camera_model": "QA Camera"}
    renderer = ImageRenderer()
    preview = renderer.render(source, metadata, options).image.convert("RGB")
    outcome = PostCaptureExportService(_NoMetadataService(), renderer).export_one(
        source, ExportOptions(tmp_path / "same-preview", image_format="PNG",
                             preserve_metadata=False), options,
        metadata_values=metadata,
    )
    with Image.open(outcome.destination) as exported:
        difference = ImageChops.difference(preview, exported.convert("RGB"))
        assert difference.getbbox() is None


def test_export_rejects_unsupported_formats_and_missing_sources(tmp_path: Path):
    service = PostCaptureExportService(_NoMetadataService(), ImageRenderer())
    options = ExportOptions(tmp_path / "out", image_format="TIFF", preserve_metadata=False)
    with pytest.raises(FileNotFoundError):
        service.export_one(tmp_path / "absent.jpg", options, OverlayOptions())
    source = tmp_path / "source.jpg"
    _image(source)
    with pytest.raises(ValueError, match="JPEG or PNG"):
        service.export_one(source, options, OverlayOptions())


def test_metadata_preservation_is_not_silently_skipped(tmp_path: Path):
    source = tmp_path / "source.jpg"
    _image(source)
    source_hash = _sha(source)
    service = PostCaptureExportService(_NoMetadataService(), ImageRenderer())
    options = ExportOptions(tmp_path / "out", preserve_metadata=True)
    with pytest.raises(MetadataError, match="ExifTool is not configured"):
        service.export_one(source, options, OverlayOptions())
    assert list((tmp_path / "out").iterdir()) == []
    assert _sha(source) == source_hash


def test_templates_are_serializable_and_reset_manual_positions():
    options = OverlayOptions(text_position=(0.2, 0.3), map_position=(0.7, 0.8))
    survey = apply_template(options, "survey")
    roundtrip = OverlayOptions.from_dict(survey.as_dict())
    assert roundtrip.template_id == "survey"
    assert roundtrip.show_altitude and roundtrip.show_map
    assert roundtrip.text_position is None and roundtrip.map_position is None
    assert roundtrip.project_name == options.project_name


def test_metadata_copy_uses_source_tags_and_resets_rendered_orientation(tmp_path: Path):
    source = tmp_path / "source.jpg"
    destination = tmp_path / "rendered.jpg"
    _image(source)
    _image(destination)
    commands = []

    def runner(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    ExifToolService(executable="exiftool.exe", runner=runner).copy_metadata(source, destination)
    command = commands[0]
    assert "-TagsFromFile" in command
    assert str(source.resolve()) in command
    assert "-all:all" in command and "-unsafe" in command
    assert "-Orientation#=1" in command
    assert str(destination.resolve()) == command[-1]


def test_metadata_copy_reports_exiftool_write_errors(tmp_path: Path):
    source = tmp_path / "source.jpg"
    destination = tmp_path / "rendered.jpg"
    _image(source)
    _image(destination)

    def runner(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="synthetic failure")

    with pytest.raises(ExifToolError, match="synthetic failure"):
        ExifToolService(executable="exiftool.exe", runner=runner).copy_metadata(source, destination)


def test_real_jpeg_derivative_preserves_and_verifies_metadata(
    sample_photo_files: dict[str, Path], exiftool_service, tmp_path: Path
):
    from app.services.metadata_service import MetadataService

    source = sample_photo_files["jpg"]
    metadata = MetadataService(exiftool_service, tmp_path / "backups")
    original = metadata.load(source)
    tagged = metadata.write(
        source, original,
        {"gps_latitude": "14.5995", "gps_longitude": "120.9842",
         "datetime_original": "2024-02-03 04:05:06", "offset_time_original": "+08:00"},
    ).document
    options = ExportOptions(tmp_path / "exports", image_format="JPEG", preserve_metadata=True)
    outcome = PostCaptureExportService(metadata).export_one(
        source, options, OverlayOptions(show_date=True, show_coordinates=True)
    )
    assert outcome.destination is not None and outcome.destination.is_file()
    copied = metadata.load(outcome.destination)
    assert copied.values["datetime_original"] == tagged.values["datetime_original"]
    assert copied.values["offset_time_original"] == tagged.values["offset_time_original"]
    assert copied.values["gps_latitude"] == tagged.values["gps_latitude"]
    assert copied.values["gps_longitude"] == tagged.values["gps_longitude"]
    assert copied.values["camera_model"] == tagged.values["camera_model"]

