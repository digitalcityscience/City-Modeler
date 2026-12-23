"""Export audit (eval, network-free, not in the regression set): open each input (CityGML 2.0 / 3.0 or
CityJSON), export it as CityGML 3.0, CityGML 2.0 and CityJSON 2.0 (textures on), then per output:

- validity: XSD (CityGML), the CityJSON writer's self-check and, with CJVAL_PYTHON (a Python with cjvalpy), cjval;
  City Modeler's own geometry checks and, with
  CITYDOCTOR_VALIDATE_SH set, CityDoctor (CityGML only; also on the CityGML input, as the baseline);
- semantics: the input and the output read by the add-on's own readers (``citygml_reader`` /
  ``cityjson_reader``) and compared per city object: ids, type, attributes, boundary surfaces (count and
  area per class), openings, LoDs, addresses, children. Each output is compared with ITS INPUT only.

Usage (isolated profile):
  bash scripts/headless/run_regression.sh <out> eval_export_audit.py
  with EVAL_AUDIT_ARGS="<out_dir> <input> [<input> ...]" (default: the sample buildings + Railway LoD3)
Writes <out_dir>/audit.json and prints one line per input/output.
"""
import json
import math
import os
import shutil
import sys
import traceback
from collections import Counter
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402

AREA_TOL = 0.01      # relative: 1 % of a surface class's area
M = {}               # add-on modules


# ----------------------------------------------------------------------------- semantic summary

def _area(ring) -> float:
    n = [0.0, 0.0, 0.0]
    pts = [tuple(p[:3]) for p in ring]
    for a, b in zip(pts, pts[1:] + pts[:1]):
        n[0] += (a[1] - b[1]) * (a[2] + b[2])
        n[1] += (a[2] - b[2]) * (a[0] + b[0])
        n[2] += (a[0] - b[0]) * (a[1] + b[1])
    return math.sqrt(sum(c * c for c in n)) / 2


def _poly_area(poly) -> float:
    return _area(poly.exterior.coords) - sum(_area(r.coords) for r in poly.interiors)


def _lods(node) -> set:
    out = set()
    for key in node.geometries:
        try:
            out.add(M["ir"].parse_lod_key(key)[0])
        except Exception:  # noqa: BLE001
            out.add(key)
    return out


def _norm(v):
    if isinstance(v, float):
        return round(v, 3)
    if isinstance(v, (list, tuple)):
        return [_norm(x) for x in v]
    if isinstance(v, str):
        try:
            f = float(v)
            return round(f, 3) if math.isfinite(f) else v
        except ValueError:
            return v.strip()
    return v


def summarize(roots) -> dict:
    """``{id: {...}}`` of every city object (roots and their children)."""
    out = {}
    cw = M["cw"]

    def visit(n, parent=""):
        surf_n, surf_a, polys, lods = Counter(), Counter(), Counter(), set(_lods(n))
        openings = Counter()
        for b in getattr(n, "boundaries", ()):
            surf_n[b.surface_type] += 1
            for g in b.geometries.values():
                for p in g.polygons:
                    surf_a[b.surface_type] += _poly_area(p)
                    polys[b.surface_type] += 1
            lods |= _lods(b)
            for o in b.openings:   # 2.0 Door/Window = 3.0 DoorSurface/WindowSurface
                openings[o.feature_type.replace("Surface", "")] += 1
        for s in getattr(n, "spaces", ()):
            if s.feature_type in ("Window", "Door"):
                openings[s.feature_type] += 1
        attrs = {k: _norm(v) for k, v in cw.attributes(n).items()
                 if k not in ("creationDate",)}
        oid = cw.original_id(n) or n.gml_id
        out[oid] = {"type": n.feature_type, "parent": parent, "attrs": attrs, "surfaces": dict(surf_n),
                    "polygons": dict(polys), "area": {k: round(v, 2) for k, v in surf_a.items()},
                    "openings": dict(openings), "lods": sorted(str(x) for x in lods),
                    "addresses": len(n.attrs.addresses),
                    "children": sorted(cw.original_id(s) or s.gml_id for s in getattr(n, "spaces", ())
                                       if s.feature_type not in ("Window", "Door") and not s.interior)}
        for s in getattr(n, "spaces", ()):
            if s.feature_type not in ("Window", "Door") and not s.interior:
                visit(s, oid)

    for r in roots:
        visit(r)
    return out


