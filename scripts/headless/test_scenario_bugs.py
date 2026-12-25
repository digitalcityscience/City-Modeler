"""What the user scenarios and the chaos walk broke (tickets/ui-ux/05-scenarios-headless.md, F1-F6 and L1).

Usage: bash scripts/headless/run_regression.sh <out> test_scenario_bugs.py
"""
import filecmp
import io
import json
import os
import re
import shutil
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from importlib import import_module
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "..", "..", "test_files")
sys.path[:0] = [os.path.join(HERE, "..", "tests"), os.path.join(HERE, "pydeps")]

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled, footprint  # noqa: E402
import tiles3d_fixtures as fx  # noqa: E402

CS2_LOD2 = os.path.join(FIX, "Building", "CitySmith", "CS2_lod2.gml")
CS2_LOD3 = os.path.join(FIX, "Building", "CitySmith", "CS2_lod3.gml")
NEAR_ZERO = os.path.join(FIX, "Building", "SemanticHierarchy_Appearance_FullAppearance_LoD3_CityGML3.gml")
DELFT = os.path.join(FIX, "CityJSON", "3dbag_delft_5.city.json")
FAILURES = []


def check(label, cond, detail=""):
    print(f"  [{'OK' if cond else 'FAIL'}] {label}" + (f" - {detail}" if detail else ""))
    if not cond:
        FAILURES.append(label)


def call(op, **kw):
    """``(result set or None, error text, python output)`` of an operator."""
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(out):
        try:
            res, err = op(**kw), ""
        except RuntimeError as exc:
            res, err = None, str(exc)
    return res, err, out.getvalue()


def clear():
    if bpy.context.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    for blocks in (bpy.data.objects, bpy.data.meshes, bpy.data.materials, bpy.data.images, bpy.data.collections):
        bpy.data.batch_remove(list(blocks))
    world = bpy.data.worlds.get("World")
    for key in list(world.keys()) if world else ():
        del world[key]


def select(*objs):
    bpy.ops.object.select_all(action='DESELECT')
    for o in objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = objs[0] if objs else None


def features():
    return [o for o in bpy.data.objects if o.get("cgml3_feature")]


def blocks():
    return {n: {b.name for b in getattr(bpy.data, n)} for n in ("objects", "meshes", "materials", "images", "collections")}


# ------------------------------------------------------------------------------------------ F1
def large_file_question(addon):
    root = import_module(addon)
    cls = root.CGML3_OT_ImportGMLFile
    clear()

    class Foreground:   # background Blender loads everything without a question
        app = SimpleNamespace(background=False)

        def __getattr__(self, name):
            return getattr(bpy, name)
    real, always = root.bpy, cls.__dict__["_browse_recommended"]
    root.bpy, cls._browse_recommended = Foreground(), staticmethod(lambda ctx, summary: True)
    try:
        res, _err, _out = call(bpy.ops.cgml3.import_gml_file, filepath=CS2_LOD2)
        check("F1: a script without a choice loads nothing and is not told FINISHED", res == {'CANCELLED'} and not features(),
              str(res))
        said, dialogs = [], []
        op = SimpleNamespace(filepath=CS2_LOD2, load_mode='AUTO', from_browser=False, asking=False,
                             report=lambda level, text: said.append((level, text)))
        for name in ("_undecided", "_ask", "_answer_missing", "_sniff", "_cityjson_decision", "_browse_recommended"):
            f = cls.__dict__[name]
            setattr(op, name, getattr(cls, name) if isinstance(f, (staticmethod, classmethod)) else f.__get__(op))
        ctx = SimpleNamespace(window=None, window_manager=SimpleNamespace(
            invoke_props_dialog=lambda o, **kw: dialogs.append(o.load_mode) or {'RUNNING_MODAL'}))
        op._answer_missing(ctx, op._undecided(ctx))
        check("F1: the warning says why and what to do", said and said[0][0] == {'WARNING'}
              and all(t in said[0][1] for t in ("Nothing loaded", "Pick Buildings", "load_mode='ALL'")), str(said))
        ctx.window = object()
        check("F1: with a window a dialog asks, Pick Buildings first",
              cls.invoke(op, ctx, None) == {'RUNNING_MODAL'} and dialogs == ['BROWSE'], str(dialogs))
        res, _err, _out = call(bpy.ops.cgml3.import_gml_file, filepath=CS2_LOD2, load_mode='ALL', asking=True)
        check("F1: the answer Load All loads", res == {'FINISHED'} and features(), str(res))
    finally:
        root.bpy, cls._browse_recommended = real, always


