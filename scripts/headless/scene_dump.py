# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
"""Every datablock an import leaves, as JSON, for each way to load: run it before and after a change that must not alter
the scene, then compare. ``test_jobs_build.py`` uses ``dump()`` as well.

  bash scripts/headless/run_scene_dump.sh <out_dir> [case ...]
  python scripts/headless/scene_dump.py --compare <before_dir> <after_dir>
"""
import glob
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", ".."))
PERF = os.environ.get("CITY_MODELER_PERF_DATA") or os.path.join(ROOT, "..", "perf-data")
S_GML = os.path.join(PERF, "S.gml")
# made of a fresh uuid / a temporary file's name on every import
RANDOM = [(re.compile(r"ID_[0-9a-f]{32}"), "ID_random"), (re.compile(r'("tiles3d_uuid": )"[^"]+"'), r'\1"uuid"'),
          (re.compile(r"(CityGML[23]:\w+?)_[a-z0-9_]{8}(?=[\".])"), r"\1_tmp"),
          (re.compile(r"[A-Za-z]:[^\"]*?[Tt]emp[\\/][^\"]*?([^\"\\/]+)\""), r'<temp>/\1"'),
          (re.compile(r" in \d+\.\d s"), " in ? s")]


def compare(a, b):
    bad = 0
    for path in sorted(glob.glob(os.path.join(a, "*.json"))):
        name = os.path.basename(path)
        if not os.path.exists(os.path.join(b, name)):
            print("MISSING", name)
            bad += 1
            continue
        x, y = (json.load(open(os.path.join(d, name), encoding="utf-8")) for d in (a, b))
        times = x.pop("seconds"), y.pop("seconds")
        lines = [f"{kind}: {text}" for kind in x for text in _diff(x[kind], y.get(kind))]
        bad += bool(lines)
        print("DIFF" if lines else "same", name, "objects:", len(x["objects"]), "seconds:", *times)
        for text in lines[:12]:
            print("    ", text[:400])
    print("DIFFERENT:", bad)
    return bad


def _diff(x, y):
    if x == y:
        return
    if isinstance(x, list) and isinstance(y, list) and x and isinstance(x[0], dict):
        left, right = [json.dumps(i, sort_keys=True) for i in x], [json.dumps(i, sort_keys=True) for i in y]
        only = [json.loads(t) for t in left if t not in set(right)], [json.loads(t) for t in right if t not in set(left)]
        if not any(only):
            yield "other order"
        for i, j in zip(*only):
            for k in i:
                if i[k] != j.get(k):
                    yield f"{i.get('name')} / {j.get('name')}: {k}: {str(i[k])[:150]} -> {str(j.get(k))[:150]}"
        if len(only[0]) != len(only[1]):
            yield f"{len(only[0])} only before, {len(only[1])} only after"
    else:
        yield f"{str(x)[:180]} -> {str(y)[:180]}"


def _props(block):
    from t11a_import_snapshot import _plain
    return {k: _plain(block[k]) for k in block.keys() if k not in ("cycles", "cgml3") and not k.startswith("_RNA")}


def _digest(seq, attr, n, dtype):
    import numpy as np
    out = np.empty(len(seq) * n, dtype)
    seq.foreach_get(attr, out)
    return hashlib.sha1(out.tobytes()).hexdigest()


