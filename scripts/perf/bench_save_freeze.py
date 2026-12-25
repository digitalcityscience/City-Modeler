"""Main-thread cost of the Save-tab actions and the checks around them (tickets/ui-ux/04-performance-save-freeze.md).

Driver (plain Python): one fresh ``blender -b --factory-startup`` with its own throwaway profile per data set:

  python scripts/perf/bench_save_freeze.py <out_dir> <file.gml|.city.json|.blend> [--sizes 1,30,0]
      [--steps export3,cityjson,xsd,check,repair,edit,scan,source,undo,mainfile,browse,citydoctor,fix] [--repeats 3] [--timeout-min 30]

``--sizes``: how many top-level buildings are exported / checked (0 = all, scope SCENE). The file is only read: a
``.blend`` is copied to <out_dir> first. Every step runs ``repeats`` times (median, no profiler), then once more under
cProfile. Result: ``<out_dir>/<name>.json`` and ``<name>.log``. Nothing here can measure window redraws: in the
window an operator blocks for the same time, and the panels cost extra on top.
"""
from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, "..", ".."))
STEPS = "export3,cityjson,xsd,check,repair,edit,scan,source,undo,mainfile,browse"   # also: citydoctor, fix

# (module, attribute, phase): looked up by their callers at call time, so wrapping the attribute is enough
TIMED = (
    ("", "_write_scene_gml", "gml total"),
    ("", "_write_scene_gml_scoped", "gml writer"),
    ("", "_validate_citygml", "xsd"),
    ("shared.export_scope", "validate_scope", "scope check"),
    ("shared.export_scope", "record_export", "read back + record"),
    ("shared.authoring_core.blender.consistency_view", "export_preflight", "preflight"),
    ("shared.attribute_utils", "features_without_function", "function check"),
    ("shared.cjval", "check_file", "cjval"),
    ("shared.cityjson_writer", "write_document", "cityjson document"),
    ("shared.cityjson_writer", "save", "cityjson self-check + write"),
    ("ops.export_cityjson", "read_document", "read pivot gml"),
    ("shared.geometry_checks", "check_file", "geometry checks"),
    ("ops.edit_exit_validation", "_process_mode_transitions", "edit-exit handler"),
)


# --------------------------------------------------------------------------- driver
def driver(argv):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("file")
    ap.add_argument("--sizes", default="1,30,0")
    ap.add_argument("--steps", default=STEPS)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--timeout-min", type=float, default=30)
    ap.add_argument("--blender", default=os.environ.get(
        "BLENDER", r"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe"))
    a = ap.parse_args(argv)
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    src = os.path.abspath(a.file)
    name = os.path.basename(src).split(".")[0]
    if src.endswith(".blend"):
        src = shutil.copy2(src, os.path.join(out, name + "_copy.blend"))
    prof = tempfile.mkdtemp(prefix="cgps")
    scripts = os.path.join(prof, "s")
    os.makedirs(os.path.join(scripts, "addons"))
    link = os.path.join(scripts, "addons", "city_modeler")
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", link, REPO], check=True, stdout=subprocess.DEVNULL)
    else:
        os.symlink(REPO, link)
    env = dict(os.environ, BLENDER_USER_RESOURCES=os.path.join(prof, "r"), BLENDER_USER_SCRIPTS=scripts,
               BLENDER_USER_CONFIG=os.path.join(prof, "r", "config"),
               PYTHONPATH=os.path.join(REPO, "scripts", "headless", "pydeps"))
    cmd = [a.blender, "-b", "--factory-startup", "--python-use-system-env", "--python-exit-code", "1",
           "--python", os.path.abspath(__file__), "--", src, os.path.join(out, name + ".json"), a.sizes, a.steps,
           str(a.repeats)]
    try:
        with open(os.path.join(out, name + ".log"), "w", encoding="utf-8") as log:
            rc = subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                timeout=a.timeout_min * 60).returncode
    finally:
        # the link first: the tree below it is the repository
        (os.rmdir if os.name == "nt" else os.unlink)(link)
        shutil.rmtree(prof, ignore_errors=True)
    print(f"{name}: exit {rc}, {os.path.join(out, name + '.json')}")
    return rc


