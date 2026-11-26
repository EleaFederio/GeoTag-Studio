"""Generate the GeoTag Studio Windows icon from the app's simple G mark."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
DESTINATION = ROOT / "resources" / "icons" / "geotag-studio.ico"


def create_icon(destination: Path = DESTINATION) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    scale = 4
    side = 256 * scale
    image = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((8, 8, side - 8, side - 8), radius=54 * scale, fill="#2684F5")
    font_path = Path("C:/Windows/Fonts/segoeuib.ttf")
    try:
        font = ImageFont.truetype(str(font_path), 170 * scale)
    except OSError:
        font = ImageFont.load_default(size=170 * scale)
    bounds = draw.textbbox((0, 0), "G", font=font, stroke_width=0)
    text_width, text_height = bounds[2] - bounds[0], bounds[3] - bounds[1]
    draw.text(
        ((side - text_width) / 2 - bounds[0], (side - text_height) / 2 - bounds[1] - 5 * scale),
        "G", font=font, fill="white",
    )
    # A small map pin reinforces the geotagging purpose without reducing G legibility.
    pin_x, pin_y, radius = 198 * scale, 195 * scale, 31 * scale
    draw.ellipse((pin_x - radius, pin_y - radius, pin_x + radius, pin_y + radius), fill="#15C5B5")
    draw.polygon(
        ((pin_x - 21 * scale, pin_y + 15 * scale),
         (pin_x + 21 * scale, pin_y + 15 * scale),
         (pin_x, pin_y + 55 * scale)),
        fill="#15C5B5",
    )
    draw.ellipse((pin_x - 9 * scale, pin_y - 9 * scale, pin_x + 9 * scale, pin_y + 9 * scale), fill="white")
    image.resize((256, 256), Image.Resampling.LANCZOS).save(
        destination, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    )
    return destination


if __name__ == "__main__":
    print(create_icon())
