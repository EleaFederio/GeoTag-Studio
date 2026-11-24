"""Rate-limited place search and reverse geocoding through OpenStreetMap Nominatim."""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from app.gps_editor import GPSCoordinates

logger = logging.getLogger(__name__)


class GeocodingError(RuntimeError):
    """Raised when Nominatim cannot resolve a requested place or coordinate."""


@dataclass(frozen=True, slots=True)
class GeocodedPlace:
    """A place label paired with validated WGS84 coordinates."""

    address: str
    coordinates: GPSCoordinates


class NominatimService:
    """Perform explicit one-at-a-time Nominatim searches with a 1s rate limit."""

    BASE_URL = "https://nominatim.openstreetmap.org"
    USER_AGENT = "GeoTagStudio/1.0 (desktop photo geotagging application)"
    MIN_REQUEST_INTERVAL_SECONDS = 1.0

    def __init__(self) -> None:
        self._request_lock = threading.Lock()
        self._last_request = 0.0

    def search(self, query: str) -> GeocodedPlace:
        """Find the best single match for a user-entered place name."""
        query = query.strip()
        if not query:
            raise GeocodingError("Enter a place name to search.")
        results = self._request_json(
            "/search",
            {"format": "jsonv2", "limit": "1", "q": query},
        )
        if not isinstance(results, list) or not results:
            raise GeocodingError(f"No place matched “{query}”.")
        return self._parse_place(results[0])

    def reverse(self, coordinates: GPSCoordinates) -> str:
        """Return the address nearest to a coordinate selected by the user."""
        results = self._request_json(
            "/reverse",
            {
                "format": "jsonv2",
                "lat": f"{coordinates.latitude:.8f}",
                "lon": f"{coordinates.longitude:.8f}",
                "zoom": "18",
            },
        )
        if not isinstance(results, dict):
            raise GeocodingError("Nominatim returned an invalid address response.")
        address = results.get("display_name")
        if not isinstance(address, str) or not address.strip():
            raise GeocodingError("No address was found for these coordinates.")
        return address.strip()

    def _request_json(self, endpoint: str, parameters: dict[str, str]) -> object:
        url = f"{self.BASE_URL}{endpoint}?{urlencode(parameters)}"
        request = Request(
            url,
            headers={
                "User-Agent": self.USER_AGENT,
                "Accept": "application/json",
            },
        )
        self._wait_for_rate_limit()
        try:
            with urlopen(request, timeout=12) as response:
                return json.loads(response.read().decode("utf-8"))
        except (URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as error:
            logger.warning("Nominatim request failed: %s", error)
            raise GeocodingError(f"OpenStreetMap search failed: {error}") from error

    def _wait_for_rate_limit(self) -> None:
        with self._request_lock:
            elapsed = time.monotonic() - self._last_request
            if elapsed < self.MIN_REQUEST_INTERVAL_SECONDS:
                time.sleep(self.MIN_REQUEST_INTERVAL_SECONDS - elapsed)
            self._last_request = time.monotonic()

    @staticmethod
    def _parse_place(value: object) -> GeocodedPlace:
        if not isinstance(value, dict):
            raise GeocodingError("Nominatim returned an invalid place result.")
        try:
            latitude = float(value["lat"])
            longitude = float(value["lon"])
        except (KeyError, TypeError, ValueError) as error:
            raise GeocodingError("The place result had invalid coordinates.") from error
        address = value.get("display_name")
        if not isinstance(address, str) or not address.strip():
            raise GeocodingError("The place result did not include an address.")
        try:
            coordinates = GPSCoordinates(latitude, longitude)
        except ValueError as error:
            raise GeocodingError(str(error)) from error
        return GeocodedPlace(address.strip(), coordinates)