def read_any(path):
    if path.lower().endswith((".json", ".jsonl")):
        with open(path, encoding="utf-8") as fh:
            return M["cj"].read_document(json.load(fh))
    from lxml import etree
    return M["gr_reader"].read_document(etree.parse(path).getroot(), upgrade=False)


def compare(src: dict, out: dict) -> list:
    """Differences of ``out`` against ``src`` as short texts."""
    diffs = []
    for oid in sorted(set(src) - set(out)):
        diffs.append(f"missing {src[oid]['type']} {oid}")
    for oid in sorted(set(out) - set(src)):
        diffs.append(f"extra {out[oid]['type']} {oid}")
    for oid in sorted(set(src) & set(out)):
        a, b = src[oid], out[oid]
        where = f"{a['type']} {oid}"
        if a["type"] != b["type"]:
            diffs.append(f"{where}: type {a['type']} -> {b['type']}")
        for k in sorted(set(a["attrs"]) | set(b["attrs"])):
            if a["attrs"].get(k) != b["attrs"].get(k):
                diffs.append(f"{where}: attribute {k} {a['attrs'].get(k)!r} -> {b['attrs'].get(k)!r}")
        for k in sorted(set(a["surfaces"]) | set(b["surfaces"])):
            if a["surfaces"].get(k, 0) != b["surfaces"].get(k, 0):
                diffs.append(f"{where}: {k} surfaces {a['surfaces'].get(k, 0)} -> {b['surfaces'].get(k, 0)}")
        for k in sorted(set(a["area"]) | set(b["area"])):
            x, y = a["area"].get(k, 0.0), b["area"].get(k, 0.0)
            if abs(x - y) > max(0.05, AREA_TOL * max(x, y)):
                diffs.append(f"{where}: {k} area {x} -> {y} m2")
        if a["openings"] != b["openings"]:
            diffs.append(f"{where}: openings {a['openings']} -> {b['openings']}")
        if a["lods"] != b["lods"]:
            diffs.append(f"{where}: LoDs {a['lods']} -> {b['lods']}")
        if a["addresses"] != b["addresses"]:
            diffs.append(f"{where}: addresses {a['addresses']} -> {b['addresses']}")
        if a["children"] != b["children"]:
            diffs.append(f"{where}: children {a['children']} -> {b['children']}")
    return diffs


# ----------------------------------------------------------------------------- validity

def geometry(path) -> dict:
    gc = M["gc"]
    return dict(gc.summary(gc.check_file(path)))


_CJVAL = ("import cjvalpy, sys\n"
          "v = cjvalpy.CJValidator([open(sys.argv[1], encoding='utf-8').read()])\n"
          "ok = v.validate()\n"
          "sys.stdout.buffer.write((('VALID' if ok else 'INVALID') + '\\n' + str(v.get_report())).encode('utf-8'))\n")


def cjval(path) -> str:
    """The official CityJSON validator (cjvalpy, pip, Python <= 3.12) through CJVAL_PYTHON: schema, semantics
    arrays, textures, duplicate / unused vertices. Not a geometry validator."""
    import subprocess
    py = os.environ.get("CJVAL_PYTHON")
    if not py:
        return "not set up"
    try:
        out = subprocess.run([py, "-I", "-c", _CJVAL, path], capture_output=True, timeout=300).stdout.decode("utf-8")
    except Exception as exc:  # noqa: BLE001
        return f"failed: {exc}"
    head, _, report = out.partition("\n")
    return "valid" if head == "VALID" else "invalid: " + " | ".join(
        line for line in report.splitlines() if line and not line.startswith(("===", "ok")))[:600]


def citydoctor(path) -> dict | str:
    v = os.environ.get("CITYDOCTOR_VALIDATE_SH")
    if not v:
        return "not set up"
    try:
        return M["cd"].parse_report(M["cd"].run(v, path))["global"]
    except Exception as exc:  # noqa: BLE001
        return f"failed: {exc}"


# ----------------------------------------------------------------------------- run

def fresh_scene():
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    for w in list(bpy.data.worlds):
        bpy.data.worlds.remove(w)
    for k in ("cgml_last_validation", "cgml_last_export"):
        bpy.context.scene.pop(k, None)


