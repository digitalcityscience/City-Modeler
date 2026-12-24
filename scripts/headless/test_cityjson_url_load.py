"""CityJSON (URL): load the buildings of an OGC API Features service that answers with CityJSON
(like 3DBAG) around a lon/lat point into an empty scene, as city objects at the right place.

Local service on 127.0.0.1 only (two pages, the second with another transform).

Usage (isolated profile, see tickets/README.md):
  bash scripts/headless/run_regression.sh <out> test_cityjson_url_load.py
"""
import dataclasses
import http.server
import json
import os
import sys
import tempfile
import threading
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402

FAILURES = []


def check(label, cond, detail=""):
    print(f"  [{'OK' if cond else 'FAIL'}] {label}" + (f" - {detail}" if detail else ""))
    if not cond:
        FAILURES.append(label)


def feature(fid, x0):
    v = [[x0 + dx, dy, dz] for dz in (0, 6000) for dy in (0, 8000) for dx in (0, 10000)]
    shell = [[[0, 2, 3, 1]], [[4, 5, 7, 6]], [[0, 1, 5, 4]], [[1, 3, 7, 5]], [[3, 2, 6, 7]], [[2, 0, 4, 6]]]
    sem = {"surfaces": [{"type": "GroundSurface"}, {"type": "RoofSurface"}, {"type": "WallSurface"}],
           "values": [[0, 1, 2, 2, 2, 2]]}
    return {"type": "CityJSONFeature", "id": fid, "vertices": v,
            "CityObjects": {fid: {"type": "Building", "attributes": {"b3_dak_type": "horizontal"},
                                  "geometry": [{"type": "Solid", "lod": "2.2", "boundaries": [shell],
                                                "semantics": sem}]}}}


def page(features, translate, nxt=None):
    return {"type": "FeatureCollection", "features": features,
            "metadata": {"type": "CityJSON", "version": "2.0", "CityObjects": {}, "vertices": [],
                         "metadata": {"referenceSystem": "https://www.opengis.net/def/crs/EPSG/0/7415"},
                         "transform": {"scale": [0.001, 0.001, 0.001], "translate": translate}},
            "links": [{"rel": "next", "href": nxt}] if nxt else []}


class Handler(http.server.BaseHTTPRequestHandler):
    log_message = lambda *a: None  # noqa: E731

    def do_GET(self):
        self.server.seen.append(self.path)
        body = self.server.pages[1 if "offset=" in self.path else 0]
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())


