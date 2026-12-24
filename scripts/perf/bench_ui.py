"""Start, quit, handler, redraw and memory cost of the add-on (tickets/ui-ux/03). Windows, Blender -b.

Driver (plain Python; never touches the user's Blender profile):
  python scripts/perf/bench_ui.py OUT_DIR [--runs 7] [--only start register importtime extension scene]
Each part writes OUT_DIR/<part>*.json and prints it. The scene part opens 3, 30 and 300 buildings
(CITY_MODELER_SAMPLES, CITY_MODELER_PERF_DATA as in run_regression.sh); never point it at M or L.

``-- worker <mode> <args>`` is the part that runs inside Blender. Redraws are Python only: panels draw into the
recording layout of ui_dump.py without its text formatting, so Blender's own layout and GPU time is not in them.
"""
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
HEADLESS = os.path.join(REPO, "scripts", "headless")
BLENDER = os.environ.get("BLENDER", r"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe")
SAMPLES = os.environ.get("CITY_MODELER_SAMPLES") or os.path.expanduser("~/Desktop/blender_test_files/buildings")
PERF = os.environ.get("CITY_MODELER_PERF_DATA") or os.path.join(os.path.dirname(REPO), "perf-data")
EXT = "bl_ext.user_default.city_modeler"


def median(values):
    return round(statistics.median(values), 4)


# --- driver --------------------------------------------------------------------------------------
def addon_scripts():
    """The junction folder of run_regression.sh (kept: deleting through a junction would hit the checkout)."""
    base = os.path.join(os.environ["TEMP"], "cgbs_" + os.path.basename(REPO))
    link = os.path.join(base, "addons", "city_modeler")
    if not os.path.exists(os.path.join(link, "__init__.py")):
        os.makedirs(os.path.dirname(link), exist_ok=True)
        subprocess.run(["cmd", "/c", "mklink", "/J", link, REPO], check=True, stdout=subprocess.DEVNULL)
    return base


def blender(out, name, args, *, profile=None, env=None):
    """Run Blender; ``{"start", "exit", "log"}`` wall clock. Without ``profile`` a throwaway one is used."""
    own = profile or os.path.join(os.environ["TEMP"], f"cgp{os.getpid()}_{time.time_ns() % 10**9}")
    e = {**os.environ, "BLENDER_USER_RESOURCES": own, "BLENDER_USER_CONFIG": os.path.join(own, "config"), **(env or {})}
    log = os.path.join(out, name + ".log")
    with open(log, "w", encoding="utf-8") as f:
        t0 = time.time()
        code = subprocess.run([BLENDER, "-b", *args], stdout=f, stderr=subprocess.STDOUT, env=e, timeout=1800).returncode
        t1 = time.time()
    if profile is None:
        shutil.rmtree(own, ignore_errors=True)
    if code:
        raise SystemExit(f"Blender exit {code}: {log}")
    return {"start": t0, "exit": t1, "log": log}


def factory(addon):
    env = {"BLENDER_USER_SCRIPTS": addon_scripts(), "PYTHONPATH": os.path.join(HEADLESS, "pydeps")}
    args = ["--factory-startup", "--python-use-system-env", "--python-exit-code", "1"]
    return args + (["--addons", "city_modeler"] if addon else []), env


def worker(*args):
    return ["--python", os.path.abspath(__file__), "--", "worker", *map(str, args)]


