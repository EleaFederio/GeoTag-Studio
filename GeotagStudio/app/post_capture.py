"""Serializable overlay settings and non-branded post-capture templates."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any, Mapping


@dataclass(slots=True)
class OverlayOptions:
    template_id: str = "classic-gps"
    show_date: bool = True
    show_time: bool = True
    show_timezone: bool = True
    show_address: bool = False
    show_coordinates: bool = True
    show_altitude: bool = False
    show_direction: bool = False
    show_camera_make: bool = True
    show_camera_model: bool = True
    show_lens: bool = False
    show_iso: bool = False
    show_aperture: bool = False
    show_shutter: bool = False
    show_focal_length: bool = False
    show_project: bool = False
    show_photographer: bool = False
    show_description: bool = False
    show_custom_text: bool = False
    show_map: bool = False
    show_logo: bool = False
    date_format: str = "%Y-%m-%d"
    time_format: str = "%H:%M:%S"
    project_name: str = ""
    photographer: str = ""
    description: str = ""
    custom_text: str = ""
    street_address: str = ""
    barangay: str = ""
    municipality: str = ""
    province: str = ""
    country: str = ""
    text_anchor: str = "bottom-left"
    text_position: tuple[float, float] | None = None
    map_anchor: str = "bottom-right"
    map_position: tuple[float, float] | None = None
    map_shape: str = "landscape"
    map_zoom: int = 15
    font_family: str = "Segoe UI"
    font_size: int = 34
    font_color: str = "#ffffff"
    bold: bool = True
    italic: bool = False
    background_color: str = "#102030"
    background_opacity: int = 190
    padding: int = 22
    corner_radius: int = 18
    text_alignment: str = "left"
    line_spacing: int = 7
    border_color: str = "#ffffff"
    border_width: int = 0
    shadow: bool = True
    logo_path: str = ""
    display_overrides: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "OverlayOptions":
        allowed = {item.name for item in fields(cls)}
        cleaned = {key: item for key, item in value.items() if key in allowed}
        for key in ("text_position", "map_position"):
            position = cleaned.get(key)
            if isinstance(position, list) and len(position) == 2:
                cleaned[key] = (float(position[0]), float(position[1]))
            elif not isinstance(position, tuple):
                cleaned[key] = None
        options = cls(**cleaned)
        options.map_zoom = max(1, min(19, int(options.map_zoom)))
        options.font_size = max(10, min(240, int(options.font_size)))
        options.background_opacity = max(0, min(255, int(options.background_opacity)))
        options.padding = max(0, min(160, int(options.padding)))
        options.corner_radius = max(0, min(120, int(options.corner_radius)))
        options.line_spacing = max(0, min(80, int(options.line_spacing)))
        options.border_width = max(0, min(30, int(options.border_width)))
        return options


BUILTIN_TEMPLATES: tuple[tuple[str, str], ...] = (
    ("classic-gps", "Classic GPS Timestamp"),
    ("modern-location", "Modern Location Card"),
    ("minimal-time", "Minimalist Timestamp"),
    ("survey", "Professional Survey Documentation"),
    ("infrastructure", "Infrastructure Project Documentation"),
    ("camera-card", "Camera Information Card"),
    ("full-gps", "Full GPS Information"),
    ("custom", "Custom Layout"),
)

_TEMPLATE_OPTIONS: dict[str, dict[str, Any]] = {
    "classic-gps": {
        "show_date": True, "show_time": True, "show_coordinates": True,
        "show_camera_make": True, "show_camera_model": True,
        "text_anchor": "bottom-left", "map_anchor": "bottom-right",
        "font_size": 34, "background_opacity": 190,
    },
    "modern-location": {
        "show_date": True, "show_time": True, "show_address": True,
        "show_coordinates": True, "show_map": True, "show_project": True,
        "text_anchor": "bottom-left", "map_anchor": "top-right",
        "font_size": 32, "background_color": "#122b3d", "corner_radius": 26,
    },
    "minimal-time": {
        "show_date": True, "show_time": True, "show_timezone": False,
        "show_coordinates": False, "show_camera_make": False,
        "show_camera_model": False, "text_anchor": "bottom-left",
        "font_size": 28, "background_opacity": 140, "shadow": True,
    },
    "survey": {
        "show_date": True, "show_time": True, "show_timezone": True,
        "show_coordinates": True, "show_altitude": True, "show_direction": True,
        "show_project": True, "show_photographer": True, "show_map": True,
        "text_anchor": "bottom-left", "map_anchor": "top-right",
        "font_size": 30, "background_color": "#182b25", "border_width": 2,
    },
    "infrastructure": {
        "show_date": True, "show_time": True, "show_coordinates": True,
        "show_project": True, "show_photographer": True, "show_description": True,
        "show_map": True, "text_anchor": "bottom-left", "map_anchor": "top-right",
        "font_size": 30, "background_color": "#17263a", "corner_radius": 8,
    },
    "camera-card": {
        "show_date": True, "show_time": True, "show_camera_make": True,
        "show_camera_model": True, "show_lens": True, "show_iso": True,
        "show_aperture": True, "show_shutter": True, "show_focal_length": True,
        "text_anchor": "bottom-right", "font_size": 30,
        "background_color": "#1c2332",
    },
    "full-gps": {
        "show_date": True, "show_time": True, "show_timezone": True,
        "show_coordinates": True, "show_altitude": True, "show_direction": True,
        "show_address": True, "show_map": True, "text_anchor": "bottom-left",
        "map_anchor": "top-right", "font_size": 29,
    },
    "custom": {
        "show_date": False, "show_time": False, "show_timezone": False,
        "show_address": False, "show_coordinates": False, "show_altitude": False,
        "show_direction": False, "show_camera_make": False,
        "show_camera_model": False, "show_lens": False, "show_iso": False,
        "show_aperture": False, "show_shutter": False, "show_focal_length": False,
        "show_project": False, "show_photographer": False,
        "show_description": False, "show_custom_text": True, "show_map": False,
    },
}


def apply_template(options: OverlayOptions, template_id: str) -> OverlayOptions:
    """Apply a built-in layout while retaining user-entered project text and style."""
    if template_id not in _TEMPLATE_OPTIONS:
        raise ValueError(f"Unknown overlay template: {template_id}")
    values = options.as_dict()
    values.update(_TEMPLATE_OPTIONS[template_id])
    values["template_id"] = template_id
    values["text_position"] = None
    values["map_position"] = None
    return OverlayOptions.from_dict(values)
