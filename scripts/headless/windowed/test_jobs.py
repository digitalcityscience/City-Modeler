# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
"""The job runner (common/background_job.py) in a window: the pure part is in scripts/tests/unit/test_background_job.py."""
import glob
import os
import sys
import tempfile
import threading
import time

import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import addon, check, event, key, main, view, windows  # noqa: E402

bj = addon("common.background_job")
MARKS, ROLLED, NOTES = [], [], []
S_GML = os.path.join(os.environ["CITY_MODELER_PERF_DATA"], "S.gml")


def make(i):
    me = bpy.data.meshes.new(f"J{i}")
    me.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
    ob = bpy.data.objects.new(f"J{i}", me)
    ob.location.x = i
    bpy.context.scene.collection.objects.link(ob)
    return ob


def made():
    return sum(o.name.startswith("J") for o in bpy.data.objects)


def build(n, fail_at=-1, thread="", wait=0.0):
    def steps(job):
        mine = []
        job.temp_dir()
        try:
            if thread == "error":
                yield bj.in_thread(lambda: 1 / 0)
            if thread:
                yield bj.in_thread(time.sleep, wait, free=thread == "free")
            for i in range(n):
                if i == fail_at:
                    raise ValueError("bad step")
                mine.append(make(i))
                time.sleep(0.003)
                yield bj.progress(i + 1, n, "things")
            job.result('INFO', f"made {n}")
        except BaseException:
            ROLLED.append("Cube" in bpy.data.objects)   # the old file's data must still be there
            bpy.data.batch_remove(mine)
            raise
    return steps


class TEST_OT_build(bj.JobOperator, bpy.types.Operator):
    bl_idname = "test.build"
    bl_label = "Build"
    n: bpy.props.IntProperty(default=60)
    fail_at: bpy.props.IntProperty(default=-1)
    thread: bpy.props.StringProperty()
    wait: bpy.props.FloatProperty()
    ask: bpy.props.BoolProperty()

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self) if self.ask else self.execute(context)

    def build_job(self, context):
        return bj.Job(f"Building {self.n}", build(self.n, self.fail_at, self.thread, self.wait))


class TEST_OT_mark(bpy.types.Operator):
    bl_idname = "test.mark"
    bl_label = "Mark"

    def execute(self, context):
        MARKS.append(1)
        return {'FINISHED'}


def press(**kw):
    with view():
        return bpy.ops.test.build('INVOKE_DEFAULT', **kw)


def undo(redo=False):
    with view():
        (bpy.ops.ed.redo if redo else bpy.ops.ed.undo)()


def new_file():
    with view():
        bpy.ops.wm.read_homefile()


def base():
    bpy.data.batch_remove([o for o in bpy.data.objects if o.name.startswith("J")])
    for seen in (ROLLED, NOTES, MARKS):
        seen.clear()
    with view():
        bpy.ops.ed.undo_push(message="base")


def wait():
    end = time.perf_counter() + 60
    while bj.running() is not None:
        assert time.perf_counter() < end, f"still running: {bj.status_text()}"
        yield 0.03
    yield 0.1


def until(n):
    end = time.perf_counter() + 60
    while bj.running() is not None and bj.running().progress.done < n:
        assert time.perf_counter() < end, f"stuck: {bj.status_text()}"
        yield 0.02


def idle(label):
    """Nothing is left of a job: runner, thread, temp folder, busy state, thread switch time."""
    left = [t.name for t in threading.enumerate() if t.name == "city-modeler-job"]
    folders = glob.glob(os.path.join(tempfile.gettempdir(), "cgml_job_*"))
    text = [bj.status_text(), bj.refusal()]
    ok = (bj.running() is None and bj.JobRunner.live is None and not left and not folders and not any(text)
          and sys.getswitchinterval() > 0.004)
    check(f"{label}: nothing left running", ok, "" if ok else f"{left} {folders} {text} {sys.getswitchinterval()}")


