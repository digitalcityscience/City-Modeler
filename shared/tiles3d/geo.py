"""3D Tiles sources and georeferencing (3DT-1). pyproj + numpy, no bpy.

A source says how its ECEF coordinates and heights are to be read; nothing here is specific to
one city. The presets (``PRESETS``) come from ``catalog.json``: country, region, city, LoD, georeferencing.

Chain, per vertex in float64:
    ECEF (``geocentric_crs``) -> lon/lat/h (``geographic_crs``) -> scene CRS x/y
    z = h                       height_mode AS_DELIVERED (heights already in ``vertical_crs``)
                                or ELLIPSOIDAL (ellipsoidal heights kept, no vertical datum)
    z = h - N (PROJ geoid grid) height_mode ELLIPSOIDAL_TO_VERTICAL (``vertical_crs``)
    then minus the World origin -> float32 mesh vertices.
"""
from __future__ import annotations

import math
import os
from dataclasses import asdict, dataclass, replace

HEIGHT_AS_DELIVERED = "AS_DELIVERED"
HEIGHT_ELLIPSOIDAL = "ELLIPSOIDAL"
HEIGHT_TO_VERTICAL = "ELLIPSOIDAL_TO_VERTICAL"
HEIGHT_MODES = (HEIGHT_AS_DELIVERED, HEIGHT_ELLIPSOIDAL, HEIGHT_TO_VERTICAL)

DEFAULT_BUFFER_M = 100.0
MAX_BUFFER_M = 2000.0


@dataclass(frozen=True)
class SourceConfig:
    key: str
    name: str
    url: str
    geocentric_crs: str = "EPSG:4978"      # how ECEF is meant (WGS 84 by the 3D Tiles spec)
    geographic_crs: str = "EPSG:4979"      # its 3D geographic counterpart
    height_mode: str = HEIGHT_ELLIPSOIDAL
    vertical_crs: str = ""                 # e.g. EPSG:7837 (DHHN2016)
    default_scene_crs: str = ""            # CRS for a scene that has none yet
    id_property: str = "id"                # batch-table property holding the building id
    attribution: str = ""
    licence: str = ""
    textured: bool = False                 # what the source delivers (the user still chooses)
    # where it is and what it holds (catalog.json "place" / "content"): what the source search matches
    country: str = ""
    country_code: str = ""                 # ISO 3166-1 alpha-2
    region: str = ""
    city: str = ""
    local_name: str = ""                   # the place in its own language ("Bayern", "Poznań"), also searched
    lon: float | None = None               # a WGS 84 point with buildings
    lat: float | None = None
    lod: str = ""
    number: int = -1                       # stored enum value in .blend files (catalog.json)

    @property
    def label(self) -> str:
        """'Germany › Hamburg — Hamburg LoD2 (untextured)': country and place first, so the search finds both."""
        if not self.country:
            return self.name
        local = f" ({self.local_name})" if self.local_name else ""
        return f"{self.country} › {self.city or self.region or 'nationwide'}{local} — {self.name}"

    def validate(self) -> None:
        from urllib.parse import urlparse
        u = urlparse(self.url)
        if u.scheme not in ("http", "https", "file") and not (len(self.url) > 2 and self.url[1] == ":"):
            raise ValueError("the endpoint URL must start with https://, http:// or file://")
        if self.height_mode not in HEIGHT_MODES:
            raise ValueError(f"unknown height mode {self.height_mode!r}")
        if self.height_mode == HEIGHT_TO_VERTICAL and not self.vertical_crs:
            raise ValueError("height mode 'ellipsoidal to vertical datum' needs a vertical CRS")

    def as_dict(self) -> dict:
        return asdict(self)


CATALOG_PATH = os.path.join(os.path.dirname(__file__), "catalog.json")
CUSTOM_NUMBER = 2   # enum value of "Custom endpoint"; catalog numbers never use it


def load_catalog(path: str = CATALOG_PATH) -> dict:
    """catalog.json -> {key: SourceConfig}, in file order. Refuses duplicate keys/numbers/URLs."""
    import json
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    out, numbers, urls = {}, {CUSTOM_NUMBER}, set()
    for s in doc["sources"]:
        place, content, g, prov = s["place"], s.get("content", {}), s.get("georef", {}), s.get("provenance", {})
        cfg = SourceConfig(
            key=s["key"], name=s["name"], url=s["url"], number=int(s["number"]),
            geocentric_crs=g.get("geocentric_crs", "EPSG:4978"), geographic_crs=g.get("geographic_crs", "EPSG:4979"),
            height_mode=g.get("height_mode", HEIGHT_ELLIPSOIDAL), vertical_crs=g.get("vertical_crs", ""),
            default_scene_crs=g.get("default_scene_crs", ""), id_property=g.get("id_property", "id"),
            attribution=prov.get("attribution", ""), licence=prov.get("licence", ""),
            textured=bool(content.get("textured")), lod=content.get("lod", ""),
            country=place["country"], country_code=place.get("country_code", ""), region=place.get("region", ""),
            city=place.get("city", ""), local_name=place.get("local_name", ""), lon=place.get("lon"), lat=place.get("lat"))
        if cfg.key in out or cfg.key == "CUSTOM" or cfg.number in numbers or cfg.url in urls:
            raise ValueError(f"catalog.json: duplicate key, number or URL in {cfg.key!r}")
        cfg.validate()
        out[cfg.key] = cfg
        numbers.add(cfg.number)
        urls.add(cfg.url)
    return out