def save(out, name, data):
    with open(os.path.join(out, name + ".json"), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    print(name, json.dumps(data, indent=1), flush=True)


def timed_starts(out, runs, variants):
    """``{variant: medians}``; the variants take turns, so a busy machine hits all of them alike."""
    rows = {v: [] for v in variants}
    for i in range(runs + 1):  # run 0 warms the file cache and is dropped
        for v, (args, env, profile) in variants.items():
            stamp = os.path.join(out, f"stamp_{v}.json")
            r = blender(out, f"start_{v}", args + worker("stamp", stamp), env=env, profile=profile)
            with open(stamp, encoding="utf-8") as f:
                s = json.load(f)
            if i:
                rows[v].append({"ready": s["ready"] - r["start"], "quit": r["exit"] - s["end"],
                                "unregister": s.get("unregister", 0.0), "threads": s["threads"], "loaded": s["loaded"]})
    return {v: {k: {"median": median([x[k] for x in rs]), "min": round(min(x[k] for x in rs), 4),
                    "max": round(max(x[k] for x in rs), 4)} for k in ("ready", "quit", "unregister")}
            | {k: rs[-1][k] for k in ("threads", "loaded")} for v, rs in rows.items()}


def part_start(out, runs):
    save(out, "start", timed_starts(out, runs, {
        "without": (*factory(False), None), "with": (*factory(True), None)}))


def part_register(out, runs):
    args, env = factory(False)
    rows = []
    for i in range(runs + 1):
        path = os.path.join(out, "register_run.json")
        blender(out, "register", args + worker("register", path), env=env)
        with open(path, encoding="utf-8") as f:
            rows.append(json.load(f))
    rows = rows[1:]
    save(out, "register", {k: median([r[k] for r in rows]) for k in rows[0]})


def part_importtime(out, runs):
    args, env = factory(False)
    runs_self, runs_cum = [], []
    for _ in range(runs):
        r = blender(out, "importtime", args + worker("import"), env={**env, "PYTHONPROFILEIMPORTTIME": "1"})
        own, cum, on = {}, {}, False
        with open(r["log"], encoding="utf-8", errors="replace") as f:
            for line in f:
                on = (on or "BENCH import begin" in line) and "BENCH import end" not in line
                m = re.search(r"import time:\s+(\d+) \|\s+(\d+) \|(\s+)(\S+)", line)
                if m and on:
                    own[m[4]], cum[m[4]] = int(m[1]) / 1000, int(m[2]) / 1000
        runs_self.append(own)
        runs_cum.append(cum)

    def mid(rs, name):
        return median([r.get(name, 0.0) for r in rs])
    names = runs_self[-1]
    third = {}
    for n in names:
        if not n.startswith("city_modeler"):
            third[n.split(".")[0]] = third.get(n.split(".")[0], 0.0) + mid(runs_self, n)
    top = lambda d, k: dict(sorted(((n, round(v, 2)) for n, v in d.items()), key=lambda x: -x[1])[:k])  # noqa: E731
    save(out, "importtime", {
        "modules": len(names), "own modules": sum(n.startswith("city_modeler") for n in names),
        "sum own ms": round(sum(mid(runs_self, n) for n in names if n.startswith("city_modeler")), 1),
        "sum other ms": round(sum(third.values()), 1),
        "top self ms": top({n: mid(runs_self, n) for n in names}, 20),
        "other packages, self ms summed": top(third, 20),
        "cumulative ms": top({n: mid(runs_cum, n) for n in names}, 30)})


def part_extension(out, runs):
    """The real install: built zip, own profile, wheels unpacked by Blender; no --factory-startup."""
    base = os.path.join(os.environ["TEMP"], f"cgx{os.getpid()}")
    with_ext, plain = base + "a", base + "b"
    build = os.path.join(out, "build")
    os.makedirs(build, exist_ok=True)
    blender(out, "ext_build", ["--command", "extension", "build", "--source-dir", REPO, "--output-dir", build], profile=plain)
    package = next(os.path.join(build, n) for n in os.listdir(build) if n.endswith(".zip"))
    try:
        t = blender(out, "ext_install", ["--command", "extension", "install-file", "--repo", "user_default", "--enable",
                                         package], profile=with_ext)
        stamp = os.path.join(out, "stamp_first.json")
        first = blender(out, "ext_first", worker("stamp", stamp), profile=with_ext)
        with open(stamp, encoding="utf-8") as f:
            ready = json.load(f)["ready"] - first["start"]
        result = {"install_s": round(t["exit"] - t["start"], 2), "first_start_no_pyc_s": round(ready, 3)}
        result.update(timed_starts(out, runs, {"ext_without": ([], {}, plain), "ext_with": ([], {}, with_ext)}))
        path = os.path.join(out, "ext_steps_run.json")
        blender(out, "ext_steps", worker("ext_steps", path), profile=with_ext)
        with open(path, encoding="utf-8") as f:
            result["steps ms"] = json.load(f)
        # the same redraw run with the real wheels (keyring, psycopg)
        blender(out, "ext_scene", worker("scene", os.path.join(out, "scene_ext3.json"),
                                         os.path.join(SAMPLES, "buildings_lod2_citygml_3_0.gml")), profile=with_ext)
        save(out, "extension", result)
    finally:
        for p in (with_ext, plain):  # copies, no junction inside
            shutil.rmtree(p, ignore_errors=True)


def part_scene(out, runs):
    args, env = factory(True)
    result = os.path.join(out, "materials.json")
    blender(out, "materials", args + worker("materials", result), env=env)
    with open(result, encoding="utf-8") as f:
        print("materials", f.read())
    source = os.path.join(SAMPLES, "buildings_lod2_citygml_3_0.gml")
    thirty = os.path.join(out, "S30.gml")
    if not os.path.exists(thirty):
        subprocess.run([sys.executable, os.path.join(HERE, "make_tiled_citygml.py"), source, thirty, "--count", "30"],
                       check=True)
    for name, path in (("3", source), ("30", thirty), ("300", os.path.join(PERF, "S.gml")),
                       ("lod3", os.path.join(SAMPLES, "buildings_lod3_citygml_3_0.gml")), ("browse300", source)):
        result = os.path.join(out, f"scene_{name}.json")
        r = blender(out, f"scene_{name}", args + worker("scene", result, path, *(
            [os.path.join(PERF, "S.gml")] if name == "browse300" else [])), env=env)
        with open(result, encoding="utf-8") as f:
            data = json.load(f)
        data["quit_s"] = round(r["exit"] - data.pop("end"), 3)
        save(out, f"scene_{name}", data)


def main():
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parts = {"start": part_start, "register": part_register, "importtime": part_importtime,
             "extension": part_extension, "scene": part_scene}
    ap.add_argument("out")
    ap.add_argument("--runs", type=int, default=7)
    ap.add_argument("--only", nargs="*", choices=parts, default=list(parts))
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    for name in a.only:
        parts[name](out, a.runs)


# --- worker --------------------------------------------------------------------------------------
def dump(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)


def loaded_addon():
    return next((n for n in (EXT, "city_modeler") if n in sys.modules), None)


def w_stamp(ready, path):
    """Note when Blender was ready and when it was asked to quit; time unregister() on the way out."""
    import threading
    data = {"ready": ready, "loaded": [m for m in ("numpy", "lxml", "pyproj", "psycopg", "keyring") if m in sys.modules],
            "threads": [t.name for t in threading.enumerate() if t is not threading.main_thread()]}
    name = loaded_addon()
    if name:
        mod = sys.modules[name]
        real = mod.unregister

        def timed():
            t = time.perf_counter()
            real()
            data["unregister"] = time.perf_counter() - t
            dump(path, data)
        mod.unregister = timed
    data["end"] = time.time()
    dump(path, data)


def w_import(_ready):
    import importlib
    print("BENCH import begin", file=sys.stderr, flush=True)
    importlib.import_module("city_modeler")
    print("BENCH import end", file=sys.stderr, flush=True)


def w_register(_ready, path):
    """Import, then register() with a clock around each of its steps (ms). A step is inclusive: ui.register
    contains its register_class calls."""
    import importlib
    import bpy
    t = time.perf_counter()
    mod = importlib.import_module("city_modeler")
    res = {"import package": (time.perf_counter() - t) * 1000}
    sub = lambda n: importlib.import_module("city_modeler." + n)  # noqa: E731
    steps = [("wheel_repair", "common.wheel_repair", "repair"), ("cython check", "cython_ext", "check_cython_support"),
             ("header_panel.register", "ui.header_panel", "register"), ("presets.register", "presets", "register"),
             ("ui.register", "ui", "register"), ("  gallery.register", "ui.gallery", "register"),
             ("  tools.register", "ui.tools", "register"), ("  attribute_card.register", "ui.attribute_card", "register"),
             ("modeltyper.register", "modeltyper", "register"),
             ("authoring props", "shared.authoring_core.blender.props", "register"),
             ("authoring registry", "shared.authoring_core.blender.registry", "register"),
             ("citydb WM props", "ops.citydb_connection", "register_window_manager_props"),
             ("browse_gml.register", "ops.browse_gml", "register"), ("browse_citydb.register", "ops.browse_citydb", "register"),
             ("commit_citydb.register", "ops.commit_citydb", "register"),
             ("export_cityjson.register", "ops.export_cityjson", "register"), ("tiles3d.register", "ops.tiles3d", "register"),
             ("cityjson_url.register", "ops.cityjson_url", "register"), ("georef.register", "shared.georef", "register"),
             ("edit_exit.register", "ops.edit_exit_validation", "register"),
             ("validation.register", "ops.validation", "register"),
             ("transform_drift.register", "shared.authoring_core.blender.transform_drift", "register"),
             ("keymaps", "ops.authoring_core_ops", "register_keymaps"), ("drag_drop.register", "ops.drag_drop", "register"),
             ("code_freshness.snapshot (hash)", "common.code_freshness", "snapshot")]

    def timed(owner, attr, label):
        real = getattr(owner, attr)
        res[label] = 0.0

        def wrap(*a, **k):
            t0 = time.perf_counter()
            try:
                return real(*a, **k)
            finally:
                res[label] += (time.perf_counter() - t0) * 1000
        setattr(owner, attr, wrap)
    for label, module, attr in steps:
        timed(sub(module), attr, label)
    timed(bpy.utils, "register_class", "(all register_class calls)")
    t = time.perf_counter()
    mod.register()
    res["register() total"] = (time.perf_counter() - t) * 1000
    t = time.perf_counter()
    mod.unregister()
    res["unregister() total"] = (time.perf_counter() - t) * 1000
    dump(path, res)


def w_ext_steps(_ready, path):
    import importlib
    import bpy
    root = os.path.dirname(sys.modules[EXT].__file__)
    wr = importlib.import_module(EXT + ".common.wheel_repair")
    cf = importlib.import_module(EXT + ".common.code_freshness")
    site = wr.extension_site_packages(bpy.utils.user_resource('EXTENSIONS'))

    def ms(fn):
        ts = []
        for _ in range(7):
            t = time.perf_counter()
            fn()
            ts.append((time.perf_counter() - t) * 1000)
        return median(ts)
    dump(path, {"wheel_repair.repair (nothing to repair)": ms(lambda: wr.repair(os.path.join(root, "wheels"), site)),
                "code_freshness.snapshot": ms(lambda: cf.snapshot(EXT)),
                "import paths": {m: getattr(sys.modules.get(m), "__file__", None)
                                 for m in ("lxml", "pyproj", "psycopg", "keyring", "numpy", "cgml_cjval")}})


def rss():
    import ctypes
    from ctypes import wintypes

    class PMC(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (n, ctypes.c_size_t) for n in ("Peak", "WorkingSet", "a", "b", "c", "d", "Pagefile", "e")]
    c = PMC(cb=ctypes.sizeof(PMC))
    ctypes.windll.kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    ctypes.windll.psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
    assert ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(c), c.cb)
    return {"rss_mb": round(c.WorkingSet / 2**20, 1), "peak_mb": round(c.Peak / 2**20, 1),
            "private_mb": round(c.Pagefile / 2**20, 1)}