# ------------------------------------------------------------------------------------- F2, F3
def tile_textures(tmp):
    from pyproj import Transformer
    clear()
    fix = fx.write_fixture(os.path.join(tmp, "tiles"), tex_split=8)
    lon, lat = Transformer.from_crs(fx.CRS, "EPSG:4326", always_xy=True).transform(*fix["center"])
    p = bpy.context.scene.cgml3_tiles3d
    p.source, p.url = "CUSTOM", fix["url"]
    for k, v in fx.source_kwargs().items():
        setattr(p, k, v)
    p.aoi_mode, p.lon, p.lat = 'COORDINATE', lon, lat

    def load(textures):
        p.with_textures = textures
        before = set(bpy.data.objects)
        call(bpy.ops.cgml3.tiles3d_load)
        ours = {}
        for o in bpy.context.scene.objects:
            if o.get("tiles3d_source_id"):
                ours.setdefault(o["tiles3d_source_id"], []).append(o)
        text = next(t for t in reversed(bpy.data.texts) if "tiles3d_load" in t.name).as_string()
        return ours, set(bpy.data.objects) - before, json.loads(text[text.index("{"):])

    def textured(o):
        return [any(n.type == 'TEX_IMAGE' for n in o.data.materials[f.material_index].node_tree.nodes)
                for f in o.data.polygons]

    plain, _new, _rec = load(False)
    n = len(plain)
    check("F3: loaded without textures", n > 3 and not any(o[0].data.uv_layers for o in plain.values()), str(n))
    first = plain["BLDG_TEX"][0]
    select(first)
    ours, new, _rec = load(True)
    check("F3: Textures on replaces them, none twice", len(ours) == n and all(len(v) == 1 for v in ours.values())
          and len(new) == n, f"{len(ours)} buildings, {len(new)} new")
    tex = ours["BLDG_TEX"][0]
    check("F3: same name, still selected", tex.name == "BLDG_TEX" and tex.select_get()
          and bpy.context.view_layer.objects.active == tex, tex.name)
    check("F2: 8 textured triangles, the part without UVs is plain", textured(tex) == [True] * 8 + [False] * 4
          and len(tex.data.uv_layers) == 1, str(textured(tex)))
    check("F2: no NaN in the UVs", all(d.uv.x == d.uv.x for d in tex.data.uv_layers[0].data))
    _ours, new, _rec = load(True)
    check("F3: the same setting again loads nothing", not new, str(new))

    ours["BLDG_A"][0].location.x += 1.0
    select(ours["BLDG_B"][0])
    bpy.ops.cgml.make_citygml(identity='SAME')
    kept = {ours[k][0].name for k in ("BLDG_A", "BLDG_B")}
    t3 = import_module(ensure_addon_enabled()[1] + ".ops.tiles3d")
    _replace, why = t3.texture_changes(bpy.context.scene, False)
    ours, new, _rec = load(False)
    check("F3: an edited and an adopted building stay, with the reason",
          why == {"BLDG_A": "edited since loading", "BLDG_B": "a city object now"} and kept <= {o.name for o in bpy.data.objects}
          and len(new) == n - 2 and len(ours) == n and all(len(v) == 1 for v in ours.values()), f"{why}, {len(new)} new")
    check("F3: the replaced image is gone", not any(textured(ours["BLDG_TEX"][0]))
          and not any(i.name.startswith("3D Tiles") for i in bpy.data.images), str([i.name for i in bpy.data.images]))

    clear()
    p.aoi_mode, p.lon, p.lat = 'COORDINATE', lon, lat
    real = t3._loaded_state

    def breaks(o, *materials):
        if o.name == "BLDG_TEX":
            raise ValueError("made up")
        return real(o, *materials)
    t3._loaded_state = breaks
    try:
        ours, _new, _rec = load(True)
    finally:
        t3._loaded_state = real
    check("F4: a tile building that fails leaves nothing", len(ours) == n - 1 and "BLDG_TEX" not in bpy.data.objects
          and "BLDG_TEX" not in bpy.data.meshes and len(bpy.data.meshes) == n - 1, str(sorted(ours)))


