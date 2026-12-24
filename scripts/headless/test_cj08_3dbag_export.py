"""CJ-08: official data goes out again untouched. Opens a 3DBAG excerpt (real file, with the collapsed triangles
the official data has: two corners equal after rounding to 1 mm) and exports it without any edit as CityJSON 2.0,
CityGML 3.0 and CityGML 2.0.

- no export is refused; what was left out is in the record (``geometry_skipped``) and is only what is no surface
- every other polygon of the source is in the file, in the same city object, with the same surface class
- every id reference (Solid shell -> polygon) in the CityGML files resolves

Usage: scripts/headless/run_regression.sh <out_dir> test_cj08_3dbag_export.py
Another file: CJ08_SOURCE=<file.city.json> (e.g. a whole 3DBAG tile).
"""
import json
import os
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path[:0] = [ROOT, HERE, os.path.join(HERE, "pydeps"), os.path.join(HERE, "..", "tests")]

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402
from shared import citygml_reader  # noqa: E402

SRC = os.environ.get("CJ08_SOURCE") or os.path.join(ROOT, "test_files", "CityJSON", "3dbag_delft_5.city.json")
LOD = "2.2"
FAILURES = []


def check(label, condition, detail=""):
    print(("[PASS] " if condition else "[FAIL] ") + label + ("" if condition else f" - {detail}"))
    if not condition:
        FAILURES.append(label)


def ring_key(points):
    """1 mm points of a ring, repeated corners removed, from its smallest corner on (direction kept)."""
    pts = [tuple(round(c * 1000) for c in p) for p in points]
    pts = [p for i, p in enumerate(pts) if p != pts[i - 1]]
    if len(set(pts)) < 3:
        return None
    return min(tuple(pts[i:] + pts[:i]) for i in range(len(pts)))


def area_mm2(key):
    n = [0, 0, 0]
    o = key[0]
    for a, b in zip(key, key[1:] + key[:1]):
        a, b = [a[i] - o[i] for i in range(3)], [b[i] - o[i] for i in range(3)]
        for i in range(3):
            n[i] += a[(i + 1) % 3] * b[(i + 2) % 3] - a[(i + 2) % 3] * b[(i + 1) % 3]
    return sum(c * c for c in n) ** 0.5 / 2


def surfaces_json(path):
    """``Counter{(object, class, exterior, interiors)}`` and the number of collapsed polygons of ``LOD``."""
    doc = json.load(open(path, encoding="utf-8"))
    s, t, v = doc["transform"]["scale"], doc["transform"]["translate"], doc["vertices"]
    out, collapsed = Counter(), 0
    for oid, obj in doc["CityObjects"].items():
        for g in obj.get("geometry") or ():
            if g["lod"] != LOD:
                continue
            solid = g["type"] == "Solid"
            shells = g["boundaries"] if solid else [g["boundaries"]]
            values = g["semantics"]["values"] if solid else [g["semantics"]["values"]]
            for shell, vals in zip(shells, values):
                for face, val in zip(shell, vals):
                    rings = [ring_key([[v[i][k] * s[k] + t[k] for k in range(3)] for i in r]) for r in face]
                    if rings[0] is None or area_mm2(rings[0]) <= 1:
                        collapsed += 1
                        continue
                    out[(oid, g["semantics"]["surfaces"][val]["type"], rings[0],
                         frozenset(r for r in rings[1:] if r))] += 1
    return out, collapsed


def attributes_json(path):
    """``{object: (type, parents, attributes)}`` (null, booleans, numbers, text as they are)."""
    doc = json.load(open(path, encoding="utf-8"))
    return {k: (o["type"], o.get("parents"), o.get("attributes") or {}) for k, o in doc["CityObjects"].items()}


def same_value(a, b):
    """Same JSON type and value; a number may differ by the writer's last digit."""
    return type(a) is type(b) and (a == b or (isinstance(a, float) and abs(a - b) <= 1e-9))


def attributes_gml(path):
    """``{feature: {generic attribute names}}`` of a CityGML file."""
    out = {}

    def walk(node):
        out[node.gml_id] = {a.name for a in node.attrs.generic_attributes}
        for c in node.spaces:
            walk(c)
    for r in citygml_reader.read_document(ET.parse(path).getroot()):
        walk(r)
    return out


