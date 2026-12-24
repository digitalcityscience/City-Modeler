"""3DT-3: 3D Tiles building -> Make City Object -> CityGML 3.0, CityGML 2.0 and CityJSON hold the same model.

For every adopted building: each face of the scene is in each file, in the same building, with the same surface class
and corners (2 mm); every attribute of the source is there under its own name; the add-on's bookkeeping is not;
every reference resolves.

Usage: scripts/headless/run_regression.sh <out_dir> test_3dt03_adopt_export.py
Real tiles (network): TILES3D_LIVE="HH_LOD2 9.9937 53.5511 60"   (catalog key, lon, lat, buffer in metres)
"""
import json
import os
import sys
import tempfile
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path[:0] = [ROOT, HERE, os.path.join(HERE, "pydeps"), os.path.join(HERE, "..", "tests")]

import bpy  # noqa: E402
import numpy as np  # noqa: E402

import tiles3d_fixtures as fx  # noqa: E402
import xml.etree.ElementTree as ET  # noqa: E402
from addon_test_utils import ensure_addon_enabled  # noqa: E402
from shared import citygml_reader  # noqa: E402
from test_cj08_3dbag_export import FAILURES, check, dangling  # noqa: E402

TOL = 0.002


def scene_model(objs, origin):
    """``{gml_id: ([(class, corners)], {source attribute names})}``"""
    out = {}
    for o in objs:
        faces = []
        for p in o.data.polygons:
            m = o.data.materials[p.material_index]
            faces.append((str(m.get("SurfaceTyp")),
                          np.array([list(o.matrix_world @ o.data.vertices[v].co) for v in p.vertices]) + origin))
        attrs = {k: v for k, v in json.loads(o["tiles3d_attributes_json"]).items() if v not in (None, "", [], {})}
        attrs.pop("creationDate", None)   # CityGML's own element, not a generic attribute
        attrs.update({"source_3dtiles_id": 1, "source_3dtiles_url": 1})
        if o.get("tiles3d_attribution"):
            attrs["source_3dtiles_attribution"] = 1
        out[str(o["gml_id"])] = (faces, attrs)
    return out


def gml_model(path):
    out = {}

    def walk(node, faces):
        for b in node.boundaries:
            for g in b.geometries.values():
                for p in getattr(g, "polygons", ()) or ():
                    c = np.array(p.exterior.coords, float)
                    faces.append((b.surface_type, c[:-1] if np.allclose(c[0], c[-1]) else c))
        for c in node.spaces:
            walk(c, faces)
    for r in citygml_reader.read_document(ET.parse(path).getroot()):
        faces = []
        walk(r, faces)
        out[r.gml_id] = (faces, {a.name: a.value for a in r.attrs.generic_attributes})
    return out


def json_model(path):
    doc = json.load(open(path, encoding="utf-8"))
    v = np.array(doc["vertices"]) * doc["transform"]["scale"] + doc["transform"]["translate"]
    out = {}
    for oid, obj in doc["CityObjects"].items():
        faces = []
        for g in obj.get("geometry") or ():
            solid = g["type"] == "Solid"
            for shell, vals in zip(g["boundaries"] if solid else [g["boundaries"]],
                                   g["semantics"]["values"] if solid else [g["semantics"]["values"]]):
                faces += [(g["semantics"]["surfaces"][s]["type"], v[f[0]]) for f, s in zip(shell, vals)]
        out[oid] = (faces, {k: v for k, v in (obj.get("attributes") or {}).items() if k != "creationDate"})
    return out


def same_ring(a, b):
    return len(a) == len(b) and any(np.abs(np.roll(b, -k, axis=0) - a).max() <= TOL
                                    for k in np.nonzero(np.abs(b - a[0]).max(axis=1) <= TOL)[0])


def unmatched(want, got):
    rest, lost = list(got), []
    for cls, ring in want:
        i = next((i for i, (c, r) in enumerate(rest) if c == cls and same_ring(ring, r)), None)
        if i is None:
            lost.append((cls, len(ring), ring.mean(axis=0).round(2).tolist()))
        else:
            rest.pop(i)
    return lost, [(c, len(r), r.mean(axis=0).round(2).tolist()) for c, r in rest]