def dump(scene=None):
    import bpy
    scene = scene or bpy.context.scene
    layer = bpy.context.view_layer
    layer.update()

    def mesh(me):
        d = {"name": me.name, "props": _props(me), "users": me.users, "n": [len(me.vertices), len(me.loops), len(me.polygons)],
             "co": _digest(me.vertices, "co", 3, "f4"), "loops": _digest(me.loops, "vertex_index", 1, "i4"),
             "polys": [_digest(me.polygons, a, 1, t) for a, t in (("loop_start", "i4"), ("material_index", "i4"),
                                                                 ("use_smooth", "?"))],
             "materials": [m.name if m else None for m in me.materials],
             "uv": [[u.name, u.active, _digest(u.uv, "vector", 2, "f4")] for u in me.uv_layers],
             "attributes": []}
        for a in me.attributes:
            n, dtype, attr = {'INT': (1, "i4", "value"), 'FLOAT': (1, "f4", "value"), 'BOOLEAN': (1, "?", "value"),
                              'FLOAT_COLOR': (4, "f4", "color"), 'BYTE_COLOR': (4, "f4", "color"),
                              'FLOAT_VECTOR': (3, "f4", "vector")}.get(a.data_type, (0, "", ""))
            d["attributes"].append([a.name, a.domain, a.data_type, _digest(a.data, attr, n, dtype) if n else len(a.data)])
        d["attributes"].sort()
        return d

    def material(m):
        images = [n.image.name if n.image else None for n in m.node_tree.nodes if n.type == 'TEX_IMAGE'] if m.node_tree else []
        # a plain surface's shared shader (``plain_surface``) and a Principled node of its own count as the same
        shader = [n for n in m.node_tree.nodes if n.type == 'BSDF_PRINCIPLED' or n.name == "Principled BSDF"] if m.node_tree else []
        nodes = sorted([n.name, "SHADER" if n in shader else n.type] for n in m.node_tree.nodes) if m.node_tree else []
        return {"name": m.name, "props": _props(m), "users": m.users, "color": list(m.diffuse_color), "images": images,
                "nodes": nodes, "render": m.surface_render_method,
                "values": [[list(n.inputs["Base Color"].default_value), n.inputs["Roughness"].default_value,
                            n.inputs["Alpha"].default_value] for n in shader]}

    def collection(c):
        return {"name": c.name, "props": _props(c), "users": c.users, "objects": [o.name for o in c.objects],
                "children": [x.name for x in c.children], "hide": [c.hide_viewport, c.hide_render, c.hide_select]}

    def layers(lc):
        return [lc.name, lc.exclude, lc.hide_viewport, [layers(x) for x in lc.children]]

    objects = [{"name": o.name, "type": o.type, "data": o.data.name if o.data else None, "parent": o.parent.name if o.parent else None,
                "props": _props(o), "users": o.users, "collections": sorted(c.name for c in o.users_collection),
                "world": [list(r) for r in o.matrix_world], "basis": [list(r) for r in o.matrix_basis],
                "inverse": [list(r) for r in o.matrix_parent_inverse], "slots": [[s.name, s.link] for s in o.material_slots],
                "show": [o.hide_viewport, o.hide_render, o.hide_select, o.display_type, o.name in layer.objects and o.hide_get(),
                         o.name in layer.objects and o.select_get()]} for o in bpy.data.objects]
    world = scene.world
    skip = re.compile(r"seconds|time$|tiles3d_last")
    out = {"objects": objects, "meshes": [mesh(m) for m in bpy.data.meshes], "materials": [material(m) for m in bpy.data.materials],
           "images": [{"name": i.name, "path": i.filepath, "size": list(i.size), "users": i.users} for i in bpy.data.images],
           "collections": [collection(scene.collection), *(collection(c) for c in bpy.data.collections)],
           "layers": layers(layer.layer_collection),
           "worlds": [{"name": w.name, "props": _props(w), "scene": w == world} for w in bpy.data.worlds],
           "scene": {**{k: v for k, v in _props(scene).items() if not skip.search(k)},
                     "last": [getattr(scene.cgml3, f"last_import_{k}") for k in ("total", "imported", "filtered")],
                     "active": layer.objects.active.name if layer.objects.active else None}}
    for w in out["worlds"]:   # {path: {loaded, size and time of the file, ...}}
        sources = json.loads(w["props"].get("cgml_cityjson_sources") or "{}")
        w["props"]["cgml_cityjson_sources"] = {os.path.basename(k): {a: b for a, b in v.items() if a != "stat"}
                                               for k, v in sources.items()}
    text = json.dumps(out, sort_keys=True, default=str)
    for pattern, to in RANDOM:
        text = pattern.sub(to, text)
    out = json.loads(text)
    for kind in ("objects", "meshes", "materials", "images", "worlds", "collections"):
        out[kind].sort(key=lambda d: json.dumps(d, sort_keys=True))
    return out


