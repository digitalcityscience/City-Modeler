"""User scenarios and a seeded chaos walk for City Modeler: time, UI freeze, memory, panel cost and failures per step.

Headless (throwaway profile, one Blender per scenario, hang = killed and reported with its step):
  bash scripts/perf/run_scenarios.sh OUT_DIR [--network] [--steps N] [--timeout S] planner artist chaos:1 chaos:2
  (inside: blender -b ... --python scenarios.py -- <name|all|chaos> [--seed N] [--steps N] [--network] --out X.json)

Interactive (a live Blender; DELETES everything in the current scene, and the .blend steps leave a temporary file open):
  import importlib.util, sys
  spec = importlib.util.spec_from_file_location("cm_scenarios", r"...\\scripts\\perf\\scenarios.py")
  mod = importlib.util.module_from_spec(spec); sys.modules["cm_scenarios"] = mod; spec.loader.exec_module(mod)
  mod.start(["planner", "chaos"], out_json=r"...\\live.json", seed=1)     # returns at once
  sys.modules["cm_scenarios"].status()   /   .stop()
``start`` also takes explicit steps, to replay a sequence of a result file: [["open.whole", {"key": "lod2_30"}], ...].

Every opened file is a copy under <out>.files, so "Save into source" never touches a fixture. The add-on's error
journal and incident log go there too. Nothing uses undo, modal tools or file dialogs. "Fix Finding" needs a person's OK:
the harness calls it, records the refusal and never forges the approval.

Step status: ok | refused (said why) | silent (cancelled, no message) | poll (operator not available) | n/a (guard) |
timeout (background job cancelled) | exception (add-on raised) | harness (this file is wrong).
"""
import ctypes
import faulthandler
import glob
import json
import math
import os
import random
import re
import shutil
import sys
import threading
import time
import traceback
import uuid
from contextlib import contextmanager, nullcontext
from importlib import import_module

import bpy

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
FIX = os.path.join(REPO, "test_files")
SAMPLES = os.environ.get("CITY_MODELER_SAMPLES") or os.path.expanduser("~/Desktop/blender_test_files/buildings")
PERF = os.environ.get("CITY_MODELER_PERF_DATA") or os.path.join(os.path.dirname(REPO), "perf-data")
FILES = {
    "lod2_20": f"{SAMPLES}/buildings_lod2_citygml_2_0.gml", "lod2_30": f"{SAMPLES}/buildings_lod2_citygml_3_0.gml",
    "lod3_20": f"{SAMPLES}/buildings_lod3_citygml_2_0.gml", "lod3_30": f"{SAMPLES}/buildings_lod3_citygml_3_0.gml",
    "lod2_cj": f"{SAMPLES}/buildings_lod2_cityjson_2_0.city.json",
    "lod3_cj": f"{SAMPLES}/buildings_lod3_cityjson_2_0.city.json",
    "delft": f"{FIX}/CityJSON/3dbag_delft_5.city.json", "seq": f"{FIX}/CityJSON/cj05_seq_small.city.jsonl",
    "S": f"{PERF}/S.gml",
}
TEXTURED = {  # fixtures that name images; the CS2 ones have no image files in the repo
    **{f"tex_{kind}_{v}0": f"{FIX}/Building/SemanticHierarchy_Appearance_{kind}_LoD3_CityGML{v}.gml"
       for kind in ("FullAppearance", "PartialAppearance", "TextureFallback") for v in (2, 3)},
    "tex_cs2_lod2": f"{FIX}/Building/CitySmith/CS2_lod2.gml", "tex_cs2_lod3": f"{FIX}/Building/CitySmith/CS2_lod3.gml",
    **{"tex_" + os.path.basename(p)[:-4]: p for p in sorted(glob.glob(
        os.environ.get("CITY_MODELER_TEXTURED_GLOB", "")))},   # more textured files of your own
}
FILES.update(TEXTURED)
SHAPES = {"SOLID", "MATERIAL", "RENDERED", "WIREFRAME"}
TABS = ("OPEN", "EDIT", "CHECK", "SAVE")
BEAT_S = 0.05
JOB_LIMIT_S = 90          # a background job (index, download) is cancelled after this
ASKING = {"cgml3.export_gml_file", "cgml3.export_cityjson_file", "cgml3.save_cityjson_source",
          "cgml3.browse_unload", "cgml.repair_geometry", "cgml.repair_all", "cgml.fix_planarity",
          "cgml.fix_finding"}   # invoke opens a dialog
HANG_S = 600              # headless: a single step may block this long, then the stack is dumped and Blender exits
FREEZE_DUMP_S = 10        # interactive: the stack of a step that blocks this long goes to <out>.stacks.txt
MAX_CHAOS_BUILDINGS = 12
PROBE_OBJECTS = 2000      # chaos exports the scene after a step only below this


class Refused(Exception):
    """The add-on said no, with a reason."""


class NotApplicable(Exception):
    pass


class StepTimeout(Exception):
    pass


# --- the add-on and Blender's window --------------------------------------------------------------
def addon_name():
    return next((n for n in ("bl_ext.user_default.city_modeler", "city_modeler")
                 if n in bpy.context.preferences.addons), None)


def addon(sub=""):
    return import_module(addon_name() + (("." + sub) if sub else ""))


def ui_dump():
    """scripts/headless/ui_dump.py for its recording layout; it must not leave its test paths in a live Blender."""
    if "cm_ui_dump" not in sys.modules:
        path = list(sys.path)
        try:
            sys.path.insert(0, os.path.join(REPO, "scripts", "headless"))
            sys.modules["cm_ui_dump"] = import_module("ui_dump")
        finally:
            sys.path[:] = path
    return sys.modules["cm_ui_dump"]


def own_classes(base):
    seen, todo = [], [base]
    while todo:
        for cls in todo.pop().__subclasses__():
            todo.append(cls)
            if cls.__module__.startswith(addon_name() + ".") or cls.__module__ == addon_name():
                if getattr(cls, "is_registered", False):
                    seen.append(cls)
    return sorted(set(seen), key=lambda c: c.__name__)


def place(kind='VIEW_3D', region='WINDOW'):
    """Override arguments of the first such area of any window ({} when there is none)."""
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == kind:
                reg = next((r for r in area.regions if r.type == region), None)
                if reg is not None:
                    return {"window": win, "area": area, "region": reg}
    return {}


def rss_mb():
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (n, ctypes.c_size_t) for n in ("peak", "rss", "a", "b", "c", "d", "pagefile", "peak_pagefile")]
    c = Counters()
    c.cb = ctypes.sizeof(c)
    kernel = ctypes.WinDLL("kernel32")
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    psapi = ctypes.WinDLL("psapi")
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    ok = psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(c), c.cb)
    return round(c.rss / 2 ** 20, 1) if ok else None


class Tee:
    """Keeps what is printed (operator reports, handler tracebacks) and passes it on."""

    def __init__(self, stream):
        self.stream, self.text = stream, []

    def write(self, s):
        self.text.append(s)
        return self.stream.write(s) if self.stream is not None else len(s)

    def flush(self):
        if self.stream is not None:
            self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


@contextmanager
def captured():
    """List that holds the printed text afterwards."""
    out, err, box = sys.stdout, sys.stderr, []
    tee_out, tee_err = Tee(out), Tee(err)
    sys.stdout, sys.stderr = tee_out, tee_err
    try:
        yield box
    finally:
        sys.stdout, sys.stderr = out, err
        box.append("".join(tee_out.text))
        box.append("".join(tee_err.text))


REPORT = re.compile(r"^(?:Info|Warning|Error|Error Invalid Input|Operator): (.+)$", re.M)


def reports_of(text):
    return [m.strip()[:400] for m in REPORT.findall(text)]


def signature(kind, text):
    """Same failure, same signature: the last code line and the message without ids and numbers."""
    where = re.findall(r'File "([^"]+)", line (\d+), in (\S+)', text)
    last = [line for line in text.strip().splitlines() if line.strip() and not line.startswith("Location:")][-1:] or [""]
    msg = re.sub(r"(ID|UUID|GML)?_?[0-9a-fA-F-]{8,}|\d+(\.\d+)?", "#", last[0])[:160]
    at = f"{os.path.basename(where[-1][0])}:{where[-1][1]} {where[-1][2]}" if where else ""
    return f"{kind} | {at} | {msg}"