PRESETS = load_catalog()
DEFAULT_PRESET = "HH_LOD3"


def utm_crs(lon: float, lat: float) -> str:
    """UTM zone of the point: ETRS89 / UTM (EPSG:258zz) in Europe (zones 28-38, lat 34-72), else WGS 84."""
    zone = min(60, max(1, int((lon + 180.0) // 6) + 1))
    if 28 <= zone <= 38 and 34.0 <= lat <= 72.0:
        return f"EPSG:{25800 + zone}"
    return f"EPSG:{(32600 if lat >= 0 else 32700) + zone}"


def scene_crs_for(default: str, lon: float, lat: float) -> str:
    """CRS for an empty scene around (lon, lat): the source's own when it is a national grid (RD New,
    LV95, ...), else the UTM zone of the point (a German preset at Berlin gets zone 33, not 32)."""
    import re
    if default and not re.fullmatch(r"EPSG:(258\d\d|326\d\d|327\d\d)", default.split("+")[0].upper()):
        return default
    return utm_crs(lon, lat)


def custom_source(url: str, **kw) -> SourceConfig:
    return SourceConfig(key="CUSTOM", name=kw.pop("name", "") or "Custom 3D Tiles", url=url.strip(), **kw)


def with_url(cfg: SourceConfig, url: str) -> SourceConfig:
    return replace(cfg, url=url.strip())


# --------------------------------------------------------------------------- transforms

class Placement:
    """ECEF -> scene coordinates for one source and scene CRS (float64 throughout)."""

    def __init__(self, cfg: SourceConfig, scene_crs: str):
        from pyproj import CRS, Transformer
        self.cfg, self.scene_crs = cfg, scene_crs
        self._to_geo = Transformer.from_crs(cfg.geocentric_crs, cfg.geographic_crs, always_xy=True)
        horizontal = scene_crs.split("+")[0]
        if cfg.height_mode == HEIGHT_TO_VERTICAL:
            target = CRS(f"{horizontal}+{cfg.vertical_crs.split(':')[-1]}")
            try:
                self._to_scene = Transformer.from_crs(cfg.geographic_crs, target, always_xy=True,
                                                      only_best=True)
            except Exception as exc:
                raise ValueError(f"no exact height transformation from {cfg.geographic_crs} to "
                                 f"{cfg.vertical_crs}: the PROJ geoid grid is probably missing ({exc})") from None
            self._z_from_h = False
        else:
            self._to_scene = Transformer.from_crs(cfg.geographic_crs, horizontal, always_xy=True)
            self._z_from_h = True
        self._to_geo_2d = Transformer.from_crs(horizontal, cfg.geographic_crs, always_xy=True)

    def ecef_to_scene(self, p):
        """``p``: (N, 3) float64 array; returns the same shape."""
        import numpy as np   # not at module level: this module loads at Blender start, numpy costs 0.6 s
        lon, lat, h = self._to_geo.transform(p[:, 0], p[:, 1], p[:, 2])
        if self._z_from_h:
            x, y = self._to_scene.transform(lon, lat)
            z = h
        else:
            x, y, z = self._to_scene.transform(lon, lat, h)
        out = np.column_stack([np.asarray(x, float), np.asarray(y, float), np.asarray(z, float)])
        if not np.isfinite(out).all():
            raise ValueError("coordinates could not be transformed into the scene CRS")
        return out

    def aoi_rect(self, xmin: float, ymin: float, xmax: float, ymax: float):
        """The scene-CRS rectangle as a ``fmt.GeoRect`` in radians (edges densified)."""
        from .fmt import GeoRect
        w, s, e, n = self._to_geo_2d.transform_bounds(xmin, ymin, xmax, ymax, densify_pts=21)
        return GeoRect(math.radians(w), math.radians(s), math.radians(e), math.radians(n))

    def describe(self) -> str:
        return (f"{self.cfg.geocentric_crs} -> {self.cfg.geographic_crs} -> {self.scene_crs}; "
                f"height {self.cfg.height_mode}" + (f" ({self.cfg.vertical_crs})" if self.cfg.vertical_crs else ""))


def buffered(xmin, ymin, xmax, ymax, buffer_m: float) -> tuple:
    b = max(0.0, min(float(buffer_m), MAX_BUFFER_M))
    return xmin - b, ymin - b, xmax + b, ymax + b


def bbox_hits(lo, hi, rect) -> bool:
    return not (hi[0] < rect[0] or lo[0] > rect[2] or hi[1] < rect[1] or lo[1] > rect[3])


# ------------------------------------------------------------------- geometry check

def check_mesh(vertices, triangles, tolerance: float = 0.01) -> dict:
    """The add-on's own CityGML geometry checks (``shared.geometry_checks``) on a plain mesh:
    every face as one polygon of one surface, so the result says open shell / self-intersection /
    non-planar faces the same way the export check does. ``vertices`` in scene coordinates."""
    import numpy as np
    from .. import geometry_checks as gc
    v = np.asarray(vertices, float)
    polys = [{"id": f"f{i}", "exterior": [tuple(v[j]) for j in face], "interiors": []}
             for i, face in enumerate(triangles)]
    res = gc.check_building({"type": "Building", "solid": False,
                             "surfaces": [{"type": "Mesh", "id": "mesh", "polygons": polys, "fillings": []}]},
                            tolerance)
    res["details"] = {k: (v if not isinstance(v, list) else v[:5]) for k, v in res["details"].items()}
    return res
