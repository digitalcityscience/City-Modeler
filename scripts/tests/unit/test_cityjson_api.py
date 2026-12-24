"""CityJSON web source (OGC API Features pages -> one CityJSON document). Local server only."""
import http.server
import json
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from shared import cityjson_api as ca  # noqa: E402
from shared import cityjson_reader as cj  # noqa: E402
from shared.tiles3d import net  # noqa: E402


def _box_feature(fid, x0):
    """A 1x1x1 m building whose integer vertices start at x0 (scale 1 mm)."""
    v = [[x0 + dx, dy, dz] for dz in (0, 1000) for dy in (0, 1000) for dx in (0, 1000)]
    shell = [[[0, 2, 3, 1]], [[4, 5, 7, 6]], [[0, 1, 5, 4]], [[1, 3, 7, 5]], [[3, 2, 6, 7]], [[2, 0, 4, 6]]]
    return {"type": "CityJSONFeature", "id": fid, "vertices": v,
            "CityObjects": {fid: {"type": "Building", "geometry": [
                {"type": "Solid", "lod": "2.2", "boundaries": [shell]}]}}}


def _page(features, translate, nxt=None):
    return {"type": "FeatureCollection", "features": features,
            "metadata": {"type": "CityJSON", "version": "2.0", "CityObjects": {}, "vertices": [],
                         "metadata": {"referenceSystem": "https://www.opengis.net/def/crs/EPSG/0/7415"},
                         "transform": {"scale": [0.001, 0.001, 0.001], "translate": translate}},
            "links": [{"rel": "next", "href": nxt}] if nxt else []}


class _H(http.server.BaseHTTPRequestHandler):
    log_message = lambda *a: None  # noqa: E731

    def do_GET(self):
        self.server.seen.append(self.path)
        body = self.server.pages.get(self.path.split("?")[0] + ("?p2" if "offset=" in self.path else ""))
        self.send_response(200 if body else 404)
        self.end_headers()
        if body:
            self.wfile.write(json.dumps(body).encode())


@pytest.fixture()
def service():
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    s.seen = []
    base = f"http://127.0.0.1:{s.server_address[1]}"
    # page 2 uses another translate and repeats B1 (page boundary)
    s.pages = {"/items": _page([_box_feature("B1", 0), _box_feature("B2", 5000)], [100.0, 200.0, 0.0],
                               nxt=f"{base}/items?offset=2"),
               "/items?p2": _page([_box_feature("B1", 0), _box_feature("B3", 0)], [110.0, 200.0, 0.0])}
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s, base + "/items?f=json"
    s.shutdown()


def test_pages_merge_into_one_readable_document(service):
    srv, url = service
    doc, stats = ca.fetch_document(url, (0, 0, 10, 10), net.Fetcher(url, use_cache=False))
    assert stats == {"buildings": 3, "pages": 2}
    assert "bbox=0.000,0.000,10.000,10.000" in srv.seen[0] and "f=json" in srv.seen[0] and "limit=" in srv.seen[0]
    cj.check_document(doc)
    roots = {r.gml_id: r for r in cj.read_document(doc, [], [], lod="2.2")}
    assert set(roots) == {"B1", "B2", "B3"}
    t = doc["transform"]
    real = [[c * s + o for c, s, o in zip(v, t["scale"], t["translate"])] for v in doc["vertices"]]
    xs = sorted({round(p[0], 3) for p in real})
    assert xs == [100.0, 101.0, 105.0, 106.0, 110.0, 111.0]   # B3 kept its place (translate 110) on page 1's frame


def test_too_many_buildings_is_refused_not_cut(service):
    _srv, url = service
    with pytest.raises(ValueError, match="more than 2 buildings"):
        ca.fetch_document(url, (0, 0, 1, 1), net.Fetcher(url, use_cache=False), max_features=2)


def test_empty_area_says_no_building(service):
    srv, url = service
    srv.pages["/empty"] = {"type": "FeatureCollection", "features": [], "links": []}   # 3DBAG outside NL: no metadata
    empty = url.replace("/items", "/empty")
    with pytest.raises(ValueError, match="no building in the area"):
        ca.fetch_document(empty, (0, 0, 1, 1), net.Fetcher(empty, use_cache=False))


def test_sources_file():
    src = ca.SOURCES[ca.DEFAULT_SOURCE]
    assert src.url == "https://api.3dbag.nl/collections/pand/items" and src.bbox_crs == "EPSG:28992"
    assert src.lods[0] == "2.2" and src.label.startswith("Netherlands › ") and src.number != ca.CUSTOM_NUMBER
    assert src.covers(src.lon, src.lat) and not src.covers(7.8494, 47.9959)   # Amsterdam yes, Freiburg no
    assert src.point_note