# --- what a step sees -----------------------------------------------------------------------------
class Ctx:
    def __init__(self, run):
        self.run, self.scenario, self.n_scene = run, "", 0
        self.reset_step()

    def reset_step(self):
        self.result, self.job, self.detail = None, None, {}

    # data
    @property
    def scene(self):
        return bpy.context.scene

    def of(self, *types):
        return sorted((o for o in self.scene.objects if str(o.get("cgml3_feature") or "") in types), key=lambda o: o.name)

    def buildings(self):
        return self.of("Building")

    def b(self, i=0):
        found = self.buildings()
        if not found:
            raise NotApplicable("no building in the scene")
        return found[i % len(found)]

    def windows(self):
        return [o for o in self.of("Window", "Door", "WindowSurface", "DoorSurface") if o.type == 'MESH']

    def pick(self, items, i, what):
        if not items:
            raise NotApplicable(f"no {what} in the scene")
        return items[i % len(items)]

    def file(self, key):
        """A copy of the data file (with its image folder), made once per scenario."""
        folder = os.path.join(self.run.files, f"{self.n_scene}_{self.scenario}", key)
        src = os.path.normpath(self.run.extra.get(key) or FILES[key])
        dst = os.path.join(folder, os.path.basename(src))
        if not os.path.isfile(dst):
            if not os.path.isfile(src):
                raise NotApplicable(f"missing data file {src}")
            os.makedirs(folder, exist_ok=True)
            shutil.copy2(src, dst)
            if key in TEXTURED:
                for extra in glob.glob(os.path.join(os.path.dirname(src), "*.png")):
                    shutil.copy2(extra, folder)
                if os.path.isdir(os.path.join(os.path.dirname(src), "images")):
                    shutil.copytree(os.path.join(os.path.dirname(src), "images"), os.path.join(folder, "images"))
        return dst

    def out(self, name):
        folder = os.path.join(self.run.files, f"{self.n_scene}_{self.scenario}", "exports", str(len(self.run.doc["steps"])))
        os.makedirs(folder, exist_ok=True)
        return os.path.join(folder, name)

    # acting like the user
    def op(self, idname, **kw):
        """In a window an operator that starts a job is called like its button: ``wait_job`` has the outcome. One that
        asks for a file or a confirmation first gets ``kw`` as the answer."""
        cat, name = idname.split(".")
        bj, op = addon("common.background_job"), getattr(getattr(bpy.ops, cat), name)
        rna = getattr(bpy.types, op.idname(), None)
        button = self.run.live and rna is not None and issubclass(rna, bj.JobOperator)
        asks = rna.__dict__.get("invoke") if button and idname in ASKING else None
        if asks:
            rna.invoke = lambda op, context, event: op.execute(context)
        try:
            self.result = op('INVOKE_DEFAULT' if button else 'EXEC_DEFAULT', **kw)
        finally:
            if asks:
                rna.invoke = asks
        self.job = bj.running() if button else None
        return self.result

    def api(self, name, *args, **kw):
        res = getattr(addon("shared.agent_api"), name)(*args, **kw)
        self.detail["api"] = str(res["message"])[:300]
        if not res["ok"]:
            if res["error_code"] == "INTERNAL":
                raise AssertionError(f"agent_api.{name}: {res['message']}")
            raise Refused(f"{res['error_code']}: {res['message']}")
        return res

    def select(self, objs, active=None):
        layer = bpy.context.view_layer
        for o in list(bpy.context.selected_objects):
            o.select_set(False)
        for o in objs:
            if o.name in layer.objects:
                o.select_set(True)
        layer.objects.active = active or (objs[0] if objs else None)

    def object_mode(self):
        if bpy.context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')

    def walls(self, b):
        """(gml_id, face, normal, frame) of the wall faces of building ``b`` that take openings, largest first."""
        rep = addon("shared.agent_api").inspect_building(b)
        out = [(s["gml_id"], f["index"], f["normal"], f["frame"]) for p in [rep, *rep["parts"]] for s in p["surfaces"]
               for f in s["faces"] if f.get("can_host") and f["frame"]["width"] > 2.5 and f["frame"]["height"] > 2.5]
        if not out:
            raise NotApplicable("no wall large enough")
        return sorted(out, key=lambda w: (-round(w[3]["width"] * w[3]["height"], 2), w[1], w[3]["origin"]))

    def wait_job(self):
        """Generator: until the add-on's background work is done (cancelled after JOB_LIMIT_S)."""
        bj = addon("common.background_job")
        t0 = time.perf_counter()
        while bj.running() is not None:
            if time.perf_counter() - t0 > JOB_LIMIT_S:
                bj.cancel_current()
                raise StepTimeout(f"background job still running after {JOB_LIMIT_S} s")
            yield
        job, self.job = self.job, None
        if job is not None and job.state != "done":
            if job.error is not None and not isinstance(job.error, bj.JobFailed):
                raise job.error
            raise Refused(job.message)

    def sessions(self):
        return addon("ops.browse_gml")._sessions

    def session(self):
        s = addon("ops.browse_gml").active_session(bpy.context)
        if s is None or not s.complete:
            raise NotApplicable("no preview open")
        return s


# --- steps ----------------------------------------------------------------------------------------
STEPS = {}


class Step:
    def __init__(self, name, fn, guard, args, weight, kind, raw):
        self.name, self.fn, self.guard, self.args, self.weight, self.kind, self.raw = \
            name, fn, guard, args, weight, kind, raw


def has_buildings(c):
    return bool(c.buildings())


def in_object(c):
    return bpy.context.mode == 'OBJECT'


def obj_b(c):
    return in_object(c) and has_buildings(c)


def room(c):
    return in_object(c) and len(c.buildings()) < MAX_CHAOS_BUILDINGS


def small(c):
    return obj_b(c) and len(c.scene.objects) < PROBE_OBJECTS


def previewing(c):
    s = addon("ops.browse_gml").active_session(bpy.context)
    return s is not None and s.complete


def no_args(rng, c):
    return {}


def step(name, guard=None, args=no_args, weight=2, kind="", raw=False):
    """Register a step. ``weight`` 0 = never in chaos; ``kind`` "open" = must load something or say why;
    ``raw`` = run without a 3D-view context override (the step replaces the window's file or scene)."""
    def deco(fn):
        STEPS[name] = Step(name, fn, guard or (lambda c: True), args, weight, kind, raw)
        return fn
    return deco


def any_b(rng, c):
    return {"i": rng.randrange(12)}


# open
@step("open.preview", room, lambda r, c: {"key": r.choice(["lod2_30", "lod3_30", "lod2_20", "lod2_cj", "delft", "seq"])},
      kind="open")
def open_preview(c, key="lod2_30"):
    c.op("cgml3.browse_gml_file", filepath=c.file(key))
    yield from c.wait_job()
    c.detail["outlines"] = len(c.session().entries)


@step("open.pick_load", lambda c: room(c) and previewing(c),
      lambda r, c: {"n": r.randint(1, 3), "mode": r.choice(["LOD2", "HIGHEST"])}, weight=5, kind="open")
def open_pick_load(c, n=3, mode='HIGHEST'):
    ids = range(min(n, len(c.session().entries)))
    c.op("cgml3.browse_select", action='SET', indices=",".join(map(str, ids)))
    c.op("cgml3.browse_load", mode=mode)


@step("open.resume", lambda c: in_object(c) and bool(addon("ops.browse_gml").proxy_objects("file")))
def open_resume(c):
    c.op("cgml3.browse_resume")
    yield from c.wait_job()


@step("open.close_preview", previewing, weight=1)
def open_close_preview(c):
    c.op("cgml3.browse_close")


@step("open.whole", room, lambda r, c: {"key": r.choice(["lod2_30", "lod2_20", "lod3_30", "lod2_cj", "delft",
                                                        "tex_FullAppearance_30"])}, weight=4, kind="open")
def open_whole(c, key="lod2_30"):
    c.op("cgml3.import_gml_file", filepath=c.file(key), load_mode='ALL')


@contextmanager
def foreground():
    """The add-on's root module believes it runs with a window: background Blender skips the "large file" question."""
    root = addon()

    class App:
        background = False

        def __getattr__(self, name):
            return getattr(bpy.app, name)

    class Bpy:
        app = App()

        def __getattr__(self, name):
            return getattr(bpy, name)
    real, root.bpy = root.bpy, (Bpy() if bpy.app.background else bpy)
    try:
        yield
    finally:
        root.bpy = real


@step("open.auto", room, lambda r, c: {"key": r.choice(["S", "lod2_30"])}, weight=1, kind="open")
def open_auto(c, key="S"):
    """Open Whole File from a script (load_mode AUTO): above the Browse-first threshold it loads nothing and has to
    say so. The button asks in a dialog, which cannot be clicked here."""
    with foreground():
        c.op("cgml3.import_gml_file", filepath=c.file(key))