def main():
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    tmp = sys.argv[sys.argv.index("--") + 1] if "--" in sys.argv and sys.argv[-1] != "--" else tempfile.mkdtemp("cm3dt3")
    os.environ["CGML3_INDEX_CACHE_DIR"] = os.path.join(tmp, "cache", "index")
    gr = import_module(f"{addon}.shared.georef")
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    p = bpy.context.scene.cgml3_tiles3d
    live = os.environ.get("TILES3D_LIVE", "").split()
    if live:
        p.source, p.lon, p.lat, p.buffer_m = live[0], float(live[1]), float(live[2]), float(live[3])
    else:
        from pyproj import Transformer
        fix = fx.write_fixture(os.path.join(tmp, "tiles"))
        p.source, p.url = "CUSTOM", fix["url"]
        for k, v in fx.source_kwargs().items():
            setattr(p, k, v)
        p.lon, p.lat = Transformer.from_crs(fx.CRS, "EPSG:4326", always_xy=True).transform(*fix["center"])
    p.aoi_mode = 'COORDINATE'
    check("loads", bpy.ops.cgml3.tiles3d_load() == {'FINISHED'})
    objs = [o for o in bpy.context.scene.objects if o.get("tiles3d_source_id")]
    for o in bpy.context.scene.objects:
        o.select_set(o in objs)
    bpy.context.view_layer.objects.active = objs[0]
    check("adopted", bpy.ops.cgml.make_citygml(identity='SAME') == {'FINISHED'})
    w = gr.world()
    want = scene_model(objs, np.array([float(w[k]) for k in (gr.X_ORIGIN, gr.Y_ORIGIN, gr.Z_ORIGIN)]))
    faces = sum(len(f) for f, _a in want.values())
    print(f"{len(objs)} buildings, {faces} faces, {sum(len(a) for _f, a in want.values())} source attributes; "
          f"materials {dict(objs[0].data.materials[0].items())}")

    for label, name, run, read in (
            ("CityGML 3.0", "t3.gml", lambda f: bpy.ops.cgml3.export_gml_file(filepath=f, citygml_version='3.0'), gml_model),
            ("CityGML 2.0", "t2.gml", lambda f: bpy.ops.cgml3.export_gml_file(filepath=f, citygml_version='2.0'), gml_model),
            ("CityJSON", "t.city.json", lambda f: bpy.ops.cgml3.export_cityjson_file(filepath=f), json_model)):
        path = os.path.join(tmp, name)
        if os.path.exists(path):
            os.remove(path)
        bpy.ops.object.select_all(action='DESELECT')
        try:
            res = run(path)
        except RuntimeError as e:
            res = str(e)
        check(f"{label}: exported", res == {'FINISHED'} and os.path.isfile(path), res)
        if not os.path.isfile(path):
            continue
        got = read(path)
        check(f"{label}: same buildings", set(got) == set(want), f"{list(set(got) ^ set(want))[:4]}")
        skipped = json.loads(bpy.context.scene["cgml_last_export"]).get("geometry_skipped") or []
        check(f"{label}: no face without area after Make City Object", not skipped, skipped[:2])
        bad = {k: d for k in want if k in got for d in [unmatched(want[k][0], got[k][0])] if d[0] or d[1]}
        check(f"{label}: all {faces} faces with their building, class and corners", not bad,
              f"{len(bad)} buildings, e.g. {[(k, d[0][:2], d[1][:2]) for k, d in list(bad.items())[:2]]}")
        # the 2.0 writer never writes names that start with an underscore
        names = {k: {n for n in v[1] if "2.0" not in label or not n.startswith("_")} for k, v in want.items()}
        bad = {k: (sorted(names[k] - set(got[k][1])), sorted(set(got[k][1]) - names[k]))
               for k in want if k in got and names[k] ^ set(got[k][1])}
        check(f"{label}: the source's attributes under their own names, nothing of the add-on", not bad,
              f"{len(bad)} buildings, e.g. {list(bad.items())[:1]}")
        if name.endswith(".gml"):
            check(f"{label}: every reference resolves", not dangling(path), dangling(path)[:3])
    print(f"RESULT {len(FAILURES)} failure(s)")
    if FAILURES:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
