"""Constants and the layer vocabulary for the darek.kg scan.

Pure data + two tiny naming helpers (feature_layer / slug) that are all about
the layer vocabulary defined here. This module imports nothing from the rest of
the package, so everything else can import it freely.
"""

BASE_URL = "http://map.darek.kg/qgis/qgis_mapserv.fcgi.exe"
MAP_FILE = "C:/OSGeo4W64/projects/ГИСАР/ГИСАР.qgz"

# TILE_SIZE is the bbox WINDOW size — it controls the WMS scale denominator,
# nothing else. 300m / 101px ≈ 1:10,700 — under Здания ЕНИ's
# MaxScaleDenominator=12000 (the tightest of the four), so it works for all
# four layers at once. Квартал's own range (1-250,000) is wide open. Do NOT
# raise this above ~300m or Здания ЕНИ silently returns zero features.
TILE_SIZE = 300
IMG_SIZE = 101
CENTER_PX = IMG_SIZE // 2

# STEP is the SAMPLING density — how far apart consecutive center-pixel point
# queries are on the ground. This is the knob that decides coverage, and it is
# INDEPENDENT of TILE_SIZE. GetFeatureInfo only ever queries the single center
# pixel, so each request samples exactly one point; stepping by the full 300m
# tile (the old bug) meant one sample per 90,000 m² while parcels are ~200-600
# m², so ~99% of parcels were never hit. Because geometry comes back un-clipped
# (§7 of the investigation), one interior pixel hit yields the whole parcel, so
# STEP only needs to be ≲ the smallest parcel's minimum width. ~20m catches
# essentially all urban parcels; lower = more complete but quadratically more
# requests. Overlapping windows are fine — dedup handles them.
STEP = 20

# Two tiers, because coverage need is per-layer, not global:
#   FINE_LAYERS — small features (parcels ~20-40m, buildings, thin street
#     lines). These were the ones the old one-sample-per-300m-tile grid missed,
#     so they need the dense STEP (~20m).
#   KVARTAL_LAYER — large surveyed block polygons on a wide-open scale range.
#     The previous coarse 300m grid already caught these completely; sampling
#     them at 20m only re-returns the same big polygons hundreds of times to be
#     deduped away. So it gets its own coarse pass (KVARTAL_STEP), reusing the
#     behaviour that already worked. NOTE: request count is set by the grid
#     (step), NOT the layer list — fetch fires once per tile regardless of how
#     many layers — so the only cost of including kvartal in the fine pass would
#     be fatter responses, no fewer requests. Hence the split.
FINE_LAYERS = ("Участки ЕНИ", "Здания ЕНИ", "Улицы")
KVARTAL_LAYER = ("Квартал (насел. пункт)",)
KVARTAL_STEP = 300  # the previously-working coarse spacing — leave it alone

DEFAULT_LAYERS = FINE_LAYERS + KVARTAL_LAYER

# Layers whose features are AREAS — a returned geometry can "cover" a point, so
# they can drive the --skip-covered optimization. Streets are excluded: a line
# never contains a point, so a covered street would falsely suppress a tile.
# The skip rule is ALL-LAYERS: a tile is skipped only if its center is already
# inside a known polygon of EVERY queried polygon layer present, so a building
# nested inside an already-known parcel is never missed (its own layer must also
# already cover the point before we skip).
POLYGON_LAYERS = {"Участки ЕНИ", "Здания ЕНИ", "Квартал (насел. пункт)"}

# Property key used to dedup features per layer.
DEDUP_KEY_BY_LAYER = {
    "Участки ЕНИ": "Код ЕНИ",
    "Здания ЕНИ": "Код ЕНИ",
    "Улицы": "oid",
    "Квартал (насел. пункт)": "kvartalcod",
}

# Small slice of Bishkek — enough tiles to see real features without
# accidentally starting an hours-long scan.
DEFAULT_BBOX = (8301000, 5289000, 8303000, 5291000)  # ~16 tiles at 500m, more at 300m