def online_area(c, lon=None, lat=None):
    p = c.scene.cgml3_tiles3d
    p.aoi_mode, p.buffer_m, p.max_tiles = 'COORDINATE', 25.0, 6
    if lon is not None:
        p.lon, p.lat = lon, lat
    return p


@step("open.online_cityjson", lambda c: c.run.network and room(c), weight=1, kind="open")
def open_online_cityjson(c):
    p = c.scene.cgml3_cityjson_url
    p.max_features = 50
    online_area(c, 4.3571, 52.0116)   # Delft: the default source is 3DBAG
    c.op("cgml3.cityjson_url_load")
    yield from c.wait_job()


@step("open.online_tiles", lambda c: c.run.network and room(c), lambda r, c: {"textures": r.random() < 0.5},
      weight=1, kind="open")
def open_online_tiles(c, textures=False):
    p = c.scene.cgml3_tiles3d
    p.source = "HH_LOD3_TEX" if textures else "HH_LOD3"
    p.with_textures = textures
    online_area(c)
    before = len(bpy.data.images)
    c.op("cgml3.tiles3d_load")
    yield from c.wait_job()
    c.detail["new_images"] = len(bpy.data.images) - before
    if textures and not c.detail["new_images"]:
        c.run.broken("no-textures", "a textured source was loaded with Textures on, yet no image arrived")


# look
@step("look.tabs", weight=3)
def look_tabs(c):
    """Every tab, Open source and Save target; per view the panel draw time and (with a window) one redraw."""
    wm, ms = bpy.context.window_manager, {}
    views = [("OPEN", "cgml_open_source", s) for s in ("FILE", "DATABASE", "ONLINE")] + \
            [("EDIT", "", ""), ("CHECK", "", ""), ("SAVE", "cgml_save_target", "FILE"), ("SAVE", "cgml_save_target", "DATABASE")]
    for tab, prop, value in views:
        wm.cgml_panel_tab = tab
        if prop:
            setattr(wm, prop, value)
        draws, raised = c.run.draw_panels()
        c.run.panel_errors += raised
        ms[f"{tab} {value}".strip()] = {"panels_ms": draws, "redraw_ms": c.run.redraw_ms(1)}
        yield
    wm.cgml_open_source = wm.cgml_save_target = 'FILE'
    c.detail["views"] = ms


@step("look.shading", lambda c: not bpy.app.background, lambda r, c: {"type": r.choice(sorted(SHAPES))})
def look_shading(c, type='MATERIAL'):
    place()["area"].spaces.active.shading.type = type


@step("look.theme", has_buildings, lambda r, c: {"mode": r.choice(["FUNCTION", "YEAR", "MISSING", "OFF"])})
def look_theme(c, mode='FUNCTION'):
    c.op("cgml.theme_view", mode=mode)


@step("look.select_one", obj_b, any_b)
def look_select_one(c, i=0):
    c.select([c.b(i)])


@step("look.select_all", obj_b)
def look_select_all(c):
    c.op("object.select_all", action='SELECT')


@step("look.select_none", in_object, weight=1)
def look_select_none(c):
    c.op("object.select_all", action='DESELECT')


# draw
@step("draw.new_building", room, lambda r, c: {"x": r.randrange(-80, 80, 20), "height": r.choice([6.0, 9.0])}, weight=3)
def draw_new_building(c, x=60, height=9.0):
    ring = [[x, 60, 0], [x + 12, 60, 0], [x + 12, 68, 0], [x, 68, 0]]
    c.op("cgml.building_new", points=json.dumps(ring), height=height)
    w = addon("shared.georef").world()
    c.detail["scene_crs"] = str(w.get("cgml_CRS")) if w is not None else None


@step("draw.roof", obj_b, lambda r, c: {"i": r.randrange(12), "type": r.choice(["1000", "2100", "3100", "3200", "3500"])}, weight=3)
def draw_roof(c, i=None, type="3100"):
    b = c.b(i) if i is not None else authored(c)
    c.api("add_roof", b["gml_id"], roof_type=type)


def authored(c):
    return c.pick([b for b in c.buildings() if b.get("cgml_source") == "authored"], 0, "building drawn here")


def opening_args(r, c):
    return {"i": r.randrange(12), "wall": r.randrange(4), "u": round(r.uniform(0.2, 0.8), 2)}


@step("draw.window", obj_b, opening_args, weight=5)
def draw_window(c, i=None, wall=0, u=0.3, v=0.6):
    walls = c.walls(c.b(i) if i is not None else authored(c))
    gid, face, _n, _f = walls[wall % len(walls)]
    c.api("add_opening", gid, face, u, v, 1.2, 1.2, "Window")


@step("draw.door", obj_b, opening_args)
def draw_door(c, i=None, wall=0, u=0.7):
    walls = c.walls(c.b(i) if i is not None else authored(c))
    gid, face, _n, frame = walls[wall % len(walls)]
    c.api("add_opening", gid, face, u, 1.05 / frame["height"], 1.0, 2.1, "Door")


@step("draw.balcony", obj_b, opening_args)
def draw_balcony(c, i=None, wall=1, u=0.5):
    b = c.b(i) if i is not None else authored(c)
    walls = c.walls(b)
    _gid, _face, normal, f = walls[wall % len(walls)]
    p = [f["origin"][k] + f["u_axis"][k] * f["width"] * u + f["v_axis"][k] * f["height"] * 0.5 for k in range(3)]
    c.api("add_balcony", b["gml_id"], p, normal, width=min(3.0, f["width"] * 0.5))


@step("draw.chimney", obj_b, any_b)
def draw_chimney(c, i=None):
    b = c.b(i) if i is not None else authored(c)
    roofs = sorted((o for o in b.children_recursive if o.get("cgml3_feature") == "RoofSurface" and o.type == 'MESH'
                    and o.data.polygons), key=lambda o: o.name)
    roof = c.pick(roofs, 0, "roof surface")
    face = max(roof.data.polygons, key=lambda p: p.area)
    c.api("add_chimney", b["gml_id"], roof.matrix_world @ face.center,
          (roof.matrix_world.to_3x3() @ face.normal).normalized())


def enter_facade(c, i):
    b = c.b(i)
    meshes = [o for o in [b, *b.children_recursive] if o.type == 'MESH' and o.visible_get()]
    c.select([c.pick(meshes, 0, "visible mesh")])
    c.op("cgml.facade_edit_start")


@step("draw.facade_in", obj_b, any_b, weight=3)
def draw_facade_in(c, i=0):
    enter_facade(c, i)


@step("draw.facade_out", lambda c: bpy.context.mode == 'EDIT_MESH', weight=8)
def draw_facade_out(c):
    c.op("object.mode_set", mode='OBJECT')


def one_wall_face(c):
    """In Edit Mode: make a wall active with its largest face selected; the wall object and the face index."""
    import bmesh
    wall = c.pick(sorted((o for o in bpy.context.objects_in_mode if o.get("cgml3_feature") == "WallSurface"),
                         key=lambda o: o.name), 0, "wall in Edit Mode")
    bpy.context.view_layer.objects.active = wall
    bpy.ops.mesh.select_all(action='DESELECT')
    bm = bmesh.from_edit_mesh(wall.data)
    if not bm.faces:
        raise NotApplicable("the wall has no face")
    face = max(bm.faces, key=lambda f: f.calc_area())
    face.select_set(True)
    bm.faces.active = face
    index = face.index
    bmesh.update_edit_mesh(wall.data)
    return wall, index


@step("draw.assign_class", obj_b, lambda r, c: {"i": r.randrange(12), "cls": r.choice(["RoofSurface", "WallSurface", "ClosureSurface"])})
def draw_assign_class(c, i=0, cls="ClosureSurface"):
    enter_facade(c, i)
    try:
        one_wall_face(c)
        c.scene.cgml3_modeltyper_props.category_enum = cls
        c.op("cgml3_modeltyper.manual_assign")
    finally:
        c.object_mode()


@step("draw.copy_paste", lambda c: obj_b(c) and bool(c.windows()),
      lambda r, c: {"i": r.randrange(12), "w": r.randrange(9), "u": round(r.uniform(0.15, 0.85), 2)}, weight=3)