# ------------------------------------------------------------------------------------------ F4
def failed_import(addon):
    clear()
    bpy.ops.cgml3.import_gml_file(filepath=CS2_LOD2, load_mode='ALL')
    before = blocks()
    res, err, _out = call(bpy.ops.cgml3.import_gml_file, filepath=NEAR_ZERO, load_mode='ALL')
    left = {k: v - before[k] for k, v in blocks().items() if v - before[k]}
    check("F4: a failed import leaves nothing behind", res is None and not left, f"{res} {left}")
    check("F4: the error names what was removed", "SEMHIER_APP_FULL_BUILDING_V3" in err and "removed" in err, err[:300])

    clear()
    ub = import_module(addon + ".common.unified_builder")
    real, calls = ub.build_feature, []

    def breaks(payload, ctx):
        obj = real(payload, ctx)
        if payload.feature_type in ("Building", "BuildingPart"):
            calls.append(payload.gml_id)
            if len(calls) == 4:   # a part of the second building (each has one)
                raise ValueError("made up")
        return obj
    ub.build_feature = breaks
    try:
        res, _err, _out = call(bpy.ops.cgml3.import_gml_file, filepath=DELFT, load_mode='ALL')
    finally:
        ub.build_feature = real
    roots = [o for o in features() if o["cgml3_feature"] == "Building"]
    ids = {o["gml_id"] for o in features()}
    check("F4: the other buildings stay, the failed one is gone with its parts",
          res == {'FINISHED'} and len(roots) == 4 and not {calls[2], calls[3]} & ids
          and all(o.parent for o in features() if o["cgml3_feature"] != "Building"), f"{len(roots)} buildings, {calls[:4]}")
    check("F4: no mesh without an object", all(m.users for m in bpy.data.meshes))


# ------------------------------------------------------------------------------------------ F5
def joined_buildings(tmp, api):
    clear()
    names = []
    for x in (0.0, 30.0, 60.0):
        bpy.ops.cgml.building_new(points=footprint(centre=(x, 0.0, 0.0)))
        names.append(bpy.context.active_object.get("gml_id") or bpy.context.active_object.parent["gml_id"])
    roots = {o["gml_id"]: o for o in features() if o["cgml3_feature"] == "Building"}
    a, b, c = (roots[n] for n in names)
    select(*[o for r in (a, b) for o in (r, *r.children_recursive) if o.type == 'MESH'])
    bpy.ops.object.join()
    a = bpy.context.active_object
    for version in ("3.0", "2.0"):
        path = os.path.join(tmp, f"join{version}.gml")
        res, err, out = call(bpy.ops.cgml3.export_gml_file, filepath=path, citygml_version=version)
        check(f"F5: {version} refused without a traceback, the object and the way out named",
              res is None and "Traceback" not in out and f"'{a.name}'" in err and "Undo the join" in err
              and "delete this object" in err and not os.path.exists(path), err[:300] + out[-300:])
        select(c)
        res, err, _out = call(bpy.ops.cgml3.export_gml_file, filepath=path, citygml_version=version, scope='SELECTION')
        check(f"F5: {version} export of another building works", res == {'FINISHED'}, err)
    select(c)
    res, err, _out = call(bpy.ops.cgml.check_geometry)
    checked = json.loads(bpy.context.scene.get(api.LAST_VALIDATION_KEY) or "{}").get("buildings") or {}
    check("F5: Check Geometry on another building works", res == {'FINISHED'} and list(checked) == [c["gml_id"]],
          f"{res} {err} {list(checked)}")