# Rough EPSG:3857 bboxes for named districts, for ad-hoc testing scans
# (--district). Sourced from OSM Nominatim's administrative boundary bbox
# for the district relation, reprojected from EPSG:4326 — a rectangle
# around the real (irregular, street-bounded) district shape, not an exact
# clip. ~14.2km x 12.6km for Октябрьский -> at the default 20m STEP that is
# ~710 x 630 ≈ 447,000 sample points (~41h at 3 req/s). Coverage scans are
# genuinely large because GetFeatureInfo samples one point per request and
# minimum requests = area / step². Tune --step up (e.g. 25-30m) to trade a
# few of the tiniest parcels for far less time, and raise --max-tiles well
# past the 50 default.
#
# TODO(open): two follow-ups from the 2026-06-17 throughput probes (see
#   docs/darek_kg_investigation_v2.md §14.1-14.2). Server holds a sustained ~44 req/s
#   clean, so whole-Bishkek is an ~8-11h overnight run, BUT:
#   1. Add a real "Бишкек" bbox here -> turns the 1.3-1.8M fine-tile *range* into
#      an exact number (source the same way: OSM Nominatim city relation bbox,
#      reproject EPSG:4326 -> 3857).
#   2. Clip scans to the real district OUTLINE, not this bounding rectangle. The
#      rectangle is full of non-cadastral emptiness (river, airport, parks — the
#      botanical garden ate half a 900m test box) that still costs one request
#      per tile. This is THE lever to get Bishkek under 8h; rate can't (latency-
#      capped at ~44). Would skip a tile whose center is outside the district
#      polygon — same point-in-polygon machinery as CoverIndex/--skip-covered.
DISTRICT_BBOXES = {
    "Октябрьский": (8302655, 5279266, 8316847, 5291913),
}

# Whole-country bounding rectangle in EPSG:3857, derived from Kyrgyzstan's
# EPSG:4326 extent (~69.2-80.3°E, 39.1-43.3°N) via the spherical-Mercator
# formula (x = R·rad(lon); y = R·ln(tan(π/4 + rad(lat)/2)), R=6378137 —
# the SAME projection as lonlat_to_3857 in projection.py). ~1216×605 km =
# ~735,000 km². This is the OUTER bound only — ~80-90% of it is uninhabited
# mountain. Do NOT grid-scan this rectangle directly (a 20m grid over it is
# ~1.8 billion point queries). It exists so the masked workflow can sanity-
# check that a mask (settlements.jsonl / kvartals.jsonl) falls inside the
# country; the actual scan is driven by --mask, never by this box.
KYRGYZSTAN_BBOX = (7710539, 4747811, 8926468, 5352686)


def feature_layer(feature: dict) -> str:
    """Derive the layer name from a feature's id, e.g. 'Улицы.74615' -> 'Улицы'."""
    return feature.get("id", "").rsplit(".", 1)[0]


def dedup_ident(feature: dict) -> str | None:
    """Stable per-feature dedup identity.

    Uses the layer's natural key (DEDUP_KEY_BY_LAYER), but FALLS BACK to the feature's
    unique `id` when that key is null. This matters for real data: rural/agricultural
    parcels ('Тип участка (1 - сельхоз)') frequently have `Код ЕНИ` = null, yet are real
    parcels with a unique `id`/`oid`. Keying them only on `Код ЕНИ` makes the ident falsy,
    so they get silently dropped — losing exactly the land parcels. The `id` (e.g.
    'Участки ЕНИ.10023645') is the stable SDE object id, identical across the overlapping
    windows that return the same feature, so it dedups correctly.
    """
    layer = feature_layer(feature)
    key = DEDUP_KEY_BY_LAYER.get(layer)
    ident = feature.get("properties", {}).get(key) if key else None
    return ident or feature.get("id")


def slug(layer: str) -> str:
    """Map a WMS layer name to its output-file slug, e.g. 'Участки ЕНИ' -> 'parcels'."""
    return {
        "Участки ЕНИ": "parcels",
        "Здания ЕНИ": "buildings",
        "Улицы": "streets",
        "Квартал (насел. пункт)": "kvartals",
    }.get(layer, layer.lower().replace(" ", "_"))