def draw_copy_paste(c, i=0, w=0, u=0.85):
    can_copy = addon("ops.facade_authoring")._is_stamp_source
    src = c.pick([o for o in c.windows() if can_copy(o)], w, "window that can be copied")
    c.select([src])
    c.op("cgml.set_semantic_stamp_source")
    enter_facade(c, i)
    try:
        wall, face = one_wall_face(c)
        c.op("cgml.semantic_stamp", object_name=wall.name, object_gml_id=str(wall.get("gml_id") or ""),
             face_index=face, position_uv=(u, 0.6))
    finally:
        c.object_mode()


@step("draw.adopt_cube", room, lambda r, c: {"x": r.randrange(-80, 80, 20)})
def draw_adopt_cube(c, x=-60):
    bpy.ops.mesh.primitive_cube_add(size=8, location=(x, -60, 4))
    c.op("cgml.make_citygml")


@step("draw.adopt_tiles", lambda c: in_object(c) and any(o.get("tiles3d_source_id") and not o.get("cgml3_feature")
                                                         for o in c.scene.objects))
def draw_adopt_tiles(c):
    c.select([c.pick(sorted((o for o in c.scene.objects if o.get("tiles3d_source_id") and not o.get("cgml3_feature")),
                            key=lambda o: o.name), 0, "3D Tiles building")])
    c.op("cgml.make_citygml", identity='NEW')


# semantics
@step("sem.code", obj_b, lambda r, c: {"i": r.randrange(12), "slot": r.choice(["function", "roofType"]), "k": r.randrange(8)})
def sem_code(c, i=0, slot="function", k=1):
    c.select([c.b(i)])
    wm, prop, card = bpy.context.window_manager, f"cgml_attr_{slot}", addon("ui.attribute_card")
    getattr(wm, prop)
    codes = [it[0] for it in card._ITEMS[slot] if not it[0].startswith("__")]
    setattr(wm, prop, codes[k % len(codes)])
    c.detail["read_back"] = getattr(wm, prop)


@step("sem.storeys", obj_b, lambda r, c: {"i": r.randrange(12), "n": r.randint(1, 9)})
def sem_storeys(c, i=0, n=3):
    c.select([c.b(i)])
    bpy.context.window_manager.cgml_attr_storeys = n
    c.detail["read_back"] = bpy.context.window_manager.cgml_attr_storeys


@step("sem.generic", obj_b, lambda r, c: {"i": r.randrange(12), "add": r.random() < 0.6})
def sem_generic(c, i=0, add=True):
    c.select([c.b(i)])
    if add:
        c.op("cgml.attr_generic_set", name="scenario_note", kind='STRING', value="Prüfung")
    else:
        c.op("cgml.attr_generic_remove", name="scenario_note")


# check
def scope(c, i):
    c.select([] if i is None else [c.b(i)])


@step("check.geometry", obj_b, lambda r, c: {"i": r.choice([None, 0, 1, 2])}, weight=4)
def check_geometry(c, i=None):
    scope(c, i)
    c.op("cgml.check_geometry")
    yield from c.wait_job()
    c.detail["findings"] = len(addon("ops.validation").last_rows(c.scene) or [])


@step("check.planarity", obj_b, lambda r, c: {"i": r.choice([None, 0, 1])})
def check_planarity(c, i=None):
    scope(c, i)
    c.op("cgml.check_planarity")


@step("check.openings", obj_b, any_b)
def check_openings(c, i=0):
    scope(c, i)
    c.op("cgml.validate_building_openings")


def repair_codes():
    return [e.identifier for e in bpy.ops.cgml.repair_geometry.get_rna_type().properties["code"].enum_items]


@step("check.repair", obj_b, lambda r, c: {"i": r.randrange(12), "code": r.choice(repair_codes())}, weight=3)
def check_repair(c, i=0, code="GE_S_NOT_CLOSED"):
    scope(c, i)
    c.op("cgml.repair_geometry", code=code)
    yield from c.wait_job()


@step("check.fix_planarity", obj_b, any_b)
def check_fix_planarity(c, i=0):
    scope(c, i)
    c.op("cgml.fix_planarity")
    yield from c.wait_job()


@step("check.show_finding", lambda c: obj_b(c) and bool(addon("ops.validation").last_rows(c.scene)))
def check_show_finding(c, index=0):
    c.op("cgml.show_finding", index=index)


@step("check.fix_finding", lambda c: obj_b(c) and bool(addon("ops.validation").last_rows(c.scene)), weight=1)
def check_fix_finding(c, index=0):
    """Must refuse: only a person can press OK in its dialog."""
    c.op("cgml.fix_finding", index=index)


# save
@contextmanager
def export_props(c, **values):
    p = c.scene.cgml3
    old = {k: getattr(p, k) for k in values}
    try:
        for k, v in values.items():
            setattr(p, k, v)
        yield
    finally:
        for k, v in old.items():
            setattr(p, k, v)


def export_args(r, c):
    return {"scope": r.choice(["SCENE", "SELECTION"]), "textures": r.random() < 0.4}


def written(c, path):
    c.detail["bytes"] = os.path.getsize(path) if os.path.isfile(path) else None
    images = os.path.join(os.path.dirname(path), "appearance")
    c.detail["images"] = len(os.listdir(images)) if os.path.isdir(images) else 0


@step("save.gml", obj_b, lambda r, c: {"version": r.choice(["3.0", "2.0"]), **export_args(r, c)}, weight=3)
def save_gml(c, version="3.0", scope="SCENE", textures=False, xsd=False, n=None):
    if n is not None:
        c.select(c.buildings()[:n])
        scope = "SELECTION"
    path = c.out(f"{'t' if textures else 'p'}_{version[0]}.gml")
    with export_props(c, export_textures=textures, xsd_validate=xsd):
        c.op("cgml3.export_gml_file", filepath=path, citygml_version=version, scope=scope)
    yield from c.wait_job()
    written(c, path)


@step("save.cityjson", obj_b, lambda r, c: {"seq": r.random() < 0.3, **export_args(r, c)}, weight=3)
def save_cityjson(c, seq=False, scope="SCENE", textures=False):
    path = c.out(f"{'t' if textures else 'p'}.city.json{'l' if seq else ''}")
    with export_props(c, export_textures=textures):
        c.op("cgml3.export_cityjson_file", filepath=path, sequence=seq, scope=scope)
    yield from c.wait_job()
    written(c, path)


def own_sources(c):
    co, gr = addon("shared.cityjson_open"), addon("shared.georef")
    base = os.path.normcase(os.path.abspath(c.run.files))
    return [s for s in co.sources(gr.world()) if os.path.normcase(os.path.abspath(s)).startswith(base)]


@step("save.into_source", lambda c: small(c) and bool(own_sources(c)))
def save_into_source(c):
    c.op("cgml3.save_cityjson_source", filepath=sorted(own_sources(c))[0])
    yield from c.wait_job()


@step("save.blend_reopen", in_object, weight=1, raw=True)
def save_blend_reopen(c):
    path = c.out("scene.blend")
    t0 = time.perf_counter()
    bpy.ops.wm.save_as_mainfile(filepath=path, copy=True)
    t1 = time.perf_counter()
    c.result = bpy.ops.wm.open_mainfile(filepath=path, load_ui=False)
    c.detail.update(save_s=round(t1 - t0, 3), open_s=round(time.perf_counter() - t1, 3),
                    mb=round(os.path.getsize(path) / 2 ** 20, 2))


# close
@step("close.unload_selected", lambda c: in_object(c) and previewing(c) and bool(c.session().loaded), weight=2)
def close_unload_selected(c):
    s = c.session()
    roots = sorted(addon("ops.browse_gml")._feature_objects(s), key=lambda o: o.name)
    c.select([c.pick(roots, 0, "loaded building")])
    c.op("cgml3.browse_unload")


@step("close.unload_all", lambda c: in_object(c) and previewing(c) and bool(c.session().loaded), weight=1)
def close_unload_all(c):
    c.op("cgml3.browse_unload", all=True)


@step("close.delete_building", obj_b, any_b, weight=1)
def close_delete_building(c, i=0):
    b = c.b(i)
    c.select([b, *b.children_recursive])
    c.op("object.delete")


@step("close.delete_all", obj_b, weight=0)
def close_delete_all(c):
    """The user's own way to empty a scene: A, X."""
    c.op("object.select_all", action='SELECT')
    c.op("object.delete")


# the wrong moves of a real user
@step("wrong.delete", obj_b, lambda r, c: {"what": r.choice(["WallSurface", "RoofSurface", "Window", "root"]), "k": r.randrange(9)})
def wrong_delete(c, what="WallSurface", k=0):
    c.select([c.b(k) if what == "root" else c.pick(c.windows() if what == "Window" else c.of(what), k, what)])
    c.op("object.delete")


