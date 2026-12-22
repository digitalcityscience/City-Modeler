"""3D Tiles sources and georeferencing (3DT-1). pyproj + numpy, no bpy.

A source says how its ECEF coordinates and heights are to be read; nothing here is specific to
one city. Hamburg is only the first preset (see ``PRESETS``).

Chain, per vertex in float64:
    ECEF (``geocentric_crs``) -> lon/lat/h (``geographic_crs``) -> scene CRS x/y
    z = h                       height_mode AS_DELIVERED (heights already in ``vertical_crs``)
                                or ELLIPSOIDAL (ellipsoidal heights kept, no vertical datum)
    z = h - N (PROJ geoid grid) height_mode ELLIPSOIDAL_TO_VERTICAL (``vertical_crs``)
    then minus the World origin -> float32 mesh vertices.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, replace

import numpy as np

from .fmt import GeoRect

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


HAMBURG_ATTRIBUTION = "Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung (LGV)"
PRESETS = {
    "HH_LOD3": SourceConfig(
        key="HH_LOD3", name="Hamburg LoD3 (untextured)",
        url="https://www.daten-hamburg.de/gdi3d/datasource-data/LoD3_untexturiert/tileset.json",
        # verified 2026-12-22: the producer wrote ETRS89 coordinates and DHHN2016 heights into the
        # ellipsoidal slots; read like this the tiles match LGV's CityGML to 0.1 mm
        geocentric_crs="EPSG:4936", geographic_crs="EPSG:4937",
        height_mode=HEIGHT_AS_DELIVERED, vertical_crs="EPSG:7837", default_scene_crs="EPSG:25832",
        id_property="id", attribution=HAMBURG_ATTRIBUTION,
        licence="Licence of this 3D Tiles service not confirmed (LGV LoD2: dl-de/by-2.0)"),
    "HH_LOD2": SourceConfig(
        key="HH_LOD2", name="Hamburg LoD2 (untextured)",
        url="https://www.daten-hamburg.de/gdi3d/datasource-data/LoD2/tileset.json",
        geocentric_crs="EPSG:4936", geographic_crs="EPSG:4937",
        height_mode=HEIGHT_AS_DELIVERED, vertical_crs="EPSG:7837", default_scene_crs="EPSG:25832",
        id_property="id", attribution=HAMBURG_ATTRIBUTION,
        licence="Licence of this 3D Tiles service not confirmed (LGV LoD2: dl-de/by-2.0)"),
}
DEFAULT_PRESET = "HH_LOD3"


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

    def ecef_to_scene(self, p: np.ndarray) -> np.ndarray:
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

    def aoi_rect(self, xmin: float, ymin: float, xmax: float, ymax: float) -> GeoRect:
        """The scene-CRS rectangle as a geographic rectangle in radians (edges densified)."""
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
    from .. import geometry_checks as gc
    v = np.asarray(vertices, float)
    polys = [{"id": f"f{i}", "exterior": [tuple(v[j]) for j in face], "interiors": []}
             for i, face in enumerate(triangles)]
    res = gc.check_building({"type": "Building", "solid": False,
                             "surfaces": [{"type": "Mesh", "id": "mesh", "polygons": polys, "fillings": []}]},
                            tolerance)
    res["details"] = {k: (v if not isinstance(v, list) else v[:5]) for k, v in res["details"].items()}
    return res