def basics():
    yield from key('F19')
    check("control: the hotkey works without a job", len(MARKS) == 1)
    base()
    res = press()
    check("INVOKE returns at once", made() == 0 and res == {'FINISHED'} and bj.running() is not None, res)
    yield 0.25
    done, total, _ = bj.running().progress
    check("progress", 0 < done < total == 60 and bj.status_text() == f"Building 60: {done} of 60 things · Esc cancels",
          bj.status_text())
    with view():
        check("a second start is refused politely", not bpy.ops.test.build.poll()
              and bj.refusal() == "Building 60 is running: wait for it or press Esc", bj.refusal())
    api = addon("shared.agent_api")
    res = api.validate()
    check("agent API: BUSY", res["error_code"] == "BUSY" and "Building 60" in res["message"], res["message"])
    check("agent API: reads are answered", api.errors()["ok"])
    yield from wait()
    state = [made()]
    undo()
    state.append(made())
    undo(redo=True)
    state.append(made())
    check("one undo step, and redo", state == [60, 0, 60], state)
    check("the result is said once", NOTES == [('INFO', "made 60")], NOTES)
    idle("finished")

    base()
    with view():
        res = bpy.ops.test.build(n=20)
    check("EXEC waits for the result", made() == 20 and res == {'FINISHED'}, res)
    undo()
    check("EXEC: one undo step", made() == 0, made())
    base()
    press(ask=True, n=20)
    yield 0.4
    yield from key('RET')
    yield from wait()
    check("after a dialog", made() == 20, made())


def queue():
    base()
    for n in (30, 31):
        bj.start(bj.Job(f"Job {n}", build(n)))
    check("the second waits", bj.running().title == "Job 30" and len(bj._queue) >= 1)
    yield from wait()
    check("both ran, in order", NOTES == [('INFO', "made 30"), ('INFO', "made 31")] and made() == 61, NOTES)
    idle("queue")


def cancel_and_errors():
    base()
    press(n=600)
    yield 0.3
    had = made()
    yield from key('ESC')
    yield from wait()
    check("Esc rolls back", had > 0 and made() == 0 and ROLLED == [True], f"{had} -> {made()}")
    check("Esc: the text", NOTES == [('WARNING', "Cancelled: Building 600. Nothing was changed.")], NOTES)
    idle("cancelled")
    base()
    press(fail_at=5)
    yield from wait()
    check("an error in a step", made() == 0 and len(NOTES) == 1 and NOTES[0][0] == 'ERROR'
          and NOTES[0][1].startswith("Building 60 failed: unexpected error. Details: Text Editor > city_modeler_error"),
          NOTES)
    idle("failed step")
    base()
    press(thread="error")
    yield from wait()
    check("an error in a thread", made() == 0 and NOTES and "unexpected error" in NOTES[0][1]
          and any("division by zero" in t.as_string() for t in bpy.data.texts), NOTES)
    idle("failed thread")


def input_filter():
    base()
    press(n=3000)
    yield 0.3
    for k, mods in (('F19', {}), ('Z', {"ctrl": True}), ('DEL', {}), ('TAB', {})):
        yield from key(k, **mods)
    cube = bpy.data.objects.get("Cube")
    check("scene phase: hotkeys swallowed", not MARKS and cube is not None and cube.mode == 'OBJECT'
          and bj.running() is not None)
    space = next(a for a in windows()[0].screen.areas if a.type == 'VIEW_3D').spaces[0].region_3d
    before, done = tuple(space.view_rotation), bj.running().progress.done
    event('MIDDLEMOUSE')
    for i in range(6):
        event('MOUSEMOVE', 'NOTHING', dx=15 * i, dy=8 * i)
        yield 0.04
    event('MIDDLEMOUSE', 'RELEASE', dx=75, dy=40)
    yield 0.1
    check("scene phase: the view turns, the job goes on",
          tuple(space.view_rotation) != before and bj.running().progress.done > done)
    with bpy.context.temp_override(window=windows()[0]):
        bpy.ops.wm.window_new()
    yield 0.5
    second = windows()[-1]
    yield from key('F19', second)
    check("second window guarded", not MARKS and bj.running() is not None)
    yield from key('ESC', second)
    yield from wait()
    check("Esc in the second window", made() == 0 and NOTES and NOTES[0][1].startswith("Cancelled"), NOTES)
    yield from key('F19', second)
    check("second window free again", len(MARKS) == 1, len(MARKS))
    with bpy.context.temp_override(window=second):
        bpy.ops.wm.window_close()
    yield 0.2

    base()
    press(n=5, thread="free", wait=1.0)
    yield 0.2
    check("free wait: the text", bj.status_text() == "Building 5 · you can work · Esc cancels", bj.status_text())
    yield from key('F19')
    check("free wait lets input through", len(MARKS) == 1 and bj.running() is not None)
    yield from wait()
    check("... and goes on afterwards", made() == 5, made())
    base()
    press(n=5, thread="held", wait=0.8)
    yield 0.2
    yield from key('F19')
    check("a wait that is not free swallows it", not MARKS)
    yield from wait()
    idle("waits")