# ------------------------------------------------------------------------------------------------------- the ways to load
def new_scene(world=True):
    import bpy
    from addon_test_utils import ensure_addon_enabled
    bpy.ops.wm.read_homefile(use_empty=True)
    ok, addon = ensure_addon_enabled()
    assert ok, addon
    if world:
        bpy.context.scene.world = bpy.data.worlds.new("World")
    bpy.context.scene.cgml3.xsd_validate = False
    return lambda name: import_module(f"{addon}.{name}")


def opened(path, **kw):
    import bpy
    try:
        bpy.ops.cgml3.import_gml_file(filepath=path, load_mode='ALL', **kw)
    except RuntimeError as exc:
        print("refused:", exc)


def cube(name="Building"):
    """Something of the user's, with a name an import wants too."""
    import bpy
    me = bpy.data.meshes.new(name)
    me.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
    me.materials.append(bpy.data.materials.new("WallSurface"))
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    return ob


def part_of_s(n, tmp):
    """The first ``n`` buildings of S.gml as a file of their own."""
    addon = new_scene()
    index = addon("shared.browse.gml_index").index_file(S_GML)
    path = os.path.join(tmp, f"S{n}.gml")
    with open(path, "wb") as fh:
        fh.write(addon("shared.browse.fragment").build_fragment(index, range(n), origin=(0.0, 0.0, 0.0)).data)
    return path, index


def city_json(n, tmp):
    """A CityJSON of ``n`` buildings, made by the add-on's own export."""
    import bpy
    gml, _index = part_of_s(n, tmp)
    opened(gml)
    path = os.path.join(tmp, f"S{n}.city.json")
    bpy.ops.cgml3.export_cityjson_file(filepath=path)
    return path


def tiles(addon, n=300):
    import bpy
    import numpy as np
    pipeline, fmt, t3 = addon("shared.tiles3d.pipeline"), addon("shared.tiles3d.fmt"), addon("ops.tiles3d")

    def fake(req, fetcher, **_kw):
        x, y = (req.aoi[0] + req.aoi[2]) / 2, (req.aoi[1] + req.aoi[3]) / 2
        corners = np.array([[x, y, 0], [x + 9, y, 0], [x, y + 9, 0], [x, y, 9]], float)
        faces = np.array([[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]])
        return pipeline.LoadResult([pipeline.Building(f"b{i}", True, corners + [i, 0, 0], faces, np.zeros(4, int), None, {},
                                                      "https://example.org/t.glb", [], 0) for i in range(n)],
                                   (x, y, 0.0), {}, fmt.Notes(), "test")
    real, pipeline.run = pipeline.run, fake
    try:
        p = t3.props(bpy.context)
        p.aoi_mode, p.lon, p.lat = 'COORDINATE', 9.99, 53.55
        bpy.ops.cgml3.tiles3d_load()
    finally:
        pipeline.run = real


