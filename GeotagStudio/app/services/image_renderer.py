"""Shared high-resolution renderer for the editor preview and flattened exports."""

from __future__ import annotations

import io
import logging
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping

from PIL import Image, ImageColor, ImageDraw, ImageFont, ImageOps

from app.post_capture import OverlayOptions
from app.services.exiftool_service import ExifToolService

logger = logging.getLogger(__name__)
MapProvider = Callable[[float, float, int, int, int], tuple[Image.Image, str]]


@dataclass(slots=True)
class RenderedFrame:
    image: Image.Image
    text_box: tuple[int, int, int, int] | None
    map_box: tuple[int, int, int, int] | None
    attribution: str = ""

    def preview_bytes(self) -> bytes:
        output = io.BytesIO()
        self.image.save(output, format="PNG")
        return output.getvalue()


class ImageRenderer:
    """Render all visible overlays once for preview and final output."""

    def __init__(self, exiftool: ExifToolService | None = None) -> None:
        self.exiftool = exiftool or ExifToolService()

    def render(
        self,
        path: Path,
        metadata: Mapping[str, object],
        options: OverlayOptions,
        *,
        map_provider: MapProvider | None = None,
        logo: Image.Image | None = None,
        max_dimension: int | None = None,
    ) -> RenderedFrame:
        image = self._open_image(path)
        if max_dimension and max(image.size) > max_dimension:
            ratio = max_dimension / max(image.size)
            image = image.resize(
                (max(1, round(image.width * ratio)), max(1, round(image.height * ratio))),
                Image.Resampling.LANCZOS,
            )
        image = image.convert("RGBA")
        width, height = image.size
        map_box: tuple[int, int, int, int] | None = None
        attribution = ""
        lines = self.overlay_lines(metadata, options)
        text_box = self._draw_text_overlay(image, lines, options)
        if options.show_map:
            map_box = self._map_rectangle_avoiding_text(width, height, options, text_box)
            lat, lon = self._coordinates(metadata, options.display_overrides)
            if lat is not None and lon is not None and map_provider is not None:
                map_image, attribution = map_provider(
                    lat, lon, options.map_zoom, map_box[2] - map_box[0], map_box[3] - map_box[1]
                )
                self._composite_map(image, map_image, map_box, options)
            else:
                self._draw_map_unavailable(image, map_box, options)

        if options.show_logo and logo is not None:
            self._draw_logo(image, logo, options)
        return RenderedFrame(image, text_box, map_box, attribution)

    @staticmethod
    def overlay_lines(metadata: Mapping[str, object], options: OverlayOptions) -> list[str]:
        lines: list[str] = []
        overrides = options.display_overrides
        raw_date = str(metadata.get("datetime_original") or metadata.get("create_date") or "")
        captured = ImageRenderer._parse_capture_time(raw_date)
        if options.show_date and overrides.get("date", "").strip():
            lines.append(overrides["date"].strip())
        elif options.show_date and captured:
            try:
                lines.append(captured.strftime(options.date_format))
            except (ValueError, TypeError):
                lines.append(captured.strftime("%Y-%m-%d"))
        if options.show_time and overrides.get("time", "").strip():
            lines.append(overrides["time"].strip())
        elif options.show_time and captured:
            try:
                lines.append(captured.strftime(options.time_format))
            except (ValueError, TypeError):
                lines.append(captured.strftime("%H:%M:%S"))
        if options.show_timezone:
            offset = overrides.get("timezone", "").strip() or str(metadata.get("offset_time_original") or metadata.get("offset_time") or "")
            if offset:
                lines.append(f"UTC {offset}")
        if options.show_address:
            address = [
                str(getattr(options, key) or metadata.get(key) or "").strip()
                for key in ("street_address", "barangay", "municipality", "province", "country")
            ]
            if any(address):
                lines.append(", ".join(item for item in address if item))
        if options.show_coordinates:
            lat, lon = ImageRenderer._coordinates(metadata, overrides)
            if lat is not None and lon is not None:
                lines.append(f"{lat:.6f}, {lon:.6f}")
        altitude = overrides.get("altitude", "").strip() or str(metadata.get("gps_altitude") or "")
        direction = overrides.get("direction", "").strip() or str(metadata.get("gps_direction") or "")
        if options.show_altitude and altitude:
            lines.append(f"Altitude  {altitude} m")
        if options.show_direction and direction:
            lines.append(f"Direction  {direction}")
        for enabled, label, key in (
            (options.show_camera_make, "", "camera_make"),
            (options.show_camera_model, "", "camera_model"),
            (options.show_lens, "Lens", "lens_model"),
            (options.show_iso, "ISO", "iso"),
            (options.show_aperture, "Aperture", "aperture"),
            (options.show_shutter, "Shutter", "shutter_speed"),
            (options.show_focal_length, "Focal length", "focal_length"),
        ):
            value = overrides.get(key, "").strip() or str(metadata.get(key) or "").strip()
            if enabled and value:
                lines.append(f"{label}: {value}" if label else value)
        for enabled, value in (
            (options.show_project, options.project_name),
            (options.show_photographer, options.photographer),
            (options.show_description, options.description),
        ):
            if enabled and value.strip():
                lines.append(value.strip())
        if options.show_custom_text:
            lines.extend(line.strip() for line in options.custom_text.splitlines() if line.strip())
        if options.show_map and ImageRenderer._coordinates(metadata, overrides) == (None, None):
            lines.append("GPS location unavailable")
        return lines

    def _open_image(self, path: Path) -> Image.Image:
        try:
            with Image.open(path) as opened:
                return ImageOps.exif_transpose(opened).copy()
        except (OSError, ValueError, SyntaxError) as pillow_error:
            if path.suffix.casefold() not in {".arw", ".dng"}:
                raise ValueError(f"Could not decode {path.name}: {pillow_error}") from pillow_error
            try:
                preview = self.exiftool.extract_embedded_preview(path)
            except Exception as error:
                raise ValueError(f"Could not read a RAW preview from {path.name}: {error}") from error
            if not preview:
                raise ValueError(f"No embedded preview is available for {path.name}.")
            try:
                with Image.open(io.BytesIO(preview)) as opened:
                    return ImageOps.exif_transpose(opened).copy()
            except (OSError, ValueError, SyntaxError) as error:
                raise ValueError(f"The embedded preview in {path.name} is invalid: {error}") from error

    @staticmethod
    def _font(options: OverlayOptions, image_size: tuple[int, int]) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        scaled_size = max(10, round(options.font_size * min(image_size) / 1200))
        font_candidates = [options.font_family]
        windows_fonts = Path("C:/Windows/Fonts")
        family = options.font_family.casefold().replace(" ", "")
        if options.bold and options.italic:
            suffixes = ("z", "bi", "b")
        elif options.bold:
            suffixes = ("b", "bd")
        elif options.italic:
            suffixes = ("i",)
        else:
            suffixes = ("",)
        for suffix in suffixes:
            font_candidates.append(str(windows_fonts / f"{family}{suffix}.ttf"))
        for candidate in font_candidates:
            try:
                return ImageFont.truetype(candidate, scaled_size)
            except OSError:
                continue
        return ImageFont.load_default(size=scaled_size)

    @staticmethod
    def _draw_text_overlay(image: Image.Image, lines: list[str], options: OverlayOptions) -> tuple[int, int, int, int] | None:
        if not lines:
            return None
        draw = ImageDraw.Draw(image)
        font = ImageRenderer._font(options, image.size)
        pad = round(options.padding * min(image.size) / 1200)
        pad = max(4, pad)
        margin = max(8, round(min(image.size) * 0.025))
        max_text_width = max(1, image.width - margin * 2 - pad * 2)
        wrapped: list[str] = []
        for line in lines:
            wrapped.extend(ImageRenderer._wrap_line(draw, line, font, max_text_width))
        spacing = max(1, round(options.line_spacing * min(image.size) / 1200))
        max_height = image.height - margin * 2 - pad * 2
        truncated = False
        while len(wrapped) > 1 and draw.multiline_textbbox((0, 0), "\n".join(wrapped), font=font, spacing=spacing)[3] > max_height:
            wrapped.pop()
            truncated = True
        if not wrapped:
            return None
        if truncated:
            wrapped[-1] = "…"
        text = "\n".join(wrapped)
        box = draw.multiline_textbbox((0, 0), text, font=font, spacing=spacing, align=options.text_alignment)
        text_width, text_height = box[2] - box[0], box[3] - box[1]
        outer_width, outer_height = min(image.width - margin * 2, text_width + pad * 2), min(image.height - margin * 2, text_height + pad * 2)
        if options.text_position is not None:
            x = round(max(0.0, min(1.0, options.text_position[0])) * max(0, image.width - outer_width))
            y = round(max(0.0, min(1.0, options.text_position[1])) * max(0, image.height - outer_height))
        else:
            x, y = ImageRenderer._anchored_position(image.size, (outer_width, outer_height), options.text_anchor, margin)
        rect = (x, y, x + outer_width, y + outer_height)
        background = ImageColor.getrgb(options.background_color)
        foreground = ImageColor.getrgb(options.font_color)
        rgba_background = (*background[:3], options.background_opacity)
        radius = round(options.corner_radius * min(image.size) / 1200)
        radius = max(0, radius)
        if options.shadow:
            shadow_layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
            ImageDraw.Draw(shadow_layer).rounded_rectangle(
                (x + max(2, pad // 3), y + max(3, pad // 3), rect[2] + max(2, pad // 3), rect[3] + max(3, pad // 3)),
                radius=radius, fill=(0, 0, 0, 95),
            )
            image.alpha_composite(shadow_layer)
        background_layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
        bg_draw = ImageDraw.Draw(background_layer)
        bg_draw.rounded_rectangle(rect, radius=radius, fill=rgba_background)
        if options.border_width:
            border = ImageColor.getrgb(options.border_color)
            bg_draw.rounded_rectangle(rect, radius=radius, outline=(*border[:3], 255), width=max(1, round(options.border_width * min(image.size) / 1200)))
        image.alpha_composite(background_layer)
        text_x = x + pad - box[0]
        text_y = y + pad - box[1]
        draw = ImageDraw.Draw(image)
        draw.multiline_text(
            (text_x, text_y), text, font=font, fill=(*foreground[:3], 255),
            spacing=spacing, align=options.text_alignment,
        )
        return rect

    @staticmethod
    def _draw_logo(image: Image.Image, logo: Image.Image, options: OverlayOptions) -> None:
        max_size = max(32, round(min(image.size) * 0.16))
        mark = logo.convert("RGBA")
        mark.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
        margin = max(8, round(min(image.size) * 0.025))
        x, y = ImageRenderer._anchored_position(image.size, mark.size, options.text_anchor, margin)
        image.alpha_composite(mark, (x, y))

    @staticmethod
    def _map_rectangle(
        width: int,
        height: int,
        options: OverlayOptions,
        *,
        scale: float = 1.0,
        anchor_override: str | None = None,
    ) -> tuple[int, int, int, int]:
        short = max(72, round(min(width, height) * 0.27))
        ratios = {"square": 1.0, "landscape": 1.55, "portrait": 0.72}
        ratio = ratios.get(options.map_shape, 1.55)
        map_width = short if ratio >= 1 else round(short * ratio)
        map_height = round(short / ratio) if ratio >= 1 else short
        map_width, map_height = round(map_width * scale), round(map_height * scale)
        map_width, map_height = min(width * 0.48, map_width), min(height * 0.48, map_height)
        margin = max(8, round(min(width, height) * 0.025))
        size = (round(map_width), round(map_height))
        if options.map_position is not None:
            x = round(max(0.0, min(1.0, options.map_position[0])) * max(0, width - size[0]))
            y = round(max(0.0, min(1.0, options.map_position[1])) * max(0, height - size[1]))
        else:
            x, y = ImageRenderer._anchored_position(
                (width, height), size, anchor_override or options.map_anchor, margin
            )
        return x, y, x + round(map_width), y + round(map_height)

    @staticmethod
    def _map_rectangle_avoiding_text(
        width: int,
        height: int,
        options: OverlayOptions,
        text_box: tuple[int, int, int, int] | None,
    ) -> tuple[int, int, int, int]:
        """Keep the map visible by placing it in a free corner or shrinking it."""
        requested = ImageRenderer._map_rectangle(width, height, options)
        if text_box is None or not ImageRenderer._rectangles_overlap(requested, text_box):
            return requested
        # Explicit dragging is respected. The user can reposition either overlay
        # again if they intentionally choose an overlapping layout.
        if options.map_position is not None:
            return requested

        anchors = list(dict.fromkeys((
            options.map_anchor, "top-left", "top-right", "bottom-left", "bottom-right"
        )))
        for scale in (1.0, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4):
            for anchor in anchors:
                candidate = ImageRenderer._map_rectangle(
                    width, height, options, scale=scale, anchor_override=anchor
                )
                if not ImageRenderer._rectangles_overlap(candidate, text_box):
                    return candidate
        return requested

    @staticmethod
    def _rectangles_overlap(
        first: tuple[int, int, int, int], second: tuple[int, int, int, int]
    ) -> bool:
        return (
            first[0] < second[2]
            and first[2] > second[0]
            and first[1] < second[3]
            and first[3] > second[1]
        )

    @staticmethod
    def _composite_map(image: Image.Image, map_image: Image.Image, box: tuple[int, int, int, int], options: OverlayOptions) -> None:
        x0, y0, x1, y1 = box
        content = map_image.convert("RGBA").resize((x1 - x0, y1 - y0), Image.Resampling.LANCZOS)
        image.alpha_composite(content, (x0, y0))
        if options.border_width:
            draw = ImageDraw.Draw(image)
            draw.rectangle(box, outline=ImageColor.getrgb(options.border_color)[:3], width=max(1, options.border_width))

    @staticmethod
    def _draw_map_unavailable(image: Image.Image, box: tuple[int, int, int, int], options: OverlayOptions) -> None:
        layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        draw.rectangle(box, fill=(35, 50, 65, 235), outline=(255, 255, 255, 220), width=max(1, options.border_width))
        font = ImageFont.load_default(size=max(12, min(26, options.font_size)))
        text = "GPS location unavailable"
        bounds = draw.textbbox((0, 0), text, font=font)
        x = box[0] + max(4, (box[2] - box[0] - bounds[2]) // 2)
        y = box[1] + max(4, (box[3] - box[1] - bounds[3]) // 2)
        draw.text((x, y), text, font=font, fill="white")
        image.alpha_composite(layer)

    @staticmethod
    def _anchored_position(image_size: tuple[int, int], item_size: tuple[int, int], anchor: str, margin: int) -> tuple[int, int]:
        width, height = image_size
        item_width, item_height = item_size
        right = "right" in anchor
        bottom = "bottom" in anchor
        center = "center" in anchor
        x = width - item_width - margin if right else (width - item_width) // 2 if center else margin
        y = height - item_height - margin if bottom else (height - item_height) // 2 if anchor == "center" else margin
        return max(0, x), max(0, y)

    @staticmethod
    def _coordinates(metadata: Mapping[str, object], overrides: Mapping[str, str] | None = None) -> tuple[float | None, float | None]:
        overrides = overrides or {}
        try:
            lat = float(str(overrides.get("latitude") or metadata.get("gps_latitude", "")).split()[0])
            lon = float(str(overrides.get("longitude") or metadata.get("gps_longitude", "")).split()[0])
        except (TypeError, ValueError, IndexError):
            return None, None
        if not math.isfinite(lat) or not math.isfinite(lon) or not -90 <= lat <= 90 or not -180 <= lon <= 180:
            return None, None
        return lat, lon

    @staticmethod
    def _parse_capture_time(raw: str) -> datetime | None:
        for pattern in ("%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(raw, pattern)
            except ValueError:
                continue
        return None

    @staticmethod
    def _wrap_line(draw: ImageDraw.ImageDraw, line: str, font: ImageFont.ImageFont, max_width: int) -> list[str]:
        words = line.split()
        if not words:
            return [""]
        output: list[str] = []
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if current and draw.textlength(candidate, font=font) > max_width:
                output.append(current)
                current = word
            else:
                current = candidate
        output.append(current)
        return output