IO = re.compile(r"built-in method (nt\.(stat|lstat|listdir|scandir|open|_path_\w+)|_?io\.open\w*|_hashlib\.\w+|_socket\.\w+)"
                r"|json[\\/]decoder.*\(decode\)|raw_decode|keyring|psycopg|sqlite")


def w_materials(_ready, path, polygons="3900"):
    """What one material per polygon costs Blender itself: memory and undo step, against five shared materials."""
    import bpy
    n, res = int(polygons), {}

    def push():
        ts = []
        for i in range(5):
            bpy.context.scene["bench"] = i
            t = time.perf_counter()
            bpy.ops.ed.undo_push(message="bench")
            ts.append((time.perf_counter() - t) * 1000)
        return median(ts)
    for count in (5, n):
        before, t = rss(), time.perf_counter()
        mats = [bpy.data.materials.new(f"m{i}") for i in range(count)]
        res[f"{count} materials"] = {"create ms": round((time.perf_counter() - t) * 1000, 1),
                                     "node tree by default": mats[0].node_tree is not None}
        for m in mats:
            m.use_nodes = True
        res[f"{count} materials"].update({"mb": round(rss()["private_mb"] - before["private_mb"], 1), "undo_push ms": push()})
    dump(path, res)


def w_scene(_ready, path, gml, browse=""):
    import bpy
    sys.path[:0] = [HEADLESS]
    res = {"file": os.path.basename(gml), "memory before": rss()}
    import ui_dump as ui
    from importlib import import_module
    name = loaded_addon()
    ui.ADDON = name
    # classes registered at start: Blender's tie-break order does not matter for timing
    ui.REGISTERED[:] = [c for c in bpy.types.Panel.__subclasses__() if c.__module__.startswith(name)]
    ui.REGISTERED += [c for b in bpy.types.Panel.__subclasses__() for c in b.__subclasses__()
                      if c.__module__.startswith(name)]

    class Layout(ui.Layout):
        """ui_dump's stand-in without the text: only what Blender itself asks Python for (operator polls, enum items)."""

        def _add(self, *_a, **_k):
            pass

        def _child(self, kind, title=""):
            return Layout(kind)

        def _operator(self, _tag, idname, _text, _kw, note=""):
            a, b = idname.split(".")
            try:
                getattr(getattr(bpy.ops, a), b).poll()
            except Exception:  # noqa: BLE001 - unknown operator: Blender draws nothing
                pass
            return ui.OpProps(idname)

        def _popup(self, _tag, idname, _text, _kw):
            cls = getattr(bpy.types, idname, None)
            if cls is not None:
                ui.polls(cls)

        def prop(self, data, property, **_k):
            if data is not None and not property.startswith('["'):
                getattr(data, property)

    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    t = time.perf_counter()
    with bpy.context.temp_override(**ui.area('VIEW_3D', 'WINDOW')):
        assert bpy.ops.cgml3.import_gml_file(filepath=gml, load_mode='ALL') == {'FINISHED'}
    res["open_s"] = round(time.perf_counter() - t, 2)
    if browse:  # Pick Buildings from File: the boxes of a whole file are in the scene, nothing of it loaded
        assert bpy.ops.cgml3.browse_gml_file(filepath=browse) == {'FINISHED'}
    res["memory after"] = rss()
    objs = list(bpy.context.scene.objects)
    buildings = [o for o in objs if o.get("cgml3_feature") == "Building"]
    mats = list(bpy.data.materials)
    meshes = list(bpy.data.meshes)
    polys = sum(len(m.polygons) for m in meshes)
    look = {}
    for m in mats:
        nodes = tuple(sorted(n.bl_idname for n in m.node_tree.nodes)) if m.node_tree else ()
        look[(tuple(round(c, 3) for c in m.diffuse_color), nodes)] = look.get(
            (tuple(round(c, 3) for c in m.diffuse_color), nodes), 0) + 1
    res["counts"] = {
        "buildings": len(buildings), "objects": len(objs), "meshes": len(meshes), "polygons": polys,
        "materials": len(mats), "node trees in materials": sum(m.node_tree is not None for m in mats),
        "images": len(bpy.data.images), "different looks": len(look),
        "materials used by 1 mesh": sum(m.users <= 1 for m in mats), "materials used by more": sum(m.users > 1 for m in mats),
        "materials with own gml_id / custom props": sum(bool(list(m.keys())) for m in mats),
        "sample material props": {str(k): str(v)[:60] for k, v in list(mats[-1].items())[:12]} if mats else {}}

    def clock(fn, n=None):
        """median ms of n calls (at least 5)"""
        t0 = time.perf_counter()
        fn()
        once = time.perf_counter() - t0
        n = n or max(5, min(50, int(1.0 / max(once, 1e-6))))
        ts = []
        for _ in range(n):
            t0 = time.perf_counter()
            fn()
            ts.append((time.perf_counter() - t0) * 1000)
        return median(ts)

    def handlers(kind):
        args = (bpy.context.scene, bpy.context.evaluated_depsgraph_get())
        # like Blender: a handler with one parameter gets one argument
        return {f"{f.__module__[len(name) + 1:]}.{f.__name__}":
                clock(lambda f=f: f(*args[:1 if f.__code__.co_argcount == 1 else 2]))
                for f in getattr(bpy.app.handlers, kind) if getattr(f, "__module__", "").startswith(name)}

    def handler_table():
        return {k: handlers(k) for k in ("depsgraph_update_post", "undo_post", "redo_post", "load_post")
                if k != "load_post" or bpy.context.mode == 'OBJECT'}

    def view_layer_update():
        """A real edit: move the active object and let Blender run every handler, ours in and out."""
        o = bpy.context.view_layer.objects.active

        def edit():
            o.location.x += 0.001
            bpy.context.view_layer.update()
        with_ours = clock(edit)
        lst = bpy.app.handlers.depsgraph_update_post
        ours = [f for f in lst if getattr(f, "__module__", "").startswith(name)]
        for f in ours:
            lst.remove(f)
        without = clock(edit)
        lst.extend(ours)
        return {"with": with_ours, "without": without}

    wm = bpy.context.window_manager
    pool = [c for c in ui.ours(bpy.types.Panel) if ui.region(c, 'VIEW_3D', 'UI')]
    mark = [f for f in bpy.app.handlers.depsgraph_update_post
            if getattr(f, "__module__", "").startswith(name) and ("registry" in f.__module__ or "drift" in f.__module__)]

    def one(cls):
        def run():
            if ui.polls(cls):
                for m in ("draw_header", "draw_header_preset", "draw"):
                    if hasattr(cls, m):
                        ui.draw(cls, m, Layout())
        return run

    def walk(cls, closed, visit):
        """The panels Blender asks: children only when the parent polls and is open."""
        visit(cls)
        if ui.polls(cls) and (closed or 'DEFAULT_CLOSED' not in ui.options(cls)):
            idname = getattr(cls, "bl_idname", cls.__name__)
            for child in pool:
                if getattr(child, "bl_parent_id", "") == idname:
                    walk(child, closed, visit)

    def redraw(closed):
        """One redraw of the right panel: poll everything, draw what is open (``closed``: also the folded ones)."""
        for cls in pool:
            if not getattr(cls, "bl_parent_id", ""):
                walk(cls, closed, lambda c: one(c)() if closed or 'DEFAULT_CLOSED' not in ui.options(c) else ui.polls(c))

    def profile(fn):
        """What one call does: file / json / hash / db calls, and Python functions called once per object or more."""
        import cProfile
        import pstats
        p = cProfile.Profile()
        p.runcall(fn)
        stats = pstats.Stats(p).stats
        label = lambda k: f"{os.path.relpath(k[0], REPO) if k[0].startswith(REPO[:3]) else k[0]}:{k[1]}({k[2]})"  # noqa: E731
        io = {}
        for k, v in stats.items():
            if IO.search(k[2]) or IO.search(label(k)):
                for caller, c in v[4].items():
                    io[f"{k[2][:60]} <- {label(caller)}"] = c[0] if isinstance(c, tuple) else c
        cost = sorted(((v[3] * 1000, label(k), v[1]) for k, v in stats.items()
                       if name.split(".")[-1] in k[0].replace("City-Modeller", "city_modeler")), reverse=True)
        return {"io": dict(sorted(io.items(), key=lambda x: -x[1])[:12]),
                "walks": {label(k): v[1] for k, v in stats.items() if v[1] >= max(20, len(objs) * 0.9)},
                "slowest": [f"{ms:.2f} ms, {n} calls {l}" for ms, l, n in cost[:8]]}

    def redraws():
        table = {}
        with bpy.context.temp_override(**ui.area('PROPERTIES', 'WINDOW')):
            for tab in wm.bl_rna.properties["cgml_panel_tab"].enum_items:
                for view, values in ui.views(tab.identifier):
                    wm.cgml_panel_tab = tab.identifier
                    for prop, value in values.items():
                        setattr(wm, prop, value)
                    row = {"idle": clock(lambda: redraw(False))}

                    def after_edit():
                        for f in mark:
                            f()
                        redraw(False)
                    row["first after an edit"] = clock(after_edit)
                    row["all panels unfolded"] = clock(lambda: redraw(True))
                    row["panels"] = {}

                    def each(c):
                        ms = clock(one(c)) if ui.polls(c) else clock(lambda: ui.polls(c))
                        if ms >= 0.05:
                            row["panels"][c.__name__ + (" (folded)" if 'DEFAULT_CLOSED' in ui.options(c) else "")
                                          + ("" if ui.polls(c) else " (poll only)")] = ms
                    for cls in pool:
                        if not getattr(cls, "bl_parent_id", ""):
                            walk(cls, True, each)
                    row["panels"] = dict(sorted(row["panels"].items(), key=lambda x: -x[1]))
                    row["profile"] = profile(lambda: redraw(True))
                    table[tab.name + view] = row
        strip = sys.modules[name + ".ui.tools"].draw_build_row

        def draw_strip():
            strip(ui.Drawn(bpy.types.VIEW3D_HT_tool_header, Layout()), bpy.context)
        with bpy.context.temp_override(**ui.area('VIEW_3D', 'TOOL_HEADER')):
            table["TOP STRIP draw_build_row"] = {"idle": clock(draw_strip), "profile": profile(draw_strip)}
        mat = getattr(bpy.context.active_object, "active_material", None)
        with bpy.context.temp_override(**ui.area('PROPERTIES', 'WINDOW'), object=bpy.context.active_object, material=mat):
            for cls in ui.ours(bpy.types.Panel):
                if ui.region(cls, 'PROPERTIES', 'WINDOW'):
                    table[f"PROPERTIES {cls.__name__}"] = {"idle": clock(one(cls)), "profile": profile(one(cls))}
        return table

    building = min(buildings, key=lambda o: o["gml_id"])
    with bpy.context.temp_override(**ui.area('VIEW_3D', 'WINDOW')):
        bpy.ops.wm.tool_set_by_id(name="builtin.select_box")
        ui.pick(building)
    bpy.context.view_layer.update()
    res["object mode"] = {"handlers ms": handler_table(), "real edit ms": view_layer_update(), "redraw ms": redraws()}
    if browse:
        res["end"] = time.time()
        return dump(path, res)
    cf = import_module(name + ".common.code_freshness")

    def stat_all():
        cf._cache["at"] = 0.0
        cf.changed_since_load()
    res["object mode"]["code_freshness.changed_since_load, every 2 s, ms"] = clock(stat_all)
    res["object mode"]["viewport draw callbacks, nothing to show, ms"] = {
        f"{m}.{f}": clock(getattr(import_module(f"{name}.{m}"), f)) for m, f in (
            ("ui.tools", "_draw_preview"), ("ui.tools", "_draw_preview_guides"), ("ops.validation", "_draw_findings"),
            ("ops.browse_gml", "_draw_overlay"))}
    if "lod3" in gml:
        for b in sorted(buildings, key=lambda o: o["gml_id"]):
            ui.pick(b)
            assert bpy.ops.cgml.check_geometry() == {'FINISHED'}
            rows = import_module(name + ".ops.validation").last_rows(bpy.context.scene)
            if rows:
                break
        res["with findings"] = {"findings": len(rows), "redraw ms": redraws()}
        ui.pick(building)
    try:
        bpy.ops.ed.undo_push(message="bench")
        res["undo_push ms"] = clock(lambda: bpy.ops.ed.undo_push(message="bench"), 5)
    except RuntimeError as exc:
        res["undo_push ms"] = str(exc)

    # Edit Facade with a wall face selected and the Window tool active: the most the handlers ever do
    import bmesh
    with bpy.context.temp_override(**ui.area('VIEW_3D', 'WINDOW')):
        assert bpy.ops.cgml.facade_edit_start() == {'FINISHED'}
        wall = min((o for o in bpy.context.objects_in_mode if o.get("cgml3_feature") == "WallSurface"),
                   key=lambda o: o.name, default=bpy.context.active_object)
        bpy.context.view_layer.objects.active = wall
        bpy.ops.mesh.select_all(action='DESELECT')
        bpy.ops.mesh.select_mode(type='FACE')
        bm = bmesh.from_edit_mesh(wall.data)
        face = max(bm.faces, key=lambda f: (abs(f.normal.z) < 0.1, f.calc_area()))
        face.select_set(True)
        bm.faces.active = face
        bmesh.update_edit_mesh(wall.data)
        bpy.ops.wm.tool_set_by_id(name="cgml.window_tool")
        res["edit facade"] = {"objects in edit mode": len(bpy.context.objects_in_mode),
                              "handlers ms": handler_table(), "redraw ms": redraws()}
    res["memory end"] = rss()
    res["end"] = time.time()
    dump(path, res)


if __name__ == "__main__":
    if "--" in sys.argv and "worker" in sys.argv:
        ready_at = time.time()
        rest = sys.argv[sys.argv.index("--") + 2:]
        globals()["w_" + rest[0]](ready_at, *rest[1:])
    else:
        main()
