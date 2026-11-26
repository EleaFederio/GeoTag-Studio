"""Compose an attributed static map from online OSM or existing offline tiles."""

from __future__ import annotations

import html
import io
import logging
import math
import re
from pathlib import Path
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw

from app.ui.map_panel import MBTilesTileSource, TileSource, XYZTileSource

logger = logging.getLogger(__name__)
TILE_SIZE = 256
OSM_ATTRIBUTION = "© OpenStreetMap contributors"


class StaticMapService:
    """Render a small GPS-centered map using the same online/offline tile formats."""

    def __init__(self, tile_source: TileSource | None = None, timeout: float = 3.0) -> None:
        self.tile_source = tile_source
        self.timeout = timeout
        self._tile_cache: dict[tuple[int, int, int], Image.Image | None] = {}

    @classmethod
    def from_preference(cls, mode: str, path: Path | None = None) -> "StaticMapService":
        if mode == "xyz" and path is not None:
            return cls(XYZTileSource(path))
        if mode == "mbtiles" and path is not None:
            return cls(MBTilesTileSource(path))
        return cls()

    def render(self, latitude: float, longitude: float, zoom: int, width: int, height: int) -> tuple[Image.Image, str]:
        width, height = max(64, int(width)), max(64, int(height))
        zoom = max(1, min(19, int(zoom)))
        lat = max(-85.05112878, min(85.05112878, float(latitude)))
        lon = max(-180.0, min(180.0, float(longitude)))
        center_x = (lon + 180.0) / 360.0 * TILE_SIZE * (2**zoom)
        lat_radians = math.radians(lat)
        center_y = (
            1.0 - math.asinh(math.tan(lat_radians)) / math.pi
        ) / 2.0 * TILE_SIZE * (2**zoom)
        left = center_x - width / 2
        top = center_y - height / 2
        first_x, first_y = math.floor(left / TILE_SIZE), math.floor(top / TILE_SIZE)
        last_x = math.floor((left + width - 1) / TILE_SIZE)
        last_y = math.floor((top + height - 1) / TILE_SIZE)
        image = Image.new("RGB", (width, height), "#26384a")
        draw = ImageDraw.Draw(image)
        max_tile = 2**zoom
        for tile_y in range(first_y, last_y + 1):
            for tile_x in range(first_x, last_x + 1):
                if tile_y < 0 or tile_y >= max_tile:
                    continue
                wrapped_x = tile_x % max_tile
                tile = self._get_tile(zoom, wrapped_x, tile_y)
                destination = (
                    round(tile_x * TILE_SIZE - left),
                    round(tile_y * TILE_SIZE - top),
                )
                if tile is None:
                    draw.rectangle(
                        (*destination, destination[0] + TILE_SIZE, destination[1] + TILE_SIZE),
                        fill="#304154", outline="#40546a",
                    )
                else:
                    image.paste(tile.convert("RGB"), destination)

        # The selected point is the map center; no location is inferred.
        draw = ImageDraw.Draw(image)
        cx, cy = width // 2, height // 2
        draw.ellipse((cx - 10, cy - 10, cx + 10, cy + 10), fill="#ed5a54", outline="white", width=3)
        draw.ellipse((cx - 3, cy - 3, cx + 3, cy + 3), fill="white")
        attribution = self._attribution()
        band_height = 17
        draw.rectangle((0, height - band_height, width, height), fill=(0, 0, 0))
        try:
            draw.text((5, height - band_height + 2), attribution, fill="white", stroke_width=0)
        except (OSError, ValueError):
            pass
        return image, attribution

    def _get_tile(self, zoom: int, x: int, y: int) -> Image.Image | None:
        key = (zoom, x, y)
        if key in self._tile_cache:
            return self._tile_cache[key]
        try:
            if self.tile_source is not None:
                tile_data = self.tile_source.get_tile(zoom, x, y)
                raw = tile_data[0] if tile_data else None
            else:
                request = Request(
                    f"https://tile.openstreetmap.org/{zoom}/{x}/{y}.png",
                    headers={"User-Agent": "GeoTagStudio/1.0 photo overlay renderer"},
                )
                with urlopen(request, timeout=self.timeout) as response:
                    raw = response.read()
            if raw:
                with Image.open(io.BytesIO(raw)) as source:
                    tile = source.convert("RGB").resize((TILE_SIZE, TILE_SIZE))
            else:
                tile = None
        except Exception as error:
            logger.debug("Map tile unavailable at z=%s x=%s y=%s: %s", zoom, x, y, error)
            tile = None
        self._tile_cache[key] = tile
        return tile

    def _attribution(self) -> str:
        if self.tile_source is None:
            return OSM_ATTRIBUTION
        raw = str(self.tile_source.attribution)
        return html.unescape(re.sub(r"<[^>]+>", "", raw)).strip() or "Offline map tiles"