def database(addon, index, picks, mode='HIGHEST'):
    """Loads from 3DCityDB, a stand-in instead of citydb-tool's export; ``picks``: the feature ids of each load."""
    import bpy
    bc, cli, bj = addon("ops.browse_citydb"), addon("ops.citydb_cli"), addon("common.background_job")
    row_type, fragment = addon("citydb.catalog").CatalogRow, addon("shared.browse.fragment")
    rows = [row_type(i + 1, e.gml_id, "Building", (564800.0 + i, 5934200.0, 0.0, 564810.0 + i, 5934210.0, 9.0), ("lod2Solid",))
            for i, e in enumerate(index.entries)]
    sc = bpy.context.scene.cgml3
    sc.db_profile, sc.db_host, sc.db_port, sc.db_name = "test", "127.0.0.1", "1", "none"
    sc.db_user, sc.db_schema, sc.db_target_srid = "nobody", "citydb", 25832
    session = bc._session_for_scene(bpy.context)
    bc._apply_origin(bpy.context, session, (564800.0, 5934200.0, 0.0), "EPSG:25832")
    bc.replace_rows(session, [], rows)
    real = cli.CityDBTool.export_db_to_citygml
    try:
        for ids in picks:
            def export(self, out, **_kw):
                with open(out, "wb") as fh:
                    fh.write(fragment.build_fragment(index, [i - 1 for i in ids], origin=(0.0, 0.0, 0.0)).data)
                return True, f"{len(ids)} features exported"
            cli.CityDBTool.export_db_to_citygml = export
            bj.run(bc.load_job(bpy.context, session, ids, mode))
    finally:
        cli.CityDBTool.export_db_to_citygml = real
    return session


def database_file(addon, path):
    """File > Import from 3DCityDB with a stand-in for citydb-tool."""
    import bpy
    cli = addon("ops.citydb_cli")
    root = sys.modules[cli.__package__.rsplit(".", 1)[0]]

    def export(self, output, **_kw):
        with open(output, "wb") as fh, open(path, "rb") as src:
            fh.write(src.read())
        return True, "exported"
    real, resolve = cli.CityDBTool.export_db_to_citygml, root._resolve_db_target
    cli.CityDBTool.export_db_to_citygml, root._resolve_db_target = export, lambda *_a, **_k: ("", "prefer")
    try:
        bpy.ops.cgml3.import_from_db()
    finally:
        cli.CityDBTool.export_db_to_citygml, root._resolve_db_target = real, resolve


def picked(addon, path, picks, mode='HIGHEST', lod=""):
    import bpy
    addon("ops.browse_gml").load_limit = lambda *_a: 10 ** 6
    bpy.ops.cgml3.browse_gml_file(filepath=path)
    for ids in picks:
        bpy.ops.cgml3.browse_select(action='SET', indices=",".join(map(str, ids)))
        bpy.ops.cgml3.browse_load(mode=mode, lod=lod)
    s = addon("ops.browse_gml").active_session(bpy.context)
    s.last_load.pop("seconds")
    return {"loaded": sorted(s.loaded), "failed": sorted(s.failed), "last_load": s.last_load}


