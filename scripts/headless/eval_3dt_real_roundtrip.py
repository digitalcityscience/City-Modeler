"""3DT real-data round trip (network, not in the regression set): Hamburg 3D Tiles -> Make City Object ->
export CityGML 3.0 / 2.0 / CityJSON -> City Modeler's geometry checks, per building.

Compares the loaded source ids with the buildings of the official CityGML of the same area (a JSON
``{gml_id: [x, y]}`` in EPSG:25832, e.g. from a scan of the Area1 LoD3 files).

Usage (isolated profile):
  bash scripts/headless/run_regression.sh <out> eval_3dt_real_roundtrip.py
  with EVAL_3DT_ARGS="<ids.json> <out_dir> <x> <y> [<buffer_m>] [<source key or url> ...]"
  and CITYDOCTOR_VALIDATE_SH=<...\tools\citydoctor\validate.cmd> to add CityDoctor (Hamburg Area1, 2026-12-22: 0 errors
  on the adopted tiles at two points; the official CityGML of the same buildings has 112 / 46 findings)
"""
import json
import os
import sys
import tempfile
import traceback
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402


def argv():
    a = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    return a or os.environ.get("EVAL_3DT_ARGS", "").split()


def tile_objects():
    return [o for o in bpy.context.scene.objects if o.get("tiles3d_source_id")]


def call(fn, *a, **k):
    try:
        return fn(*a, **k)
    except Exception as exc:  # noqa: BLE001 - recorded in the report
        return {"ok": False, "message": f"{type(exc).__name__}: {exc}"}


def run_source(src, ids, x, y, buffer_m, out, mods):
    api, t3 = mods["api"], mods["t3"]
    from pyproj import Transformer
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    p = bpy.context.scene.cgml3_tiles3d
    if src.startswith("http"):
        p.source, p.url = "CUSTOM", src
    else:
        p.source = src
    p.with_textures = "tex" in src.lower()
    lon, lat = Transformer.from_crs("EPSG:25832", "EPSG:4326", always_xy=True).transform(x, y)
    p.aoi_mode, p.lon, p.lat, p.buffer_m, p.check_geometry = 'COORDINATE', lon, lat, buffer_m, True
    rep = {"source": src, "point": [x, y], "buffer_m": buffer_m}
    try:
        rep["load"] = str(bpy.ops.cgml3.tiles3d_load())
    except RuntimeError as exc:
        rep["load"] = str(exc)
        return rep
    rep["load_record"] = json.loads(bpy.context.scene.get("cgml3_tiles3d_last", "{}"))
    w = mods["gr"].world()
    rep["origin"] = [float(w[k]) for k in (mods["gr"].X_ORIGIN, mods["gr"].Y_ORIGIN, mods["gr"].Z_ORIGIN)]
    objs = tile_objects()
    got = {str(o["tiles3d_source_id"]) for o in objs}
    near = {k for k, (a, b) in ids.items() if abs(a - x) <= buffer_m and abs(b - y) <= buffer_m}
    rep["ids"] = {"loaded": len(got), "citygml_centroid_in_aoi": len(near), "loaded_in_citygml": len(got & set(ids)),
                  "centroid_in_aoi_not_loaded": sorted(near - got)}
    rep["load_check"] = {o.name: json.loads(o.get("tiles3d_geometry_check", "{}")).get("codes") for o in objs}
    for o in bpy.context.scene.objects:
        o.select_set(o in objs)
    bpy.context.view_layer.objects.active = objs[0] if objs else None
    rep["adopt"] = str(call(bpy.ops.cgml.make_citygml, identity='SAME'))
    adopted = [o for o in objs if o.get("cgml3_feature")]
    rep["adopted"] = len(adopted)
    tag = src.rsplit("/", 2)[-2] if src.startswith("http") else src
    rep["export_all"] = {}
    for fmt, ver, ext in (("citygml", "3.0", "gml"), ("citygml", "2.0", "gml"), ("cityjson", "3.0", "city.json")):
        path = os.path.join(out, f"{tag}_{fmt}{ver if fmt == 'citygml' else ''}.{ext}")
        r = call(api.export, path, ver, format=fmt)
        rep["export_all"][f"{fmt}{ver if fmt == 'citygml' else ''}"] = {
            "ok": r.get("ok"), "message": str(r.get("message"))[:400], "warnings": r.get("warnings"),
            "xsd": (r.get("export") or {}).get("xsd")}
    per = {}
    for o in adopted:
        gid = str(o["gml_id"])
        w = [o.matrix_world @ v.co for v in o.data.vertices]
        row = {"bbox_local": [[round(min(p[i] for p in w), 3) for i in range(3)],
                              [round(max(p[i] for p in w), 3) for i in range(3)]],
               "faces": len(o.data.polygons)}
        for fmt, ver in (("citygml", "3.0"), ("cityjson", "3.0")):
            path = os.path.join(tempfile.mkdtemp(), "one." + ("gml" if fmt == "citygml" else "city.json"))
            r = call(api.export, path, ver, scope="IDS", gml_ids=[gid], format=fmt)
            row[fmt] = "ok" if r.get("ok") else str(r.get("message"))[:300]
        v = call(api.validate, [gid], "3.0")
        row["validate"] = (v.get("buildings") or {}).get(gid, {}).get("checks") if v.get("ok") else str(v.get("message"))[:300]
        per[gid] = row
    rep["per_building"] = per
    # CityDoctor on the whole set when it is set up (CITYDOCTOR_VALIDATE_SH or the preference)
    v = call(api.validate, [], "3.0", citydoctor=bool(os.environ.get("CITYDOCTOR_VALIDATE_SH")))
    rep["citydoctor"] = v.get("citydoctor") if v.get("ok") else str(v.get("message"))[:300]
    rep["summary"] = {"adopted": len(adopted),
                      "citygml_export_ok": sum(1 for r in per.values() if r["citygml"] == "ok"),
                      "cityjson_export_ok": sum(1 for r in per.values() if r["cityjson"] == "ok"),
                      "validate_clean": sum(1 for r in per.values() if r["validate"] == {}),
                      "finding_codes": sorted({c for r in per.values() if isinstance(r["validate"], dict)
                                               for c in r["validate"]})}
    return rep


def main():
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    a = argv()
    ids_path, out, x, y = a[0], a[1], float(a[2]), float(a[3])
    buffer_m = float(a[4]) if len(a) > 4 else 60.0
    sources = a[5:] or ["HH_LOD3"]
    os.makedirs(out, exist_ok=True)
    os.environ.setdefault("CGML3_INDEX_CACHE_DIR", os.path.join(out, "cache", "index"))
    mods = {"api": import_module(f"{addon}.shared.agent_api"), "t3": import_module(f"{addon}.ops.tiles3d"),
            "gr": import_module(f"{addon}.shared.georef")}
    ids = json.load(open(ids_path))
    report = []
    for src in sources:
        try:
            report.append(run_source(src, ids, x, y, buffer_m, out, mods))
        except Exception:  # noqa: BLE001
            report.append({"source": src, "crash": traceback.format_exc()})
        print("[3dt-eval]", json.dumps({k: report[-1].get(k) for k in ("source", "ids", "adopted", "export_all",
                                                                      "summary", "citydoctor", "crash")}))
    json.dump(report, open(os.path.join(out, "report.json"), "w"), indent=1, default=str)


main()