@step("wrong.duplicate", obj_b, lambda r, c: {"what": r.choice(["building", "root", "window"]), "k": r.randrange(9)})
def wrong_duplicate(c, what="building", k=0):
    if what == "window":
        objs = [c.pick(c.windows(), k, "window")]
    else:
        if len(c.buildings()) >= MAX_CHAOS_BUILDINGS:
            raise NotApplicable("enough buildings")
        objs = [c.b(k)] + (list(c.b(k).children_recursive) if what == "building" else [])
    c.select(objs)
    c.op("object.duplicate")


@step("wrong.join", lambda c: obj_b(c) and len(c.buildings()) > 1, lambda r, c: {"i": r.randrange(6), "surfaces": r.random() < 0.6}, weight=1)
def wrong_join(c, i=0, surfaces=True):
    pair = [c.b(i), c.b(i + 1)]
    meshes = [o for b in pair for o in ([b, *b.children_recursive] if surfaces else [b]) if o.type == 'MESH']
    c.select(meshes)
    c.op("object.join")


@step("wrong.rename", obj_b, any_b, weight=1)
def wrong_rename(c, i=0):
    b = c.b(i)
    b.name = "Mein Häuschen"
    for o in b.children[:2]:
        o.name = "Wand"


@step("wrong.transform", obj_b, lambda r, c: {"what": r.choice(["building", "window"]), "k": r.randrange(9),
                                             "how": r.choice(["move", "rotate", "scale"])}, weight=3)
def wrong_transform(c, what="building", k=0, how="move"):
    c.select([c.b(k) if what == "building" else c.pick(c.windows(), k, "window")])
    if how == "move":
        c.op("transform.translate", value=(3.0, 1.0, 0.5))
    elif how == "rotate":
        c.op("transform.rotate", value=math.radians(20), orient_axis='Z')
    else:
        c.op("transform.resize", value=(1.3, 1.3, 1.3))


@step("wrong.apply_scale", obj_b, any_b, weight=1)
def wrong_apply_scale(c, i=0):
    b = c.b(i)
    c.select([b, *b.children_recursive])
    c.op("object.transform_apply", location=False, rotation=False, scale=True)


@step("wrong.hide", obj_b, any_b, weight=1)
def wrong_hide(c, i=0):
    b = c.b(i)
    c.select([b, *b.children_recursive])
    c.op("object.hide_view_set")


@step("wrong.unhide", in_object, weight=1)
def wrong_unhide(c):
    c.op("object.hide_view_clear")


@step("wrong.reparent", obj_b, lambda r, c: {"i": r.randrange(6), "how": r.choice(["clear", "building"])}, weight=1)
def wrong_reparent(c, i=0, how="clear"):
    if how == "clear":
        c.select([c.pick(c.windows() or c.of("WallSurface"), i, "child")])
        c.op("object.parent_clear", type='CLEAR_KEEP_TRANSFORM')
    else:
        if len(c.buildings()) < 2 or c.b(i) is c.b(i + 1):
            raise NotApplicable("one building")
        c.select([c.b(i), c.b(i + 1)], active=c.b(i + 1))
        c.op("object.parent_set", type='OBJECT')


@step("wrong.export_in_edit", lambda c: bpy.context.mode == 'EDIT_MESH' and len(c.scene.objects) < PROBE_OBJECTS,
      lambda r, c: {"json": r.random() < 0.5}, weight=6)
def wrong_export_in_edit(c, json=False):
    if json:
        c.op("cgml3.export_cityjson_file", filepath=c.out("edit.city.json"))
    else:
        c.op("cgml3.export_gml_file", filepath=c.out("edit.gml"))
    yield from c.wait_job()


@step("wrong.check_in_edit", lambda c: bpy.context.mode == 'EDIT_MESH', weight=4)
def wrong_check_in_edit(c):
    c.op("cgml.check_geometry")
    yield from c.wait_job()


@step("wrong.other_crs", lambda c: room(c) and has_buildings(c), kind="open")
def wrong_other_crs(c):
    gr = addon("shared.georef")
    lock = gr.scene_crs_lock()
    before = {o.name for o in bpy.data.objects}
    try:
        c.op("cgml3.import_gml_file", load_mode='ALL',
             filepath=c.file("lod2_30" if lock and gr.same_crs(lock, "EPSG:28992") else "delft"))
        yield from c.wait_job()
    finally:
        new = {o.name for o in bpy.data.objects} - before
        if lock and new:
            c.run.broken("mixed-crs", f"scene locked to {lock}, yet {len(new)} objects of another CRS were added")


@step("wrong.open_twice", room, lambda r, c: {"key": r.choice(["lod2_30", "lod2_cj"])}, weight=1, kind="open")
def wrong_open_twice(c, key="lod2_30"):
    for _ in range(2):
        c.op("cgml3.import_gml_file", filepath=c.file(key), load_mode='ALL')
        yield from c.wait_job()
    ids = [b.get("gml_id") for b in c.buildings()]
    c.detail["duplicate_gml_ids"] = len(ids) - len(set(ids))


@step("wrong.load_twice", lambda c: room(c) and previewing(c) and bool(c.session().selected), weight=2, kind="open")
def wrong_load_twice(c):
    for _ in range(2):
        c.op("cgml3.browse_load", mode='HIGHEST')
        yield from c.wait_job()


@step("wrong.press_while_busy", lambda c: c.run.live and room(c), weight=2)
def press_while_busy(c):
    """Press other things while a file is being read: each says that it has to wait, and the job goes on."""
    c.op("cgml3.browse_gml_file", filepath=c.file("S"))
    job, taken = c.job, []
    for idname, kw in (("cgml3.import_gml_file", {"filepath": c.file("lod2_30"), "load_mode": 'ALL'}),
                       ("cgml3.browse_gml_file", {"filepath": c.file("lod2_30")}),
                       ("cgml3.export_gml_file", {"filepath": c.out("busy.gml")}), ("cgml.check_geometry", {})):
        try:
            c.op(idname, **kw)
            taken.append(idname)
        except RuntimeError as exc:
            if " is running: wait" not in str(exc):
                taken.append(f"{idname}: {exc}")
    res = addon("shared.agent_api").validate()
    if res["error_code"] != "BUSY":
        taken.append(f"agent_api.validate: {res['message']}")
    if taken:
        c.run.broken("not-refused", f"while {job.title}: {taken}")
    c.job = job
    yield from c.wait_job()


@step("wrong.two_exports", small, weight=1)
def wrong_two_exports(c):
    for ext, idname in ((".gml", "cgml3.export_gml_file"), (".city.json", "cgml3.export_cityjson_file")):
        c.op(idname, filepath=c.out("back_to_back" + ext))
        yield from c.wait_job()


@step("wrong.purge", in_object, weight=1)
def wrong_purge(c):
    c.detail["purged"] = bpy.data.orphans_purge(do_recursive=True)


@step("wrong.other_scene", in_object, weight=1, raw=True)
def wrong_other_scene(c):
    win = place()["window"]
    home, other = win.scene, bpy.data.scenes.new("CM scenario")
    try:
        win.scene = other
        yield
        c.run.panel_errors += c.run.draw_panels()[1]
        yield
    finally:
        win.scene = home
        bpy.data.scenes.remove(other)


@step("wrong.remove_by_script", in_object, weight=1)
def wrong_remove_by_script(c):
    """What a script or the outliner does: objects gone, orphans purged, the World keeps CRS, origin and sources."""
    empty_scene(c)
    bpy.data.orphans_purge(do_recursive=True)
    c.detail["left_in_world"] = world_keys()
    if addon("shared.georef").georef_in_use():
        c.run.broken("left-over-crs", f"no object left, yet the georeference counts as in use: {world_keys()}")


# reset: the add-on's own way first, then by hand
def world_keys():
    return {k: str(w[k])[:80] for w in bpy.data.worlds for k in w.keys() if k.startswith("cgml")}


def empty_scene(c):
    bpy.data.batch_remove(list(c.scene.objects))   # one by one takes 100 s for 300 buildings


