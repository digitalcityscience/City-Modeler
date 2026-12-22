"""3DT-1 evaluation (not a regression test): Make City Object on 3D Tiles buildings vs CityGML semantics.

Loads the buildings of a 3D Tiles source around the reference buildings of a CityGML file, adopts
each reference building with Make City Object (ModelTyper auto assign) and compares, area-weighted,
the surface class ModelTyper gave each face with the class of the CityGML polygon the face lies in.
Run twice: as loaded (triangles) and with Weld + Merge coplanar triangles.

Usage (isolated profile; data stays outside the repo):
  blender -b --factory-startup --python eval_3dt01_make_city_object.py -- <tileset url> <citygml 2.0> <out.json> [preset]
"""
import json
import os
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))

import bpy  # noqa: E402
import numpy as np  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402

GML = "{http://www.opengis.net/gml}"
SURF = ("WallSurface", "RoofSurface", "GroundSurface", "OuterCeilingSurface", "OuterFloorSurface", "ClosureSurface")


def reference(path):
    """{building id: [(label, ring (n,3))]}; installation polygons are labelled 'Installation/<type>'."""
    out = {}

    def ring_pts(poly):
        ext = poly.find(f"{GML}exterior")
        pl = ext.find(f".//{GML}posList") if ext is not None else None
        if pl is not None:
            v = np.array(pl.text.split(), float).reshape(-1, 3)
        else:
            v = np.array([p.text.split() for p in ext.iter(f"{GML}pos")], float)
        return v[:-1] if len(v) > 1 and np.allclose(v[0], v[-1]) else v

    def walk(el, label, inst, acc):
        name = el.tag.split("}")[-1]
        if name == "BuildingInstallation":
            inst = True
        if name in SURF:
            label = name
        if name == "Polygon":
            acc.append((("Installation/" if inst else "") + (label or "Unclassified"), ring_pts(el)))
            return
        for c in el:
            walk(c, label, inst, acc)

    for b in ET.parse(path).getroot().iter("{http://www.opengis.net/citygml/building/2.0}Building"):
        acc = []
        walk(b, None, False, acc)
        out[b.get(f"{GML}id")] = acc
    return out


def label_of(point, polys):
    """Class of the reference polygon containing ``point`` (nearest plane, inside its outline)."""
    best, best_d = "none", 0.05
    for label, ring in polys:
        if len(ring) < 3:
            continue
        c = ring.mean(0)
        n = np.zeros(3)
        for i in range(len(ring)):
            a, b = ring[i] - c, ring[(i + 1) % len(ring)] - c
            n += np.cross(a, b)
        if np.linalg.norm(n) < 1e-9:
            continue
        n /= np.linalg.norm(n)
        d = abs(np.dot(point - c, n))
        if d >= best_d:
            continue
        ax = int(np.argmax(np.abs(n)))
        k = [i for i in range(3) if i != ax]
        x, y = point[k[0]], point[k[1]]
        r = ring[:, k]
        inside = False
        for i in range(len(r)):
            (x1, y1), (x2, y2) = r[i], r[i - 1]
            if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                inside = not inside
        if inside:
            best, best_d = label, d
    return best


def faces_with_class(obj, origin):
    out = []
    for o in [obj, *obj.children_recursive]:
        if o.type != 'MESH':
            continue
        mw = o.matrix_world
        for p in o.data.polygons:
            mat = o.data.materials[p.material_index] if o.data.materials else None
            cls = (mat.get("SurfaceTyp") or mat.get("surface_type")) if mat is not None else None
            out.append((str(cls or o.get("cgml3_feature") or "none"),
                        np.array(mw @ p.center) + origin, p.area))
    return out


def main():
    args = sys.argv[sys.argv.index("--") + 1:]
    url, gml_path, out_path = args[:3]
    preset = args[3] if len(args) > 3 else "HH_LOD3"
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    gr = import_module(f"{addon}.shared.georef")
    ref = reference(gml_path)
    allpts = np.vstack([r for polys in ref.values() for _, r in polys])
    from pyproj import Transformer
    lon, lat = Transformer.from_crs("EPSG:25832", "EPSG:4326", always_xy=True).transform(*allpts[:, :2].mean(0))
    report = {"tileset": url, "reference": os.path.basename(gml_path), "runs": {}}
    for variant, planar in (("as_loaded", False), ("weld_planar", True)):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        ensure_addon_enabled()
        p = bpy.context.scene.cgml3_tiles3d
        p.source, p.url = preset, url
        p.aoi_mode, p.lon, p.lat, p.buffer_m = 'COORDINATE', lon, lat, 150.0
        p.planar, p.weld, p.check_geometry = planar, planar, False
        bpy.ops.cgml3.tiles3d_load()
        w = gr.world()
        origin = np.array([float(w[gr.X_ORIGIN]), float(w[gr.Y_ORIGIN]), float(w[gr.Z_ORIGIN])])
        run = {}
        for gid, polys in ref.items():
            obj = bpy.data.objects.get(gid)
            if obj is None:
                run[gid] = {"error": "not loaded"}
                continue
            for o in bpy.context.scene.objects:
                o.select_set(False)
            obj.select_set(True)
            bpy.context.view_layer.objects.active = obj
            bpy.ops.cgml.make_citygml(identity='SAME')
            conf, total = defaultdict(float), 0.0
            for cls, centre, area in faces_with_class(obj, origin):
                truth = label_of(centre, polys)
                conf[f"{truth} -> {cls}"] += area
                total += area
            agree = sum(a for k, a in conf.items() if k.split(" -> ")[0] == k.split(" -> ")[1])
            own = sum(a for k, a in conf.items() if not k.startswith("Installation/") and not k.startswith("none"))
            agree_own = sum(a for k, a in conf.items() if not k.startswith("Installation/")
                            and k.split(" -> ")[0] == k.split(" -> ")[1])
            run[gid] = {"faces": len(obj.data.polygons), "gml_id": obj.get("gml_id"),
                        "area_m2": round(total, 1), "agreement": round(agree / total, 3) if total else None,
                        "agreement_without_installations": round(agree_own / own, 3) if own else None,
                        "confusion_m2": {k: round(v, 1) for k, v in sorted(conf.items(), key=lambda kv: -kv[1])}}
        report["runs"][variant] = run
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=1)
    print(json.dumps({v: {g: (r.get("agreement"), r.get("agreement_without_installations"), r.get("faces"))
                          for g, r in run.items()} for v, run in report["runs"].items()}, indent=1))


main()