# --------------------------------------------------------------------------- worker
def worker(src, result_path, sizes, steps, repeats):
    import cProfile
    import pstats
    from importlib import import_module

    import bpy
    sys.path.insert(0, os.path.join(REPO, "scripts", "tests"))
    from addon_test_utils import ensure_addon_enabled

    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(f"[bench] add-on not available: {addon}")
    tmp = tempfile.mkdtemp(prefix="cgps_out_")
    res = {"file": src, "steps": {}, "network": []}
    phases = {}

    def mod(name):
        return import_module(f"{addon}.{name}" if name else addon)

    for name, attr, phase in TIMED:
        fn = getattr(mod(name), attr)

        def timed(*args, _fn=fn, _phase=phase, **kw):
            t = time.perf_counter()
            try:
                return _fn(*args, **kw)
            finally:
                phases[_phase] = phases.get(_phase, 0.0) + time.perf_counter() - t
        timed.__wrapped__ = getattr(fn, "__wrapped__", fn)
        setattr(mod(name), attr, timed)

    # every connection a Python-level client opens (urllib, psycopg would not show up here)
    import socket
    connect = socket.socket.connect
    socket.socket.connect = lambda s, addr: (res["network"].append(str(addr)), connect(s, addr))[1]
    # schema URLs the bundled copies do not answer (libxml2 would go to the network for them)
    v2 = mod("ops.validate_citygml2")
    local_copy, asked = v2.remote_copy, set()

    def remote_copy(url):
        found = local_copy(url)
        if url and url.startswith("http"):
            asked.add((url, bool(found)))
        return found
    v2.remote_copy = remote_copy

    def save():
        res["schema_urls"] = {"local": sum(1 for _u, f in asked if f), "missing": sorted(u for u, f in asked if not f)}
        with open(result_path, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1)

    def short(key):
        path, line, name = key
        path = path.replace("\\", "/")
        root = REPO.replace("\\", "/")
        return f"{path.split('city_modeler/')[-1].replace(root + '/', '').split('/Lib/')[-1]}:{line}({name})"

    def measure(label, fn, before=None, profile=True, n=repeats):
        """Median wall time of ``fn`` plus the phases inside it; then the cProfile run."""
        runs, ph = [], []
        for _ in range(n):
            if before:
                before()
            phases.clear()
            t = time.perf_counter()
            out = fn()
            runs.append(time.perf_counter() - t)
            ph.append(dict(phases))
        row = {"median_s": round(statistics.median(runs), 4), "runs_s": [round(r, 4) for r in runs],
               "phases_s": {k: round(statistics.median(p.get(k, 0.0) for p in ph), 4) for k in ph[-1]}}
        if isinstance(out, dict):
            row["info"] = out
        if profile:
            if before:
                before()
            pr = cProfile.Profile()
            pr.runcall(fn)
            st = pstats.Stats(pr)
            rows = [(short(k), v[1], round(v[2], 4), round(v[3], 4)) for k, v in st.stats.items()
                    if "bench_save_freeze" not in k[0]]
            row["top_cumulative"] = sorted(rows, key=lambda r: -r[3])[:30]
            row["top_self"] = sorted(rows, key=lambda r: -r[2])[:15]
        res["steps"][label] = row
        print(f"[bench] {label}: {row['median_s']} s {row['phases_s']}", flush=True)
        save()
        return out

    # ---- open
    t = time.perf_counter()
    if src.endswith(".blend"):
        bpy.ops.wm.open_mainfile(filepath=src, load_ui=False)
    else:
        bpy.ops.wm.read_homefile(use_empty=True)
        bpy.ops.cgml3.import_gml_file(filepath=src)
    res["open_s"] = round(time.perf_counter() - t, 3)
    ctx = bpy.context
    scene = ctx.scene
    exit_handler = mod("ops.edit_exit_validation")
    res["edit_exit_handler_after_open"] = exit_handler._on_depsgraph_update in bpy.app.handlers.depsgraph_update_post
    exit_handler.register()   # it is not persistent: opening a file above removed it
    res["features"] = {}
    for o in scene.objects:
        key = str(o.get("cgml3_feature"))
        res["features"][key] = res["features"].get(key, 0) + 1
    res["mode_after_open"] = ctx.mode
    active = ctx.view_layer.objects.active
    res["active_at_open"] = active.name if active else None
    if ctx.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    bpy.ops.object.select_all(action='DESELECT')
    es = mod("shared.export_scope")
    api = mod("shared.agent_api")
    ids = [g for g, ty in es.top_level_features(scene).items() if ty == "Building"]
    meshes = [o for o in scene.objects if o.type == 'MESH']
    res["scene"] = {"objects": len(scene.objects), "mesh_objects": len(meshes), "meshes": len(bpy.data.meshes),
                    "polygons": sum(len(o.data.polygons) for o in meshes), "materials": len(bpy.data.materials),
                    "materials_shared": sum(1 for m in bpy.data.materials if m.users > 1),
                    "materials_with_nodes": sum(1 for m in bpy.data.materials if m.node_tree),
                    "buildings": len(ids)}
    print(f"[bench] {res['scene']}", flush=True)
    save()

    def n_faces(gid):
        root = next(o for o in scene.objects if o.get("gml_id") == gid)
        return sum(len(o.data.polygons) for o in (root, *root.children_recursive) if o.type == 'MESH')

    count = [0]

    def path(ext):
        count[0] += 1
        return os.path.join(tmp, f"e{count[0]}{ext}")

    def quiet(_level, _text):
        pass

    picks = {}
    for s in sizes:
        picks[f"{s or len(ids)}"] = ids[:s] if s else None

    def scoped(sel):
        return dict(scope='IDS', scope_gml_ids=",".join(sel)) if sel else dict(scope='SCENE')

    def bad_ids(sel):
        got = api.validate(sel)
        return {"ok": got["ok"], "message": got["message"][:300], "summary": got.get("summary")}

    def gml(sel, version='3.0'):
        p = path(".gml")
        bpy.ops.cgml3.export_gml_file(filepath=p, citygml_version=version, **scoped(sel))
        return {"bytes": os.path.getsize(p) if os.path.isfile(p) else 0}

    def cityjson(sel):
        p = path(".city.json")
        rec = mod("ops.export_cityjson").export_file(ctx, p, "IDS" if sel else "SCENE", sel or (), report=quiet)
        return {"bytes": os.path.getsize(p), "cjval": rec["cjval"], "written": rec["written_count"]}

    for size, sel in picks.items():
        if "export3" in steps:
            scene.cgml3.xsd_validate = False
            measure(f"export CityGML 3.0 [{size}]", lambda: gml(sel))
            measure(f"export CityGML 2.0 [{size}]", lambda: gml(sel, '2.0'), profile=False)
        if "cityjson" in steps:
            measure(f"export CityJSON [{size}]", lambda: cityjson(sel))
        if "xsd" in steps:
            scene.cgml3.xsd_validate = True
            if "xsd first run (compiles the schema)" not in res["steps"]:
                measure("xsd first run (compiles the schema)", lambda: gml(sel), profile=False, n=1)
            measure(f"export CityGML 3.0 + XSD [{size}]", lambda: gml(sel))
            scene.cgml3.xsd_validate = False
        if "check" in steps:
            if "check first run" not in res["steps"]:
                measure("check first run", lambda: bad_ids(sel), profile=False, n=1)
            measure(f"Check Geometry [{size}]", lambda: bad_ids(sel))

        if "citydoctor" in steps:   # needs CITYDOCTOR_VALIDATE_SH; the way an agent / script checks: in this thread
            measure(f"agent validate(citydoctor=True) [{size}]", lambda: {
                k: api.validate(sel, citydoctor=True).get(k) for k in ("message", "warnings")}, profile=False)

    # ---- what the panels and dialogs compute
    if "scan" in steps:
        commit = mod("ops.commit_citydb")
        measure("commit diff: fingerprint of every top-level feature",
                lambda: {"features": len([commit.fingerprint(o) for o in es.top_level_feature_objects(scene).values()])})
        measure("file dialog check (faces_without_area)", lambda: mod("ui.export_result").faces_without_area(scene) and None)
        measure("export preflight", lambda: mod("shared.authoring_core.blender.consistency_view").export_preflight(
            report=quiet) and None)
    if "source" in steps:
        ec, co = mod("ops.export_cityjson"), mod("shared.cityjson_open")
        srcs = co.sources(mod("shared.georef").world())
        res["cityjson_sources"] = list(srcs)
        for key in srcs:
            if not os.path.isfile(key):
                continue
            measure("save into source: diff only", lambda: {
                k: len(v) for k, v in ec.source_changes(ctx, key).items() if isinstance(v, list)})
            # write into a copy: the source file stays as it is
            copy = shutil.copy2(key, os.path.join(tmp, os.path.basename(key)))
            world = mod("shared.georef").world()
            for k in list(world.keys()):
                if isinstance(world[k], str) and os.path.basename(key) in world[k]:
                    world[k] = world[k].replace(json.dumps(co._key(key))[1:-1], json.dumps(co._key(copy))[1:-1])
            for o in scene.objects:
                if o.get(co.SOURCE_PROP):
                    o[co.SOURCE_PROP] = copy
            if co._key(copy) not in co.sources(world):
                res["source_note"] = "source could not be redirected to a copy; save not measured"
                break
            objs = es.top_level_feature_objects(scene)
            st = os.stat(copy)
            res["source_stat"] = str(co.sources(world)[co._key(copy)].get("stat")) + f" now {st.st_size}"

            def touch():
                for o in objs.values():
                    o[co.FINGERPRINT_PROP] = "changed"

            def save_src():
                try:
                    r = ec.save_source(ctx, copy, report=quiet)
                    return {k: r.get(k) for k in ("changed_count", "same_count", "cjval")}
                except Exception as e:  # noqa: BLE001 - recorded
                    return {"error": str(e)[:300]}
            measure("save into source: button to dialog (dry run), everything changed", lambda: {
                "written": ec.save_source(ctx, copy, dry_run=True, report=quiet)["written_count"]}, before=touch)
            measure("save into source: write, everything changed", save_src, before=touch)
            break

    # ---- leaving Edit Mode
    if "edit" in steps:
        by_size = sorted(ids, key=n_faces)
        targets = {"smallest building": by_size[0], "largest building": by_size[-1]} if by_size else {}
        holes = next((o for o in scene.objects if o.get("cgml3_feature") in ("Window", "Door")), None)
        while holes is not None and holes.get("gml_id") not in ids:
            holes = holes.parent
        if holes is not None:
            targets["building with openings"] = holes["gml_id"]
        for label, gid in targets.items():
            root = next(o for o in scene.objects if o.get("gml_id") == gid)
            objs = [o for o in (root, *root.children_recursive) if o.type == 'MESH' and len(o.data.polygons)]
            openings = [o for o in objs if o.get("cgml3_feature") in ("Window", "Door")]
            res.setdefault("edit_targets", {})[label] = {"faces": n_faces(gid), "objects": len(objs),
                                                         "openings": len(openings)}

            def enter():
                bpy.ops.object.select_all(action='DESELECT')
                for o in objs:
                    o.select_set(True)
                ctx.view_layer.objects.active = objs[0]
                bpy.ops.object.mode_set(mode='EDIT')
                bpy.ops.mesh.select_all(action='SELECT')

            def leave():
                bpy.ops.object.mode_set(mode='OBJECT')

            def moved():
                enter()
                bpy.ops.transform.translate(value=(0.0, 0.0, 0.01))
            measure(f"enter Edit Mode, whole {label}", enter, before=lambda: ctx.mode != 'OBJECT' and leave(), profile=False)
            leave()
            measure(f"leave Edit Mode, whole {label}, all moved", leave, before=moved)
            if openings:
                def one():
                    bpy.ops.object.select_all(action='DESELECT')
                    openings[0].select_set(True)
                    ctx.view_layer.objects.active = openings[0]
                    bpy.ops.object.mode_set(mode='EDIT')
                    bpy.ops.mesh.select_all(action='SELECT')
                    bpy.ops.transform.translate(value=(0.01, 0.01, 0.0))
                measure(f"leave Edit Mode, one opening moved, {label}", leave, before=one)
        bpy.ops.object.select_all(action='DESELECT')

    # ---- Blender itself
    if "mainfile" in steps:
        def mainfile(compress):
            p = path(".blend")
            bpy.ops.wm.save_as_mainfile(filepath=p, copy=True, compress=compress)
            return {"bytes": os.path.getsize(p)}
        measure("Blender save (compressed)", lambda: mainfile(True), profile=False)
        measure("Blender save (uncompressed)", lambda: mainfile(False), profile=False)
    if "undo" in steps:
        o = meshes[0]

        def nudge():
            o.location.x += 0.001
            ctx.view_layer.update()
        bpy.ops.ed.undo_push(message="base")
        measure("undo push (one object moved)", lambda: bpy.ops.ed.undo_push(message="bench"), before=nudge, profile=False,
                n=max(5, repeats))
        undo_ok = []

        def undo():
            undo_ok.append(sorted(bpy.ops.ed.undo()))
        try:
            measure("undo (Ctrl+Z)", undo, profile=False, n=1)
        except RuntimeError as e:
            res["undo_error"] = str(e)
        meshes = [o for o in bpy.context.scene.objects if o.type == 'MESH']

    if "browse" in steps and not src.endswith(".blend"):
        bpy.ops.wm.read_homefile(use_empty=True)
        bg = mod("ops.browse_gml")
        session = []
        
        def index():
            s, job = bg.browse_job(bpy.context, src, use_cache=False)
            mod("common.background_job").run(job)
            session.append(s)
        measure("Pick Buildings: index + preview (in one call)", index, profile=False, n=1)
        for s in sizes:
            n = min(s or 10 ** 9, len(session[0].entries))
            measure(f"load picked buildings [{n}]", lambda: {"level": mod("common.background_job").run(bg.load_job(
                bpy.context, session[0], range(n), 'HIGHEST')).level},
                before=lambda: bg.unload_features(session[0], list(session[0].loaded)), n=1 if n > 50 else repeats)

    # ---- repairs last: they change the scene (the file on disk is not touched)
    if "repair" in steps or "fix" in steps:
        if "browse" in steps and not src.endswith(".blend"):
            bpy.ops.wm.read_homefile(use_empty=True)
            bpy.ops.cgml3.import_gml_file(filepath=src)
        scene = bpy.context.scene
        ids = [g for g, ty in es.top_level_features(scene).items() if ty == "Building"]
        for s in sizes:
            sel = ids[:s] if s else ids
            if len(sel) > 30:
                continue   # quadratic, see the report
            roots = es.top_level_feature_objects(scene)

            def pick():
                bpy.ops.object.select_all(action='DESELECT')
                for g in sel:
                    roots[g].select_set(True)
                    for c in roots[g].children_recursive:
                        c.select_set(True)
            if "fix" in steps and s == sizes[0]:   # what the Fix button runs after its dialog
                def fix():
                    token = api._grant_approval(sel[0], "GE_S_NOT_CLOSED_FILL", "bench")
                    got = api.request_targeted_repair(sel[0], "GE_S_NOT_CLOSED_FILL", approval=token)
                    api.validate(None)
                    return {"decision": got.get("decision"), "message": got["message"][:200]}
                measure("Fix button on one building + check of the list", fix, n=1)
            if "repair" not in steps:
                continue
            measure(f"Repair All [{len(sel)}]", lambda: {"result": sorted(bpy.ops.cgml.repair_all())}, before=pick, n=1)
    save()
    shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    if "--" in sys.argv and "bpy" in sys.modules:
        a = sys.argv[sys.argv.index("--") + 1:]
        worker(a[0], a[1], [int(s) for s in a[2].split(",")], a[3].split(","), int(a[4]))
    else:
        sys.exit(driver(sys.argv[1:]))