def main():
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    os.environ["CGML3_INDEX_CACHE_DIR"] = os.path.join(tempfile.mkdtemp(prefix="cmcj_"), "cache", "index")
    gr = import_module(f"{addon}.shared.georef")
    cu = import_module(f"{addon}.ops.cityjson_url")
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)

    from pyproj import Transformer
    lon, lat = 4.8924, 52.3731   # the 3DBAG default point: Amsterdam, Dam Square
    x, y = Transformer.from_crs("EPSG:4326", "EPSG:28992", always_xy=True).transform(lon, lat)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    srv.seen = []
    srv.pages = [page([feature("NL.TEST.1", 0)], [x, y, 0.0], nxt=f"{base}/items?offset=1"),
                 page([feature("NL.TEST.1", 0), feature("NL.TEST.2", 0)], [x + 20.0, y, 0.0])]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    p, area = bpy.context.scene.cgml3_cityjson_url, bpy.context.scene.cgml3_tiles3d
    check("3DBAG is the default CityJSON source", p.source == "NL_3DBAG" and p.bbox_crs == "EPSG:28992"
          and p.lod == "2.2")
    area.aoi_mode, area.lon, area.lat = 'SELECTION', 7.8494, 47.9959   # a 3D Tiles source left Freiburg
    p.source = "NL_3DBAG"   # choosing the source already shown still brings its point (get/set, not update)
    check("choosing the source sets the shared Lon/Lat point and Coordinate mode",
          abs(area.lon - lon) < 1e-5 and abs(area.lat - lat) < 1e-5 and area.aoi_mode == 'COORDINATE',
          f"{area.lon} {area.lat} {area.aoi_mode}")
    # a point outside the Netherlands is moved to the source's point before anything is downloaded
    area.lon, area.lat = 7.8494, 47.9959
    # moving the point also resets the source's URL: point the source itself at a 404, never at the real 3DBAG
    ca = import_module(f"{addon}.shared.cityjson_api")
    real = ca.SOURCES["NL_3DBAG"]
    ca.SOURCES["NL_3DBAG"] = dataclasses.replace(real, url=f"{base}/nothing")
    try:
        bpy.ops.cgml3.cityjson_url_load()
    except RuntimeError:
        pass
    check("Load moves a point outside the source to the source's point", abs(area.lon - lon) < 1e-5
          and abs(area.lat - lat) < 1e-5, f"{area.lon} {area.lat}")
    # no area given yet (new scene: Selection, nothing selected): Load uses the default point, Amsterdam
    area.aoi_mode, area.lon, area.lat = 'SELECTION', 9.9937, 53.5511
    try:
        bpy.ops.cgml3.cityjson_url_load()
    except RuntimeError:
        pass
    check("with no area given Load uses the default point (Amsterdam)", abs(area.lon - lon) < 1e-5
          and abs(area.lat - lat) < 1e-5 and area.aoi_mode == 'COORDINATE', f"{area.lon} {area.lat} {area.aoi_mode}")
    ca.SOURCES["NL_3DBAG"] = real
    check("the moves asked the test server, not the real service",
          not any(o.name.startswith("NL.IMBAG") for o in bpy.data.objects), len(bpy.data.objects))
    p.source, p.url, p.bbox_crs = "CUSTOM", f"{base}/items", "EPSG:28992"
    area.aoi_mode, area.lon, area.lat, area.buffer_m = 'COORDINATE', lon, lat, 50.0
    # the properties are float32: the point the operator sees moves by centimetres
    qx, qy = Transformer.from_crs("EPSG:4326", "EPSG:28992", always_xy=True).transform(area.lon, area.lat)
    try:
        res = bpy.ops.cgml3.cityjson_url_load()
    except RuntimeError as exc:
        res = str(exc)
    srv.shutdown()
    q = next((s for s in srv.seen if s.startswith("/items?bbox=")), "")   # the /nothing asks come first
    check("bbox sent in RD New around the point", f"bbox={qx - 50:.3f},{qy - 50:.3f}" in q, q)
    check("compound EPSG:7415 is the RD New frame, not UTM",
          gr.same_crs("EPSG:7415", "EPSG:28992") and not gr.same_crs("EPSG:7415", "EPSG:25832"))
    objs = {str(o.get("gml_id")): o for o in bpy.context.scene.objects if o.get("gml_id")}
    check("both buildings built once as city objects", res == {'FINISHED'} and {"NL.TEST.1", "NL.TEST.2"} <= set(objs)
          and all(objs[k].get("cgml3_feature") for k in ("NL.TEST.1", "NL.TEST.2")), f"{res} {sorted(objs)}")
    w = gr.world()
    check("scene CRS from the service (RD New + NAP)", w is not None and gr.same_crs(w.get(gr.CRS), "EPSG:28992"),
          str(w and w.get(gr.CRS)))
    if w is not None and "NL.TEST.2" in objs:
        ox, oy = float(w[gr.X_ORIGIN]), float(w[gr.Y_ORIGIN])
        meshes = [o for o in [objs["NL.TEST.2"], *objs["NL.TEST.2"].children_recursive] if o.type == 'MESH']
        pts = [o.matrix_world @ v.co for o in meshes for v in o.data.vertices]
        xmin, ymin = min(v.x for v in pts) + ox, min(v.y for v in pts) + oy
        check("second page's building at its own place (other transform)",
              abs(xmin - (x + 20.0)) < 1e-3 and abs(ymin - y) < 1e-3, f"{xmin - x:.4f} {ymin - y:.4f}")
    mats = {m.get("SurfaceTyp") for o in bpy.context.scene.objects if o.type == 'MESH' for m in o.data.materials if m}
    check("surfaces keep their CityJSON semantics", {"RoofSurface", "WallSurface", "GroundSurface"} <= mats, str(mats))

    print("FAILURES:", FAILURES)
    if FAILURES:
        raise SystemExit(1)


main()