@step("reset", weight=0)
def reset(c):
    """Close all city data so the scene CRS is released. Works from any left-over state: Edit Mode, a running job,
    several previews, no object but CRS / origin / sources still in the World, findings of data that is gone."""
    gr, bg = addon("shared.georef"), addon("ops.browse_gml")
    c.detail["found_in_world"] = world_keys()
    addon("common.background_job").cancel_current()
    yield from c.wait_job()
    bg.CGML3_OT_browse_pick.running = False   # pick mode ends itself at the next mouse event
    c.object_mode()
    bpy.ops.cgml.theme_view(mode='OFF')
    for key in list(c.sessions()):
        s = c.sessions()[key]
        if s.loaded:
            bg.unload_features(s, set(s.loaded))
        bg.close_session(s)
    bpy.ops.cgml.clear_findings()
    empty_scene(c)
    for coll in reversed(list(c.scene.collection.children_recursive)):
        if not coll.all_objects:
            bpy.data.collections.remove(coll)
    bpy.data.orphans_purge(do_recursive=True)
    c.detail["left_in_world"] = world_keys()
    if gr.city_data_open():
        c.detail["note"] = "another scene of this file holds city data: its CRS stays"
        return
    if not any(w.get(gr.MANUAL_ORIGIN) for w in bpy.data.worlds) and gr.georef_in_use():
        c.run.broken("left-over-crs", f"all city data closed, georeference still in use: {world_keys()}")
    for owner in (*bpy.data.worlds, c.scene):
        for k in [k for k in owner.keys() if k.startswith("cgml_")]:
            del owner[k]
    if hasattr(c.scene, "cgml3_offset"):
        c.scene.cgml3_offset = (0.0, 0.0, 0.0)


# --- scenarios ------------------------------------------------------------------------------------
def planner(c):
    yield "open.preview", {"key": "lod2_30"}
    yield "open.pick_load", {"n": 3, "mode": 'HIGHEST'}
    yield "look.tabs", {}
    yield "look.select_all", {}
    for i in range(3):
        yield "look.select_one", {"i": i}
        yield "sem.code", {"i": i, "slot": "function", "k": i}
        yield "sem.code", {"i": i, "slot": "roofType", "k": i}
        yield "sem.storeys", {"i": i, "n": 2 + i}
    yield "sem.generic", {"i": 0, "add": True}
    yield "sem.generic", {"i": 0, "add": False}
    for mode in ("FUNCTION", "YEAR", "MISSING", "OFF"):
        yield "look.theme", {"mode": mode}
    yield "check.geometry", {"i": 0}
    yield "check.geometry", {"i": None}
    yield "check.repair", {"i": 0, "code": "GE_S_NOT_CLOSED"}
    yield "check.fix_planarity", {"i": 0}
    yield "save.cityjson", {"scope": "SCENE"}
    yield "save.gml", {"version": "2.0", "scope": "SCENE"}
    yield "close.unload_selected", {}
    yield "open.close_preview", {}
    yield "open.preview", {"key": "lod2_cj"}
    yield "open.pick_load", {"n": 2, "mode": 'HIGHEST'}
    yield "sem.storeys", {"i": 0, "n": 7}
    yield "save.into_source", {}
    yield "close.unload_all", {}
    yield "open.close_preview", {}
    yield "open.preview", {"key": "seq"}
    yield "open.pick_load", {"n": 3, "mode": 'HIGHEST'}
    yield "save.blend_reopen", {}
    yield "open.resume", {}


def artist(c):
    if c.run.network:
        yield "open.online_tiles", {"textures": False}
        yield "open.online_tiles", {"textures": True}
        yield "draw.adopt_tiles", {}
        yield "reset", {}
        yield "open.online_tiles", {"textures": True}
        for t in ("SOLID", "MATERIAL", "SOLID"):
            yield "look.shading", {"type": t}
    yield "draw.new_building", {}
    yield "draw.roof", {"type": "3100"}
    yield "draw.window", {"wall": 0, "u": 0.25}
    yield "draw.window", {"wall": 0, "u": 0.55}
    yield "draw.door", {"wall": 1, "u": 0.3}
    yield "draw.balcony", {"wall": 1, "u": 0.7}
    yield "draw.chimney", {}
    yield "draw.adopt_cube", {}
    yield "draw.copy_paste", {"i": 0, "w": 0, "u": 0.85}
    yield "draw.assign_class", {"i": 0}
    yield "look.tabs", {}
    for textures in (False, True):
        yield "save.gml", {"version": "3.0", "textures": textures}
        yield "save.cityjson", {"textures": textures}
    if c.run.network:   # another country: another CRS, so an empty scene
        yield "reset", {}
        yield "open.online_cityjson", {}
        yield "look.tabs", {}
        yield "save.cityjson", {}


def engineer(c):
    yield "open.whole", {"key": "lod3_30"}
    for i in (0, 1, 2, 0, 1, 2):
        yield "draw.facade_in", {"i": i}
        yield "draw.facade_out", {}
    yield "sem.code", {"i": 0, "slot": "function", "k": 2}
    yield "check.geometry", {"i": None}
    yield "check.show_finding", {}
    yield "draw.facade_out", {}
    yield "check.fix_finding", {}
    yield "check.planarity", {"i": None}
    yield "check.openings", {"i": 0}
    for code in repair_codes():
        yield "check.repair", {"i": 0, "code": code}
    yield "check.fix_planarity", {"i": 0}
    yield "check.geometry", {"i": None}
    yield "save.gml", {"version": "3.0", "xsd": True}
    yield "save.cityjson", {"seq": True}


def leftover(c):
    """The state of the live scene of 2026-12-24: 3DBAG removed by script, its CRS / origin / sources left in the World."""
    yield "open.whole", {"key": "delft"}
    yield "wrong.remove_by_script", {}
    yield "open.auto", {"key": "S"}
    yield "open.whole", {"key": "lod2_30"}


def big(c):
    """The same steps on 30, 100 and 300 buildings of S.gml, so growth shows. Slow."""
    yield "open.auto", {"key": "S"}
    yield "open.preview", {"key": "S"}
    yield "open.pick_load", {"n": 10, "mode": 'HIGHEST'}
    for n in (30, 100, 300):
        c.run.extra[f"S_{n}"] = cut(c, n)
        yield "reset", {}
        yield "open.whole", {"key": f"S_{n}"}
        yield "look.tabs", {}
        yield "look.select_one", {"i": 0}
        yield "look.select_all", {}
        yield "look.select_none", {}
        yield "look.theme", {"mode": 'FUNCTION'}
        yield "look.theme", {"mode": 'OFF'}
        yield "sem.storeys", {"i": 0, "n": 4}
        yield "draw.facade_in", {"i": 0}
        yield "draw.facade_out", {}
        yield "draw.window", {"i": 0, "wall": 0}
        yield "check.geometry", {"i": 0}
        yield "check.planarity", {"i": None}
        yield "save.gml", {"n": 1}
        if n >= 100:
            yield "save.gml", {"n": 30}
        yield "save.gml", {}
        yield "save.cityjson", {}
        yield "check.geometry", {"i": None}
        yield "save.blend_reopen", {}
        yield "close.delete_all", {}


def cut(c, n):
    """The first ``n`` buildings of S.gml as a file of its own."""
    path = os.path.join(c.run.files, f"S_{n}.gml")
    if os.path.isfile(FILES["S"]):
        with open(FILES["S"], encoding="utf-8") as f:
            parts = f.read().split("<cityObjectMember>")
        tail = parts[-1].split("</cityObjectMember>", 1)[1]
        with open(path, "w", encoding="utf-8") as f:
            f.write("<cityObjectMember>".join(parts[:n + 1]) + ("" if n + 1 >= len(parts) else tail))
    return path


def textures(c):
    for key in TEXTURED:
        yield "reset", {}
        yield "open.whole", {"key": key}
        for t in ("MATERIAL", "RENDERED", "WIREFRAME", "SOLID"):
            if not bpy.app.background:
                yield "look.shading", {"type": t}
        for on in (False, True):
            yield "save.gml", {"version": "3.0", "textures": on}
            yield "save.gml", {"version": "2.0", "textures": on}
            yield "save.cityjson", {"textures": on}


def chaos(c):
    rng = c.run.rng
    for _ in range(c.run.steps):
        ready = [s for s in STEPS.values() if s.weight and s.guard(c)]
        s = rng.choices(ready, [s.weight for s in ready])[0]
        yield s.name, s.args(rng, c)


SCENARIOS = {f.__name__: f for f in (planner, artist, engineer, textures, leftover, big, chaos)}