def surfaces_gml(path):
    """The same Counter of a CityGML file, by the City Modeler reader."""
    out = Counter()

    def walk(node, owner):
        for b in node.boundaries:
            for g in b.geometries.values():
                for p in getattr(g, "polygons", ()) or ():
                    ext = ring_key(p.exterior.coords)
                    if ext:
                        out[(owner, b.surface_type, ext,
                             frozenset(filter(None, (ring_key(r.coords) for r in p.interiors))))] += 1
        for c in node.spaces:
            walk(c, c.gml_id)
    for r in citygml_reader.read_document(ET.parse(path).getroot()):
        walk(r, r.gml_id)
    return out


def near(a, b):
    """Two rings of ``ring_key`` with every corner within 1 mm per axis, from any start corner."""
    return len(a) == len(b) and any(all(abs(p[i] - q[i]) <= 1 for p, q in zip(a, b[k:] + b[:k]) for i in range(3))
                                    for k in range(len(b)))


def compare(label, want, got):
    lost, extra = want - got, got - want
    for k in list(lost.elements()):   # a source with sub-millimetre digits may round to the next millimetre
        twin = next((e for e in extra if e[:2] == k[:2] and near(k[2], e[2]) and len(e[3]) == len(k[3])
                     and all(any(near(r, q) for q in e[3]) for r in k[3])), None)
        if twin:
            lost, extra = lost - Counter([k]), extra - Counter([twin])
    check(f"{label}: all {sum(want.values())} polygons with their object, class and corners", not lost and not extra,
          f"{sum(lost.values())} lost {list(lost)[:2]}, {sum(extra.values())} extra {list(extra)[:2]}")


def dangling(path):
    root = ET.parse(path).getroot()
    ids = {v for e in root.iter() for k, v in e.attrib.items() if k.endswith("}id")}
    return [v for e in root.iter() for k, v in e.attrib.items()
            if k.endswith("}href") and v.startswith("#") and v[1:] not in ids]


class Layout:
    """Records what a panel draws (there is no UI in -b)."""
    def __init__(self, seen=None):
        self.__dict__["seen"] = [] if seen is None else seen

    def __getattr__(self, name):
        return lambda *a, **k: Layout(self.seen)

    def label(self, text="", **k):
        self.seen.append(text)

    def operator(self, idname, **k):
        self.seen.append(idname)


def save_tab(addon, out):
    """The Save tab: result with the left-out polygons, their list on the Check tab, and a refused export."""
    from types import SimpleNamespace
    er = import_module(f"{addon}.ui.export_result")
    vf = import_module(f"{addon}.shared.validation_findings")
    ctx, scene, wm = bpy.context, bpy.context.scene, bpy.context.window_manager
    said = []
    op = SimpleNamespace(asked=True, report=lambda level, text: said.append((level, text)))

    def drawn():
        lay = Layout()
        er.draw_result(lay, ctx)
        return " ".join(lay.seen)
    left_out = json.loads(scene["cgml_last_export"])["geometry_skipped"]
    check("Save tab: silent about an export made by a script", drawn() == "", drawn())
    er.done(op, scene, json.loads(scene["cgml_last_export"])["path"])
    check("Save tab: names the file and the left-out polygons", "Exported: a2.gml" in drawn()
          and f"{len(left_out)} polygon(s) without area" in drawn() and "cgml.list_left_out" in drawn(), drawn())
    found = er.faces_without_area(scene)
    check("file dialog: the check counts what the export leaves out", sum(found.values()) == len(left_out), found)
    lay = Layout()
    er.draw_check(lay, ctx, found, "source.city.json")
    check("file dialog: says it and warns about the source file", "without area" in " ".join(lay.seen)
          and "source.city.json" in " ".join(lay.seen), lay.seen)
    bpy.ops.cgml.list_left_out()
    rows = vf.rows(json.loads(scene["cgml_last_validation"]))
    check("the Check tab lists each left-out polygon with its corners", len(rows) == len(left_out)
          and all(r["rings"] and len(r["rings"][0]) >= 3 for r in rows) and wm.cgml_panel_tab == 'CHECK', rows[:2])
    val = import_module(f"{addon}.ops.validation")
    check("a list of left-out polygons is not a check", val.save_verdict(ctx)[0] == "not checked"
          and "left out" in val.verdict(scene)[0], val.verdict(scene))
    er.failed(op, scene, os.path.join(out, "x.gml"), "the reason in full", "CityGML Export")
    check("Save tab: a refused export says why, no popup", "Not exported: x.gml" in drawn() and "the reason in full" in drawn()
          and said == [({'WARNING'}, "CityGML Export cancelled: see the Save tab")] and wm.cgml_panel_tab == 'SAVE',
          f"{drawn()} {said}")
    bpy.ops.cgml.clear_export_result()
    check("Save tab: the message can be closed", drawn() == "", drawn())
    api = import_module(f"{addon}.shared.agent_api")
    gid = left_out[0]["feature"]
    res = api.validate([gid.rsplit("-", 1)[0]])
    codes = [b["checks"].get("GE_R_TOO_FEW_POINTS", 0) for b in (res.get("buildings") or {}).values()]
    check("the geometry check runs on such a building and lists the polygon", res["ok"] and sum(codes) > 0,
          str(res)[:400])


