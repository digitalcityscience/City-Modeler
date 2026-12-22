"""CityJSON from a web service (OGC API Features, e.g. 3DBAG): the buildings in a bbox as one CityJSON
document, which the add-on then opens like a CityJSON file (``import_cityjson_with_builder``). No bpy.

A page is ``{"type": "FeatureCollection", "metadata": <CityJSON header with transform>,
"features": [CityJSONFeature, ...], "links": [{"rel": "next", ...}]}``. Every page may carry its own
``transform``: vertices are brought onto the first page's one before the features are merged.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

SOURCES_PATH = os.path.join(os.path.dirname(__file__), "cityjson_sources.json")
CUSTOM_NUMBER = 1
DEFAULT_SOURCE = "NL_3DBAG"
DEFAULT_MAX_FEATURES = 300
PAGE_SIZE = 100


@dataclass(frozen=True)
class ApiSource:
    key: str
    name: str
    url: str                       # the collection's /items URL
    bbox_crs: str
    lods: tuple = ()
    number: int = -1
    country: str = ""
    country_code: str = ""
    region: str = ""
    city: str = ""
    lon: float | None = None
    lat: float | None = None
    attribution: str = ""
    licence: str = ""
    point_note: str = ""
    extent: tuple = ()             # (min lon, min lat, max lon, max lat) the service covers

    @property
    def label(self) -> str:
        return f"{self.country} › {self.city or self.region or 'nationwide'} — {self.name}" if self.country else self.name

    def covers(self, lon: float, lat: float) -> bool:
        """True when the point is in ``extent`` (or the source names none)."""
        if len(self.extent) != 4:
            return True
        x0, y0, x1, y1 = self.extent
        return x0 <= lon <= x1 and y0 <= lat <= y1


def load_sources(path: str = SOURCES_PATH) -> dict:
    """cityjson_sources.json -> {key: ApiSource}. Refuses duplicate keys or numbers."""
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    out, numbers = {}, {CUSTOM_NUMBER}
    for s in doc["sources"]:
        svc, place, prov = s["service"], s["place"], s.get("provenance", {})
        src = ApiSource(key=s["key"], name=s["name"], url=s["url"], bbox_crs=svc["bbox_crs"],
                        lods=tuple(svc.get("lods", ())), number=int(s["number"]), country=place["country"],
                        country_code=place.get("country_code", ""), region=place.get("region", ""),
                        city=place.get("city", ""), lon=place.get("lon"), lat=place.get("lat"),
                        attribution=prov.get("attribution", ""), licence=prov.get("licence", ""),
                        point_note=place.get("point", ""), extent=tuple(place.get("extent") or ()))
        if src.key in out or src.key == "CUSTOM" or src.number in numbers:
            raise ValueError(f"cityjson_sources.json: duplicate key or number in {src.key!r}")
        out[src.key] = src
        numbers.add(src.number)
    return out


SOURCES = load_sources()


def items_url(url: str, bbox, limit: int = PAGE_SIZE) -> str:
    """``url`` with ``bbox`` (xmin,ymin,xmax,ymax) and ``limit`` set; other query parameters kept."""
    u = urlparse(url)
    q = [(k, v) for k, v in parse_qsl(u.query) if k not in ("bbox", "limit", "offset")]
    q += [("bbox", ",".join(f"{c:.3f}" for c in bbox)), ("limit", str(int(limit)))]
    return urlunparse((u.scheme, u.netloc, u.path, "", urlencode(q, safe=","), ""))


def _transform(header: dict):
    t = header.get("transform") if isinstance(header, dict) else None
    try:
        return [float(x) for x in t["scale"]], [float(x) for x in t["translate"]]
    except (TypeError, KeyError, ValueError):
        raise ValueError("the service's page has no CityJSON 'transform' in 'metadata'") from None


def _rebase(vertices, src, dst):
    """Integer vertices of transform ``src`` as integers of transform ``dst``."""
    (ss, st), (ds, dt) = src, dst
    if src == dst:
        return vertices
    return [[round((v[i] * ss[i] + st[i] - dt[i]) / ds[i]) for i in range(3)] for v in vertices]


def fetch_document(url: str, bbox, fetcher, *, max_features: int = DEFAULT_MAX_FEATURES,
                   progress=None, cancelled=lambda: False) -> tuple:
    """``(CityJSON document, stats)`` of the features in ``bbox`` (in the service's bbox CRS).
    Follows ``next`` links; refuses more than ``max_features`` buildings (no partial area)."""
    from .browse.cityjson_index import build_subdocument

    header, parts, ids = None, [], set()
    page_url, pages = items_url(url, bbox), 0
    while page_url:
        if cancelled():
            raise InterruptedError("cancelled")
        try:
            page = json.loads(fetcher.get(page_url, cache=False).decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"the service did not answer with JSON: {exc}") from None
        if isinstance(page, dict) and page.get("type") == "FeatureCollection" and not page.get("features"):
            break   # 3DBAG answers an empty area (e.g. outside the Netherlands) without 'metadata'
        if not isinstance(page, dict) or page.get("type") != "FeatureCollection" \
                or (page.get("metadata") or {}).get("type") != "CityJSON":
            raise ValueError("not a CityJSON feature collection (expected 'metadata' with type CityJSON)")
        pages += 1
        meta = page["metadata"]
        if header is None:
            header = {k: v for k, v in meta.items() if k not in ("CityObjects", "vertices")}
        for f in page.get("features") or []:
            if not isinstance(f, dict) or f.get("type") != "CityJSONFeature" or f.get("id") in ids:
                continue   # a page boundary can repeat a feature
            ids.add(f.get("id"))
            parts.append((f.get("CityObjects") or {}, _rebase(f.get("vertices") or [], _transform(meta),
                                                             _transform(header))))
        if len(parts) > max_features:
            raise ValueError(f"more than {max_features} buildings in the area: make the buffer smaller "
                             f"(or raise Max buildings)")
        if progress:
            progress(len(parts), max_features, f"{len(parts)} buildings, page {pages}")
        nxt = next((l.get("href") for l in page.get("links") or [] if isinstance(l, dict) and l.get("rel") == "next"),
                   None)
        page_url = urljoin(page_url, nxt) if nxt and page.get("features") else None
    if header is None or not parts:
        raise ValueError("no building in the area: does the source cover this place? (3DBAG: Netherlands only)")
    return build_subdocument(header, parts), {"buildings": len(parts), "pages": pages}
