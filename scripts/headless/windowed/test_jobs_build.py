# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
"""Loads as background jobs: the scene a script gets, one undo step, nothing left after Esc, and how long the window
stands still. Prints the times (``TIME``) with the 300 buildings of S.gml."""
import os
import sys
import tempfile
import time

import bpy

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..")]
from harness import addon, check, key, main, view  # noqa: E402
import scene_dump as sd  # noqa: E402

bj = addon("common.background_job")
NOTES, DRAWS = [], []
SLICE_S, COMMIT_S, FACTOR = 0.15, 2.0, 1.7   # the acceptance list
TMP = tempfile.mkdtemp()


def drawn():
    job = bj.running()
    DRAWS.append((time.perf_counter(), None if job is None else job.last))


def beat():
    """Ask for a frame all the time: the runner itself asks for none while a thread works and the text stays, so only
    then is a long time without a frame a window that stands still."""
    if bj.running() is not None:
        bj.tag_redraw_all()
    return 0.02


def new_file(world=True):
    with view():
        sd.new_scene(world)
    with view():   # read_homefile made a new window
        sd.cube("Mine")
        bpy.ops.ed.undo_push(message="base")
    NOTES.clear()


def wait():
    end = time.perf_counter() + 300
    while bj.running() is not None:
        assert time.perf_counter() < end, f"still running: {bj.status_text()}"
        yield 0.03
    yield 0.3


def gaps(t0, t1):
    """Longest time between two frames of the 3D view: ``(while Esc works, after the last step was announced)``."""
    out = {False: 0.0, True: 0.0}
    before, last = t0, False
    for t, state in [d for d in DRAWS if t0 <= d[0] <= t1] + [(t1, None)]:
        last = last if state is None else state
        out[last] = max(out[last], t - before)
        before = t
    return out[False], out[True]


def names():
    return sorted(o.name for o in bpy.data.objects)


def undo(redo=False):
    with view():
        (bpy.ops.ed.redo if redo else bpy.ops.ed.undo)()


def same(a, b):
    """The kinds of data that differ."""
    return [f"{k}: {t}"[:300] for k in a for t in sd._diff(a[k], b.get(k))][:4]


def one(label, prepare, op, kw, esc=True):
    """``op`` once like a script and once like a button, then the button with Esc in the middle."""
    prepare()
    with view():
        t0 = time.perf_counter()
        op(**kw)
        sync = time.perf_counter() - t0
    yield 0.5
    wanted = sd.dump()

    prepare()
    yield 0.5
    before = names()
    NOTES.clear()
    with view():
        t0 = time.perf_counter()
        res = op('INVOKE_DEFAULT', **kw)
    check(f"{label}: returns at once", res == {'FINISHED'} and time.perf_counter() - t0 < 0.5 and bj.running() is not None)
    job, seen = bj.running(), set()
    while bj.running() is not None:
        seen.add(bj.status_text())
        yield 0.02
    t1 = t0 + job.stats["seconds"]
    yield 0.5
    check(f"{label}: the same scene as a script gets", not same(wanted, sd.dump()), same(wanted, sd.dump()))
    counts = [t for t in seen if " of " in t]
    check(f"{label}: progress", len(counts) > 3 or len(before) > 100, sorted(seen)[:3])
    check(f"{label}: one result", len(NOTES) == 1 and NOTES[0][0] in {'INFO', 'WARNING'}, NOTES)
    free, last = gaps(t0, t1)
    print(f"TIME {label}: script {sync:.2f} s, background {t1 - t0:.2f} s ({(t1 - t0) / sync:.2f}x), longest without a frame "
          f"{free * 1000:.0f} ms, last step {last * 1000:.0f} ms, ticks {job.stats}", flush=True)
    slow = os.environ.get("CITY_MODELER_NO_TIMES")   # a busy machine: only print
    check(f"{label}: the window stays alive", slow or free <= SLICE_S, f"{free * 1000:.0f} ms")
    check(f"{label}: the last step", slow or last <= COMMIT_S, f"{last:.2f} s")
    check(f"{label}: time", slow or t1 - t0 <= FACTOR * sync, f"{(t1 - t0) / sync:.2f}x")
    after = names()
    undo()
    undone = names()
    undo(redo=True)
    check(f"{label}: one undo step, and redo", undone == before and names() == after,
          f"{len(before)} {len(after)} {len(undone)} {len(names())}")

    if not esc:
        return
    prepare()
    yield 0.5
    nothing = sd.dump()
    with view():
        op('INVOKE_DEFAULT', **kw)
    end = time.perf_counter() + 120
    while bj.running().progress.done < 100:
        assert time.perf_counter() < end and bj.running() is not None, bj.status_text()
        yield 0.02
    made = len(bpy.data.objects) - len(nothing["objects"])
    yield from key('ESC')
    yield from wait()
    check(f"{label}: Esc leaves everything as it was", made > 100 and not same(nothing, sd.dump()),
          f"{made} {same(nothing, sd.dump())}")
    check(f"{label}: Esc, the text", "Cancelled: " in NOTES[-1][1] and "Nothing was changed" in NOTES[-1][1], NOTES)


def test():
    bj.notify = lambda level, text: NOTES.append((level, text))
    os.environ["CGML3_INDEX_CACHE_DIR"] = os.path.join(TMP, "index")
    bpy.types.SpaceView3D.draw_handler_add(drawn, (), 'WINDOW', 'POST_PIXEL')
    bpy.app.timers.register(beat, persistent=True)
    with view():
        cj = sd.city_json(300, TMP)
    bg = addon("ops.browse_gml")
    bg.load_limit = lambda *_a: 1000
    ops = bpy.ops.cgml3

    yield from one("Open CityGML", new_file, ops.import_gml_file, {"filepath": sd.S_GML, "load_mode": 'ALL'})
    yield from one("Open CityJSON", lambda: new_file(world=False), ops.import_gml_file, {"filepath": cj, "load_mode": 'ALL'})

    def picked():
        new_file()
        with view():
            ops.browse_gml_file(filepath=sd.S_GML)
            ops.browse_select(action='ALL')
            bpy.ops.ed.undo_push(message="base")
    yield from one("Load picked", picked, ops.browse_load, {"mode": 'HIGHEST'})

    # S key and unload
    picked()
    with view():
        ops.browse_select(action='SET', indices="0,1,2")
        bg.run_show()
    check("the S key loads in the background", bj.running() is not None)
    yield from wait()
    s = bg.active_session(bpy.context)
    check("three loaded", len(s.loaded) == 3, NOTES)
    with view():
        ops.browse_load('INVOKE_DEFAULT', mode='HIGHEST')
    yield 0.05
    yield from key('ESC')
    yield from wait()
    check("replacing loaded buildings is not cancelled", len(s.loaded) == 3 and len(NOTES) == 2, NOTES)
    prepared = len(NOTES)
    with view():
        bj.start(bg.unload_job(1, lambda: f"{bg.unload_features(s, [0])} objects removed"))
    yield from wait()
    check("unload as a job", len(s.loaded) == 2 and "objects removed" in NOTES[-1][1] and len(NOTES) == prepared + 1, NOTES)
    undo()
    bg._refresh_loaded(s)   # the session does not notice an undo by itself
    check("... is one undo step", len([o for o in bpy.data.objects if o.get("cgml3_feature") == "Building"]) == 3, names()[:5])
    with view():
        ops.browse_unload(all=True)
    check("a script unloads at once", not s.loaded and names() == ["CityGML Index: S", "Mine"], names()[:5])


main(test)
