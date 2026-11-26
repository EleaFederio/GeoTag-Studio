"""Centralized photo format and RAW-family extension definitions."""

SUPPORTED_EXTENSIONS = frozenset(
    {".jpg", ".jpeg", ".arw", ".dng", ".tif", ".tiff", ".png"}
)
RAW_EXTENSIONS = frozenset({".arw", ".dng"})