def ends():
    base()
    press(n=3000)
    yield 0.3
    new_file()
    check("File > New: rolled back before the old data went", ROLLED == [True] and not NOTES, f"{ROLLED} {NOTES}")
    idle("File > New")
    yield 0.3
    check("no step after it", made() == 0)
    base()
    press(n=20)
    yield from wait()
    check("a job in the new file", made() == 20, made())

    path = os.path.join(tempfile.gettempdir(), "saved.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path)
    base()
    press(n=5, thread="free", wait=0.5)
    yield 0.2
    with view():
        bpy.ops.wm.open_mainfile(filepath=path)
    idle("File > Open in a free wait")
    yield 0.6
    check("the thread's end changes nothing in the opened file", made() == 20, made())

    base()
    press(n=3000)
    yield 0.3
    bj.unregister()
    idle("unregister")
    yield 0.3
    check("unregister: no step after it", made() == 0, made())
    bj.register()
    base()
    press(n=20)
    yield from wait()
    check("registered again", made() == 20, made())


def tiles():
    """3D Tiles loads had their own timer: opening a file during one left "Another load is running" for good."""
    import numpy as np
    pipeline, fmt, t3 = addon("shared.tiles3d.pipeline"), addon("shared.tiles3d.fmt"), addon("ops.tiles3d")

    def fake(req, fetcher, **_kw):
        x, y = (req.aoi[0] + req.aoi[2]) / 2, (req.aoi[1] + req.aoi[3]) / 2
        corners = np.array([[x, y, 0], [x + 9, y, 0], [x, y + 9, 0], [x, y, 9]], float)
        faces = np.array([[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]])
        return pipeline.LoadResult([pipeline.Building(f"b{i}", True, corners + [i, 0, 0], faces, np.zeros(4, int), None, {},
                                                      "https://example.org/t.glb", [], 0) for i in range(800)],
                                   (x, y, 0.0), {}, fmt.Notes(), "test")
    real, pipeline.run = pipeline.run, fake
    try:
        for how in ("Esc", "File > New", ""):
            new_file()
            p = t3.props(bpy.context)
            p.aoi_mode, p.lon, p.lat = 'COORDINATE', 9.99, 53.55
            NOTES.clear()
            with view():
                res = bpy.ops.cgml3.tiles3d_load('INVOKE_DEFAULT')
            check("3D Tiles: returns at once", res == {'FINISHED'} and bj.running() is not None, res)
            yield from until(20)
            if how == "Esc":
                yield from key('ESC')
            elif how:
                new_file()
            yield from wait()
            n = sum(bool(o.get("tiles3d_source_id")) for o in bpy.data.objects)
            check(f"3D Tiles, {how or 'to the end'}", n == (0 if how else 800), f"{n} {NOTES}")
            idle(f"3D Tiles, {how or 'to the end'}")
            with view():
                check("3D Tiles: the next load may start", bpy.ops.cgml3.tiles3d_load.poll())
    finally:
        pipeline.run = real


def database():
    """The same for a load from 3DCityDB, with a file instead of citydb-tool's export: no server is asked."""
    bc, cli = addon("ops.browse_citydb"), addon("ops.citydb_cli")
    row_type = addon("citydb.catalog").CatalogRow
    index = addon("shared.browse.gml_index").index_file(S_GML)
    ids = [e.gml_id for e in index.entries[:60]]
    part = addon("shared.browse.fragment").build_fragment(index, range(len(ids)), origin=(0.0, 0.0, 0.0)).data
    rows = [row_type(i + 1, gid, "Building", (564800.0 + i, 5934200.0, 0.0, 564810.0 + i, 5934210.0, 9.0), ("lod2Solid",))
            for i, gid in enumerate(ids)]

    def export(self, out, **_kw):
        with open(out, "wb") as fh:
            fh.write(part)
        return True, f"{len(ids)} features exported"
    real, cli.CityDBTool.export_db_to_citygml = cli.CityDBTool.export_db_to_citygml, export
    try:
        for how in ("Esc", "File > Open", ""):
            new_file()
            sc = bpy.context.scene.cgml3
            sc.db_profile, sc.db_host, sc.db_port, sc.db_name = "test", "127.0.0.1", "1", "none"
            sc.db_user, sc.db_schema, sc.db_target_srid = "nobody", "citydb", 25832
            session = bc._session_for_scene(bpy.context)
            bc._apply_origin(bpy.context, session, (564800.0, 5934200.0, 0.0), "EPSG:25832")
            bc.replace_rows(session, [], rows)
            NOTES.clear()
            objects = len(bpy.data.objects)
            bj.start(bc.load_job(bpy.context, session, range(1, len(ids) + 1)))
            yield from until(10)
            if how == "Esc":
                yield from key('ESC')
            elif how:
                with view():
                    bpy.ops.wm.open_mainfile(filepath=os.path.join(tempfile.gettempdir(), "saved.blend"))
            yield from wait()
            n = sum(o.get("cgml3_source_kind") == "citydb" and o.parent is None for o in bpy.data.objects)
            check(f"3DCityDB load, {how or 'to the end'}", n == (0 if how else len(ids))
                  and (how != "Esc" or len(bpy.data.objects) == objects), f"{n} {objects} -> {len(bpy.data.objects)} {NOTES}")
            idle(f"3DCityDB load, {how or 'to the end'}")
            with view():
                check("3DCityDB: the next load may start", bpy.ops.cgml3.db_browse_load.poll())
    finally:
        cli.CityDBTool.export_db_to_citygml = real


def preview():
    """Picking from a file: the button returns, Esc closes the preview again."""
    bg = addon("ops.browse_gml")
    os.environ["CGML3_INDEX_CACHE_DIR"] = tempfile.mkdtemp()
    for cancel in (True, False):
        new_file()
        NOTES.clear()
        with view():
            res = bpy.ops.cgml3.browse_gml_file('INVOKE_DEFAULT', filepath=S_GML)
        check("preview: returns at once", res == {'FINISHED'} and bj.running() is not None, res)
        if cancel:
            bj.cancel_current()
        yield from wait()
        s = bg.active_session(bpy.context)
        check(f"preview, {'cancelled' if cancel else 'to the end'}",
              s is None if cancel else s is not None and s.complete and len(s.entries) == 300, NOTES)
        idle("preview")


def test():
    for cls in (TEST_OT_build, TEST_OT_mark):
        bpy.utils.register_class(cls)
    keys = bpy.context.window_manager.keyconfigs.addon.keymaps.new("Window", space_type='EMPTY')
    keys.keymap_items.new("test.mark", 'F19', 'PRESS')
    bj.notify = lambda level, text: NOTES.append((level, text))
    for part in (basics, queue, cancel_and_errors, input_filter, ends, tiles, database, preview):
        print(f"--- {part.__name__}", flush=True)
        yield from part()
    base()
    press(n=3000)   # quit with a job running: run_windowed.sh looks for its folder
    yield 0.3


main(test)