def main():
    out = sys.argv[sys.argv.index("--") + 1]
    os.makedirs(out, exist_ok=True)
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    want, collapsed = surfaces_json(SRC)
    check("the source has collapsed polygons (else this test proves nothing)", collapsed > 0, collapsed)
    check("opens", bpy.ops.cgml3.import_gml_file(filepath=SRC, cityjson_lod=LOD) == {'FINISHED'})

    for label, name, run, read in (
            ("CityJSON", "a.city.json", lambda p: bpy.ops.cgml3.export_cityjson_file(filepath=p),
             lambda p: surfaces_json(p)[0]),
            ("CityGML 3.0", "a3.gml", lambda p: bpy.ops.cgml3.export_gml_file(filepath=p, citygml_version='3.0'),
             surfaces_gml),
            ("CityGML 2.0", "a2.gml", lambda p: bpy.ops.cgml3.export_gml_file(filepath=p, citygml_version='2.0'),
             surfaces_gml)):
        path = os.path.join(out, name)
        if os.path.exists(path):
            os.remove(path)
        try:
            res = run(path)
        except RuntimeError as e:
            res = str(e)
        check(f"{label}: untouched official data is exported", res == {'FINISHED'} and os.path.isfile(path), res)
        if not os.path.isfile(path):
            continue
        compare(label, want, read(path))
        skipped = json.loads(bpy.context.scene["cgml_last_export"]).get("geometry_skipped") or []
        check(f"{label}: the record names the {collapsed} collapsed polygon(s)", len(skipped) == collapsed,
              f"{len(skipped)}: {skipped[:3]}")
        if name.endswith(".json"):
            rec = json.loads(bpy.context.scene["cgml_last_export"])
            check(f"{label}: valid for cjval, the official validator", rec["cjval"] == "valid", rec["cjval_lines"])
            a, b = attributes_json(SRC), attributes_json(path)
            bad = [(k, n, a[k][2].get(n), b[k][2].get(n)) for k in b if k in a for n in {**a[k][2], **b[k][2]}
                   if n not in a[k][2] or n not in b[k][2] or not same_value(a[k][2][n], b[k][2][n])]
            bad += [(k, a[k][:2], b[k][:2]) for k in b if k in a and a[k][:2] != b[k][:2]]
            check(f"{label}: same objects, parents and attributes", set(a) == set(b) and not bad,
                  f"{len(bad)} differ, e.g. {bad[:2]}; objects {set(a) ^ set(b)}")
        if name.endswith(".gml"):
            want_attrs = {k: {n for n, v in attrs.items() if v not in (None, "")}
                          for k, (_type, _parents, attrs) in attributes_json(SRC).items()}
            got = attributes_gml(path)
            bad = {k: sorted(v - got.get(k, set())) for k, v in want_attrs.items() if v - got.get(k, set())}
            check(f"{label}: every attribute of every object", not bad, f"{len(bad)} objects, e.g. {list(bad.items())[:1]}")
            d = dangling(path)
            check(f"{label}: every reference resolves", not d, d[:5])
    save_tab(addon, out)
    print(f"RESULT {len(FAILURES)} failure(s)")
    if FAILURES:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