def cases(tmp):
    import bpy
    samples = os.path.join(os.path.expanduser("~"), "Desktop", "blender_test_files", "buildings")
    samples = os.environ.get("CITY_MODELER_SAMPLES", samples)
    files = sorted(glob.glob(os.path.join(ROOT, "test_files", "**", "*.*ml"), recursive=True)
                   + glob.glob(os.path.join(ROOT, "test_files", "CityJSON", "*.json"))
                   + glob.glob(os.path.join(samples, "**", "*.gml"), recursive=True) + glob.glob(os.path.join(samples, "*.json")))
    files = [f for f in files if "citydoctor" not in f]
    railway = [os.path.join(ROOT, "test_files", "Building", f"Railway_Scene_LoD3_CityGML{v}_Building_only.gml") for v in "23"]
    seq = os.path.join(ROOT, "test_files", "CityJSON", "cj05_seq_small.city.jsonl")
    delft = os.path.join(ROOT, "test_files", "CityJSON", "3dbag_delft_5.city.json")
    texture = [f for f in files if "Appearance" in f and f.endswith("FullAppearance_LoD3_CityGML3.gml")][:1]

    def fixture(path):
        def go():
            new_scene()
            opened(path)
        return go

    def after_mine(*paths, world=True, **props):
        def go():
            new_scene(world)
            cube()
            for k, v in props.items():
                setattr(bpy.context.scene.cgml3, k, v)
            for p in paths:
                opened(p)
        return go

    def s_file(n, cj=False):
        def go():
            path = city_json(n, tmp) if cj else part_of_s(n, tmp)[0]
            new_scene()
            return path
        return go, opened

    def pick(path, *picks, mode='HIGHEST', lod=""):
        def go():
            addon = new_scene()
            cube()
            return picked(addon, path() if callable(path) else path, picks, mode, lod)
        return go

    def db(*picks, mode='HIGHEST'):
        def go():
            addon = new_scene()
            index = addon("shared.browse.gml_index").index_file(S_GML)
            s = database(addon, index, picks, mode)
            return {"loaded": sorted(s.loaded), "failed": sorted(s.failed), "message": s.message}
        return go

    def db_file():
        path, _i = part_of_s(30, tmp)
        database_file(new_scene(), path)

    out = {"file_" + os.path.relpath(f, ROOT if f.startswith(ROOT) else samples).replace(os.sep, "_"): fixture(f) for f in files}
    out.update({
        "s30": s_file(30), "s300": s_file(300), "cj30": s_file(30, True), "cj300": s_file(300, True),
        "twice": after_mine(railway[1], railway[1]), "v2_then_v3": after_mine(*railway, world=False),
        "cityjson_twice": after_mine(delft, delft, world=False), "texture_twice": after_mine(*texture, *texture),
        "whole_objects": after_mine(*railway, use_semantic_objects=False),
        "lod_filter": after_mine(railway[1], use_lod_filter=True, lod_3=False),
        "pick_s": pick(S_GML, range(300)), "pick_s_lod2": pick(S_GML, range(5), range(3, 40), mode='LOD2'),
        "pick_railway": pick(railway[1], range(2), range(1)), "pick_v2": pick(railway[0], range(3)),
        "pick_multi_lod": pick(os.path.join(ROOT, "test_files", "Building", "CitySmith", "CS2_multiLOD.gml"), range(1)),
        "pick_seq": pick(seq, range(2), range(3)), "pick_delft": pick(delft, range(4), range(2, 5)),
        "pick_cj_lod": pick(os.path.join(ROOT, "test_files", "CityJSON", "cj02_multi_lod.city.json"), range(2), lod="2.2"),
        "db": db(range(1, 31)), "db_again": db(range(1, 11), range(5, 21), mode='LOD2'), "db300": db(range(1, 301)),
        "db_file": db_file, "tiles": lambda: tiles(new_scene()),
    })
    for f in texture:
        out["pick_texture"] = pick(f, range(1))
    return out


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
    if argv[0] == "--compare":
        sys.exit(1 if compare(*argv[1:3]) else 0)
    out_dir, only = argv[0], argv[1:]
    os.makedirs(out_dir, exist_ok=True)
    tmp = tempfile.mkdtemp()
    os.environ["CGML3_INDEX_CACHE_DIR"] = os.path.join(tmp, "index")
    for name, run in cases(tmp).items():
        if only and name not in only:
            continue
        prepare, load = run if isinstance(run, tuple) else (None, run)
        args = [prepare()] if prepare else []
        t0 = time.perf_counter()
        extra = load(*args)
        seconds = round(time.perf_counter() - t0, 3)
        doc = {**dump(), "session": json.loads(RANDOM[-1][0].sub(RANDOM[-1][1], json.dumps(extra, default=str))),
               "seconds": seconds}
        with open(os.path.join(out_dir, name + ".json"), "w", encoding="utf-8") as fh:
            json.dump(doc, fh, sort_keys=True)
        print(f"DUMP {name}: {len(doc['objects'])} objects, {seconds} s", flush=True)


if __name__ == "__main__":
    sys.path[:0] = [HERE, os.path.join(HERE, "..", "tests")]
    main()