def audit(src, out_dir) -> dict:
    api = M["api"]
    name = os.path.basename(src).split(".")[0]
    work = os.path.join(out_dir, name)
    os.makedirs(work, exist_ok=True)
    local = os.path.join(work, os.path.basename(src))   # CityDoctor writes its report beside the file
    shutil.copy2(src, local)
    folder = os.path.dirname(src)   # texture images next to the input (imageURI is relative)
    for f in os.listdir(folder):
        if f.lower().endswith((".png", ".jpg", ".jpeg")):
            shutil.copy2(os.path.join(folder, f), os.path.join(work, f))
    rep = {"input": src, "outputs": {}}
    fresh_scene()
    try:
        r = bpy.ops.cgml3.import_gml_file(filepath=local, load_mode='ALL', import_appearance=True)
    except RuntimeError as exc:
        r = str(exc)
    rep["open"] = str(r)
    top = [o for o in bpy.context.scene.objects if o.get("cgml3_feature") and o.parent is None]
    rep["opened_objects"] = len(top)
    src_sum = summarize(read_any(local))
    rep["input_objects"] = Counter(v["type"] for v in src_sum.values())
    if not local.lower().endswith(".json"):
        rep["input_geometry"] = geometry(local)
        rep["input_citydoctor"] = citydoctor(local)
    else:
        rep["input_cjval"] = cjval(local)
    for tag, fmt, ver, ext in (("gml3", "citygml", "3.0", ".gml"), ("gml2", "citygml", "2.0", ".gml"),
                               ("cityjson", "cityjson", "3.0", ".city.json")):
        d = os.path.join(work, tag)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, name + ext)
        o = {}
        try:
            res = api.export(path, ver, format=fmt, xsd=True, textures=True)
            o["ok"], o["message"] = res.get("ok"), str(res.get("message"))[:300]
            o["xsd"] = (res.get("export") or {}).get("xsd") if fmt == "citygml" else "n/a (self-check)"
            o["warnings"] = res.get("warnings")
            if res.get("ok"):
                out_sum = summarize(read_any(path))
                o["objects"] = Counter(v["type"] for v in out_sum.values())
                o["semantic_diffs"] = compare(src_sum, out_sum)
                if fmt == "citygml":
                    o["geometry"] = geometry(path)
                    o["citydoctor"] = citydoctor(path)
                else:
                    o["cjval"] = cjval(path)
                o["appearance_files"] = len(os.listdir(os.path.join(d, "appearance"))) \
                    if os.path.isdir(os.path.join(d, "appearance")) else 0
        except Exception:  # noqa: BLE001
            o["crash"] = traceback.format_exc()[-1500:]
        rep["outputs"][tag] = o
        print("[audit]", name, "->", tag, json.dumps({k: o.get(k) for k in ("ok", "xsd", "geometry", "citydoctor", "cjval")},
                                                     default=str),
              f"{len(o.get('semantic_diffs') or [])} semantic diff(s)", "CRASH" if o.get("crash") else "")
    return rep


def main():
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    for key, mod in (("api", "shared.agent_api"), ("cw", "shared.cityjson_writer"), ("cj", "shared.cityjson_reader"),
                     ("gr_reader", "shared.citygml_reader"), ("ir", "shared.citygml_ir"),
                     ("gc", "shared.geometry_checks"), ("cd", "shared.citydoctor")):
        M[key] = import_module(f"{addon}.{mod}")
    args = (sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []) or \
        os.environ.get("EVAL_AUDIT_ARGS", "").split()
    out_dir = args[0]
    samples = os.environ.get("CITY_MODELER_SAMPLES") or os.path.expanduser("~/Desktop/blender_test_files/buildings")
    tf = os.path.join(HERE, "..", "..", "test_files", "Building")
    inputs = args[1:] or [os.path.join(samples, f) for f in sorted(os.listdir(samples))
                          if f.endswith((".gml", ".city.json"))] + [
        os.path.join(tf, "Railway_Scene_LoD3_CityGML3_Building_only.gml"),
        os.path.join(tf, "Railway_Scene_LoD3_CityGML2_Building_only.gml"),
        os.path.join(tf, "SemanticHierarchy_Appearance_FullAppearance_LoD3_CityGML3.gml")]
    os.makedirs(out_dir, exist_ok=True)
    report = []
    for src in inputs:
        try:
            report.append(audit(src, out_dir))
        except Exception:  # noqa: BLE001
            report.append({"input": src, "crash": traceback.format_exc()[-2000:]})
            print("[audit] CRASH", src)
    with open(os.path.join(out_dir, "audit.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=1, default=str)


main()