# --- the run --------------------------------------------------------------------------------------
class Run:
    def __init__(self, names, out_json, seed, steps, network):
        self.names, self.out, self.seed, self.steps, self.network = names, os.path.abspath(out_json), seed, steps, network
        self.files = os.path.splitext(self.out)[0] + ".files"
        shutil.rmtree(self.files, ignore_errors=True)
        os.makedirs(self.files)
        self.live = not bpy.app.background
        self.extra, self.panel_errors, self.breaks, self.probing = {}, [], [], False
        self.last_beat = self.gap = 0.0
        self.t0 = time.perf_counter()
        self.c = Ctx(self)
        self.stacks = open(os.path.splitext(self.out)[0] + ".stacks.txt", "w", encoding="utf-8")
        self.doc = {"schema": "cm-scenarios/1", "blender": bpy.app.version_string, "interactive": self.live,
                    "scenarios": [n if isinstance(n, str) else "steps" for n in names], "seed": seed, "steps_wanted": steps,
                    "network": network, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "state": "running",
                    "started": None, "steps": [], "failures": []}
        self.gen = self.main()

    # results
    def write(self):
        tmp = self.out + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.doc, f, indent=1, default=str, ensure_ascii=False)
        for _ in range(20):   # a reader may hold the file for a moment
            try:
                return os.replace(tmp, self.out)
            except PermissionError:
                time.sleep(0.05)

    def broken(self, kind, text):
        self.breaks.append((kind, text))

    def fail(self, rec, kind, text):
        sig = signature(kind, text)
        rec["failures"].append(sig)
        old = next((f for f in self.doc["failures"] if f["signature"] == sig), None)
        if old:
            old["count"] += 1
            return
        self.doc["failures"].append({"signature": sig, "kind": kind, "count": 1, "scenario": rec["scenario"], "i": rec["i"],
                                     "step": rec["step"], "args": rec["args"], "seed": self.seed, "text": text[-3000:]})

    # measuring
    def beat(self):
        now = time.perf_counter()
        self.gap = max(self.gap, now - self.last_beat)
        self.last_beat = now

    def redraw_ms(self, n=5):
        at = place() if self.live else {}
        if not at:
            return None
        with bpy.context.temp_override(**at):
            t0 = time.perf_counter()
            try:
                bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=n)
            except RuntimeError:   # minimised window
                return None
            return round((time.perf_counter() - t0) * 1000 / n, 2)

    def draw_panels(self):
        """(ms of poll + draw of every panel and the top strip as things are now, [errors]). Python time only, with
        the recording layout's own overhead in it."""
        ui, errors = ui_dump(), []

        def errors_in(layout, name):
            for kid in layout._kids:
                if isinstance(kid, ui.Layout):
                    errors_in(kid, name)
                elif kid[0].startswith("!!"):
                    errors.append(f"{name}: {kid[0]}")

        slow = {}

        def draw(cls, method, func=None):
            layout, t = ui.Layout(), time.perf_counter()
            ui.draw(cls, method, layout, func)
            slow[f"{cls.__name__}.{method}"] = round((time.perf_counter() - t) * 1000, 1)
            errors_in(layout, cls.__name__)
        t0 = time.perf_counter()
        panels = own_classes(bpy.types.Panel)
        t_find = time.perf_counter() - t0
        for region, chosen in (("props", [p for p in panels if p.bl_region_type != 'HEADER']),
                               ("header", [p for p in panels if p.bl_region_type == 'HEADER'])):
            at = (place('PROPERTIES', 'WINDOW') if region == "props" else {}) or place()
            obj = bpy.context.active_object
            extra = {"object": obj, "material": getattr(obj, "active_material", None)} if region == "props" else {}
            with bpy.context.temp_override(**at, **extra):
                for cls in chosen:
                    t = time.perf_counter()
                    try:
                        polled = ui.polls(cls)
                        slow[f"{cls.__name__}.poll"] = round((time.perf_counter() - t) * 1000, 1)
                        if not polled:
                            continue
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f"{cls.__name__}: !! poll failed: {type(exc).__name__}: {exc}")
                        continue
                    draw(cls, "draw")
        strip = bpy.types.VIEW3D_HT_tool_header
        with bpy.context.temp_override(**(place('VIEW_3D', 'TOOL_HEADER') or place())):
            for f in getattr(strip.draw, "_draw_funcs", ()):
                if f.__module__.startswith(addon_name()):
                    draw(strip, f.__name__, f)
        self.slowest = dict(sorted(((k, v) for k, v in slow.items() if v >= 5), key=lambda kv: -kv[1])[:4])
        return round((time.perf_counter() - t0 - t_find) * 1000, 2), errors

    def counts(self):
        return {**{n: len(getattr(bpy.data, n)) for n in ("objects", "meshes", "materials", "images")},
                "buildings": len(self.c.buildings()), "selected": len(bpy.context.selected_objects),
                "mode": bpy.context.mode, "rss_mb": rss_mb()}

    # one step
    def run_step(self, name, args):
        """Generator: yields the seconds until it wants to go on."""
        s, c = STEPS[name], self.c
        c.reset_step()
        self.panel_errors, self.breaks = [], []
        rec = {"i": len(self.doc["steps"]), "scenario": c.scenario, "step": name, "args": args, "status": "ok",
               "seconds": 0.0, "failures": []}
        self.doc["started"] = {k: rec[k] for k in ("i", "scenario", "step", "args")} | {"at": time.strftime("%H:%M:%S")}
        self.write()
        texts, error = [], ""
        before = {o.as_pointer() for o in bpy.data.objects}
        limit = threading.Timer(JOB_LIMIT_S, addon("common.background_job").cancel_current)
        limit.daemon = True
        limit.start()
        faulthandler.dump_traceback_later(FREEZE_DUMP_S if self.live else HANG_S, exit=not self.live, file=self.stacks)
        self.gap, self.last_beat = 0.0, time.perf_counter()
        t0 = time.perf_counter()

        def whole_step():
            if not s.guard(c):
                raise NotApplicable("guard")
            work = s.fn(c, **args)
            if hasattr(work, "__next__"):
                yield from work
            yield from c.wait_job()   # with a window, loading and indexing go on after the operator returned

        def go():
            """One tick of the step; False when it is finished."""
            nonlocal error
            with captured() as box:
                try:
                    with nullcontext() if s.raw else bpy.context.temp_override(**place()):
                        next(work)
                        return True
                except StopIteration:
                    return False
                except NotApplicable as exc:
                    rec["status"], error = "n/a", str(exc)
                except Refused as exc:
                    rec["status"], error = "refused", str(exc)
                except StepTimeout as exc:
                    rec["status"], error = "timeout", str(exc)
                except Exception as exc:  # noqa: BLE001 - sorted into the add-on's and ours below
                    self.classify(rec, exc)
                    error = str(exc)
                finally:
                    if self.live is False:
                        bpy.context.view_layer.update()   # depsgraph handlers; a window does this by itself
                    texts.append(box)
            return False
        work = whole_step()
        while go():
            yield BEAT_S
        rec["seconds"] = round(time.perf_counter() - t0, 3)
        limit.cancel()
        with captured() as late:   # handlers and timers that run in the redraw after the step
            yield 3 * BEAT_S
        faulthandler.cancel_dump_traceback_later()
        self.beat()
        if self.live:
            rec["freeze_s"] = round(self.gap, 3)
        text = "\n".join(t for box in (*texts, late) for t in box)
        rec["reports"] = reports_of(text)[-6:]
        rec["result"] = "/".join(sorted(c.result)) if c.result else None
        if rec["status"] == "ok" and c.result == {'CANCELLED'}:
            rec["status"] = "refused" if rec["reports"] else "silent"
        if error:
            rec["error"] = error[-1500:]
        if "Traceback (most recent call last)" in text and rec["status"] != "exception":
            self.fail(rec, "caught-traceback", text[text.rindex("Traceback (most recent call last)"):][:3000].split("\n\n")[0])
        if rec["status"] == "exception":
            self.fail(rec, "exception", rec.get("traceback") or error)
        if s.kind == "open" and rec["status"] in ("ok", "silent") and not rec["reports"] and \
                not any(o.as_pointer() not in before for o in bpy.data.objects):
            self.fail(rec, "open-silent", f"{name} returned {rec['result']}, loaded nothing and said nothing")
        self.empty_export(rec, c.result, text)
        half = [o.name for o in bpy.data.objects if o.as_pointer() not in before and o.get("cgml3_feature")]
        if half and rec["status"] in ("refused", "exception") and name.startswith("open."):
            self.fail(rec, "half-import", f"{name} failed, yet {len(half)} city objects of it stay in the scene, "
                                          f"e.g. {half[:3]}")
        rec.update(self.counts())
        ms, raised = self.draw_panels()
        rec["panels_ms"], rec["redraw_ms"] = ms, self.redraw_ms()
        if self.slowest:
            rec["slowest_panels_ms"] = self.slowest
        for e in dict.fromkeys(self.panel_errors + raised):
            self.fail(rec, "panel", e)
        for kind, e in self.breaks:
            self.fail(rec, kind, e)
        if c.scenario == "chaos" and small(c):
            self.probe(rec)
        if c.detail:
            rec["detail"] = c.detail
        self.doc["steps"].append(rec)
        self.write()

    def classify(self, rec, exc):
        text = str(exc)
        if isinstance(exc, RuntimeError) and text.startswith(("Error", "Operator")) or ".poll()" in text:
            if "Traceback (most recent call last)" in text:
                rec["status"], rec["traceback"] = "exception", text
            else:
                rec["status"] = "poll" if ".poll()" in text else "refused"
            return
        frames = traceback.extract_tb(exc.__traceback__)
        ours = os.path.basename(frames[-1].filename) == os.path.basename(__file__) and not isinstance(exc, AssertionError)
        rec["status"], rec["traceback"] = "harness" if ours else "exception", "".join(traceback.format_exception(exc))

    def probe(self, rec):
        """Chaos invariant: the scene still exports, or the export refuses with a message."""
        json_ = rec["i"] % 2 == 0
        t0 = time.perf_counter()
        with captured() as box:
            try:
                with bpy.context.temp_override(**place()), export_props(self.c, xsd_validate=False):
                    if json_:
                        res = bpy.ops.cgml3.export_cityjson_file(filepath=self.c.out("probe.city.json"))
                    else:
                        res = bpy.ops.cgml3.export_gml_file(filepath=self.c.out("probe.gml"))
                said = ""
            except RuntimeError as exc:
                res, said = {'CANCELLED'}, str(exc)
        text = "\n".join((*box, said))
        rec["probe"] = {"format": "cityjson" if json_ else "citygml", "seconds": round(time.perf_counter() - t0, 3),
                        "result": "/".join(sorted(res)), "said": (reports_of(text) or [said])[-1][:300]}
        if "Traceback (most recent call last)" in text:
            self.fail(rec, "export-probe", text[text.rindex("Traceback (most recent call last)"):].split("\n\n")[0])
        elif res == {'CANCELLED'} and not rec["probe"]["said"]:
            self.fail(rec, "export-probe", "export cancelled without a message")
        self.empty_export(rec, res, text)

    def empty_export(self, rec, result, text):
        if result == {'FINISHED'} and re.search(r"^\w+: 0 feature\(s\) written", text, re.M):
            self.fail(rec, "empty-export", "export finished with 0 features written: a file without buildings")

    # everything
    def main(self):
        for name in self.names:
            c = self.c
            c.scenario = name if isinstance(name, str) else "steps"
            self.rng = random.Random(f"{self.seed}")
            yield from self.run_step("reset", {})
            for step_name, args in (SCENARIOS[name](c) if isinstance(name, str) else [name]):
                yield from self.run_step(step_name, args)
            c.n_scene += 1

    def finish(self, state):
        faulthandler.cancel_dump_traceback_later()
        self.stacks.close()
        self.doc["state"], self.doc["started"] = state, None if state == "finished" else self.doc["started"]
        self.doc["seconds"] = round(time.perf_counter() - self.t0, 1)
        self.write()
        restore_logs()


