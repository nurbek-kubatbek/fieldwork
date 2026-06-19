"""EPSG:4326 <-> EPSG:3857 reprojection and GeoJSON ring conversion.

One home for the spherical-Mercator math that used to be copied across the seed
and the two map renderers. Pure stdlib (math only).
  - lonlat_to_3857     : forward  (OSM/Overpass lon/lat -> scan metres)
  - webmercator_to_lonlat : inverse (scan metres -> lat/lon for folium)
  - ring_to_latlon / feature_to_latlon_geoms : GeoJSON 3857 geometry -> lat/lon
"""

import math

# Spherical-Mercator radius — the constant used everywhere coordinates cross
# between EPSG:4326 and EPSG:3857 (seed, KYRGYZSTAN_BBOX, eni_map_picker.js).
_R = 6378137.0


def lonlat_to_3857(lon: float, lat: float) -> tuple[float, float]:
    """EPSG:4326 (lon/lat, degrees) -> EPSG:3857 metres."""
    x = math.radians(lon) * _R
    y = _R * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))
    return x, y


def webmercator_to_lonlat(x: float, y: float) -> tuple[float, float]:
    """Inverse EPSG:3857 -> EPSG:4326 (standard Web Mercator formula)."""
    lon = x / 20037508.34 * 180
    lat = y / 20037508.34 * 180
    lat = 180 / math.pi * (2 * math.atan(math.exp(lat * math.pi / 180)) - math.pi / 2)
    return lon, lat


def ring_to_latlon(ring: list[list[float]]) -> list[tuple[float, float]]:
    return [tuple(reversed(webmercator_to_lonlat(x, y))) for x, y in ring]


def feature_to_latlon_geoms(geometry: dict) -> list[list[tuple[float, float]]]:
    """Return a list of lat/lon coordinate rings/lines for any geometry type we see."""
    gtype = geometry["type"]
    coords = geometry["coordinates"]
    if gtype == "MultiPolygon":
        return [ring_to_latlon(polygon[0]) for polygon in coords]
    if gtype == "Polygon":
        return [ring_to_latlon(coords[0])]
    if gtype == "MultiLineString":
        return [ring_to_latlon(line) for line in coords]
    if gtype == "LineString":
        return [ring_to_latlon(coords)]
    return []