# ------------------------------------------------------------------------------------------ F6
def hidden_buildings(tmp, api):
    clear()
    bpy.ops.cgml.building_new(points=footprint())
    root = next(o for o in features() if o["cgml3_feature"] == "Building")
    for o in (root, *root.children_recursive):
        o.hide_set(True)
    for op, name, kw in ((bpy.ops.cgml3.export_gml_file, "hidden3.gml", {"citygml_version": "3.0"}),
                         (bpy.ops.cgml3.export_gml_file, "hidden2.gml", {"citygml_version": "2.0"}),
                         (bpy.ops.cgml3.export_cityjson_file, "hidden.city.json", {})):
        path = os.path.join(tmp, name)
        res, err, _out = call(op, filepath=path, **kw)
        check(f"F6: {name}: refused, says hidden, no file", res is None and "hidden" in err
              and "nothing was written" in err and not os.path.exists(path), f"{res} {err[:200]}")
    path = os.path.join(tmp, "old.gml")
    with open(path, "w") as fh:
        fh.write("old")
    call(bpy.ops.cgml3.export_gml_file, filepath=path)
    check("F6: an older file at the path stays as it was", open(path).read() == "old")
    r = api.validate([root["gml_id"]])
    check("F6: Check Geometry says it too", not r["ok"] and "hidden" in r["message"], str(r["message"])[:200])
    root.hide_set(False)
    for o in root.children_recursive:
        o.hide_set(False)
    res, err, _out = call(bpy.ops.cgml3.export_gml_file, filepath=path)
    check("F6: shown again, it is written", res == {'FINISHED'} and "Building" in open(path, encoding="utf-8").read(), err)

    clear()
    src = shutil.copy(DELFT, os.path.join(tmp, "source.city.json"))
    bpy.ops.cgml3.import_gml_file(filepath=src, load_mode='ALL')
    roots = [o for o in features() if o["cgml3_feature"] == "Building"]
    roots[0].location.x += 1.0
    for o in features():
        o.hide_set(True)
    res, err, _out = call(bpy.ops.cgml3.save_cityjson_source)
    check("F6: Save into source refuses, the file is unchanged", res is None and "hidden" in err
          and filecmp.cmp(src, DELFT, shallow=False), f"{res} {err[:200]}")


# ------------------------------------------------------------------------------------------ L1
def installations(tmp):
    clear()
    bpy.ops.cgml3.import_gml_file(filepath=CS2_LOD3, load_mode='ALL')
    inst = [o for o in features() if o["cgml3_feature"] == "BuildingInstallation"]
    check("L1: installations without gml:id hang below their building",
          len(inst) == 14 and all(o.parent and o.parent["cgml3_feature"] == "Building" for o in inst), str(len(inst)))
    for version in ("2.0", "3.0"):
        path = os.path.join(tmp, f"inst{version}.gml")
        bpy.ops.cgml3.export_gml_file(filepath=path, citygml_version=version)
        text = open(path, encoding="utf-8").read()
        found = len(re.findall(r"<\w+:BuildingInstallation[ >]", text)), len(re.findall(r"<(?:\w+:)?cityObjectMember", text))
        check(f"L1: {version} writes all 14 inside the one building", found == (14, 1), str(found))


def main():
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    tmp = tempfile.mkdtemp(prefix="cm_scenario_bugs_")
    os.environ["CGML3_INDEX_CACHE_DIR"] = os.path.join(tmp, "cache", "index")
    api = import_module(addon + ".shared.agent_api")
    large_file_question(addon)
    tile_textures(tmp)
    failed_import(addon)
    joined_buildings(tmp, api)
    hidden_buildings(tmp, api)
    installations(tmp)
    print("FAILED: " + "; ".join(FAILURES) if FAILURES else "all scenario bugs stay fixed")
    raise SystemExit(1 if FAILURES else 0)


main()