_RUN = None
_LOGS = {}


def divert_logs(folder):
    """The add-on's error journal, incident log and review queue go to ``folder`` while a run lasts."""
    ej, key = addon("shared.error_journal"), "CITY_MODELER_INCIDENTS"
    _LOGS.update(module=ej, path=ej.journal_path, env=os.environ.get(key))
    ej.journal_path = lambda: os.path.join(folder, "error_journal.jsonl")
    os.environ[key] = os.path.join(folder, "incidents.jsonl")


def restore_logs():
    if _LOGS:
        _LOGS["module"].journal_path = _LOGS["path"]
        if _LOGS["env"] is None:
            os.environ.pop("CITY_MODELER_INCIDENTS", None)
        else:
            os.environ["CITY_MODELER_INCIDENTS"] = _LOGS["env"]
        _LOGS.clear()


def _prepare(names, out_json, seed, steps, network):
    global _RUN
    if _RUN is not None and _RUN.doc["state"] == "running":
        raise RuntimeError("a run is already going: status(), stop()")
    if addon_name() is None:
        raise RuntimeError("City Modeler is not enabled")
    names = list(SCENARIOS) if names in ("all", ["all"]) else [names] if isinstance(names, str) else list(names)
    if names and not isinstance(names[0], str) and names[0][0] in STEPS:   # explicit steps: one scenario of them
        SCENARIOS["replay"] = lambda c, steps_=names: iter([(n, a) for n, a in steps_])
        names = ["replay"]
    unknown = [n for n in names if n not in SCENARIOS]
    if unknown:
        raise ValueError(f"unknown scenario {unknown}; there are {list(SCENARIOS)}")
    os.makedirs(os.path.dirname(os.path.abspath(out_json)), exist_ok=True)
    _RUN = Run(names, out_json, seed, steps, network)
    divert_logs(_RUN.files)
    return _RUN


def _tick():
    try:
        return next(_RUN.gen)
    except StopIteration:
        _RUN.finish("finished")
    except Exception:  # noqa: BLE001 - the harness itself failed: say so in the file
        _RUN.doc["harness_error"] = traceback.format_exc()
        _RUN.finish("harness error")
    return None


def _beat():
    if _RUN is None or _RUN.doc["state"] != "running":
        return None
    _RUN.beat()
    return BEAT_S


def start(names, out_json, seed=1, steps=60, network=False):
    """Interactive: run ``names`` (scenario names, "all", or explicit [step, args] pairs) one step per timer tick."""
    run = _prepare(names, out_json, seed, steps, network)
    bpy.app.timers.register(_tick, first_interval=0.2, persistent=True)
    bpy.app.timers.register(_beat, first_interval=BEAT_S, persistent=True)
    return {"started": run.names, "out": run.out}


def status():
    if _RUN is None:
        return {"state": "idle"}
    d = _RUN.doc
    return {"state": d["state"], "now": d["started"], "done": len(d["steps"]), "seconds": round(time.perf_counter() - _RUN.t0, 1),
            "failures": [f["signature"] for f in d["failures"]], "harness_error": d.get("harness_error"), "out": _RUN.out}


def stop():
    """End the run after the current step."""
    if _RUN is not None and _RUN.doc["state"] == "running":
        if bpy.app.timers.is_registered(_tick):
            bpy.app.timers.unregister(_tick)
        _RUN.gen.close()
        _RUN.finish("stopped")
    return status()


def self_check():
    """The sorting of failures, without Blender's help."""
    trace = 'Python: Traceback (most recent call last):\n  File "C:\\x\\op.py", line 7, in execute\nKeyError: \'ID_0a1b2c3d4e5f\'\nLocation: y.py:3'
    assert signature("exception", trace) == "exception | op.py:7 execute | KeyError: '#'"
    assert reports_of("noise\nWarning: a b\nError: c\n") == ["a b", "c"]
    for exc, want in ((RuntimeError("Error: no\n"), "refused"), (RuntimeError("Error: " + trace), "exception"),
                      (RuntimeError("Operator bpy.ops.a.b.poll() failed, x"), "poll")):
        rec = {}
        Run.classify(None, rec, exc)
        assert rec["status"] == want, (want, rec)


def main(argv):
    import argparse
    self_check()
    ap = argparse.ArgumentParser()
    ap.add_argument("name", help="scenario, all, or a JSON file with [[step, args], ...]")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--steps", type=int, default=60)
    ap.add_argument("--network", action="store_true")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    ui = ui_dump()
    ui.enable()
    made = random.Random(f"ids {a.seed}")   # same seed, same gml:ids and object names
    uuid.uuid4 = lambda: uuid.UUID(int=made.getrandbits(128), version=4)
    names = a.name
    if names.endswith(".json"):
        with open(names, encoding="utf-8") as f:
            names = json.load(f)
    run = _prepare(names, a.out, a.seed, a.steps, a.network)
    while _tick() is not None:   # blender -b: every job ended inside its operator
        pass
    n = {}
    for r in run.doc["steps"]:
        n[r["status"]] = n.get(r["status"], 0) + 1
    print(f"SCENARIO {a.name} seed {a.seed}: {run.doc['state']} {n}, {len(run.doc['failures'])} different failure(s)")
    for f in run.doc["failures"]:
        print(f"  {f['count']}x {f['signature']}  (first: step {f['i']} {f['step']} {f['args']})")
    print(run.doc.get("harness_error", ""))
    if run.doc["state"] != "finished" or n.get("harness"):
        sys.exit(3)


if __name__ == "__main__":
    main(sys.argv[sys.argv.index("--") + 1:])
