"""The part of the job runner that needs no Blender: generator protocol, budget, queue, threads, cancel, results.

``common/background_job.py`` is loaded with a stand-in ``bpy``; the modal operator is tested in
``scripts/headless/windowed/``."""
import importlib.util
import os
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

SOURCE = Path(__file__).resolve().parents[3] / "common" / "background_job.py"


@pytest.fixture
def bj(monkeypatch):
    bpy = ModuleType("bpy")
    scene = SimpleNamespace(session_uid=7, objects=[], view_layers=["layer"])
    pushed = []
    bpy.pushed = pushed
    bpy.types = SimpleNamespace(Operator=object)
    bpy.app = SimpleNamespace(background=True, handlers=SimpleNamespace(persistent=lambda f: f))
    bpy.context = SimpleNamespace(scene=scene, mode='OBJECT', view_layer=SimpleNamespace(update=lambda: None),
                                  temp_override=lambda **kw: shown(bpy.context, **kw))
    bpy.data = SimpleNamespace(scenes=[scene])
    bpy.ops = SimpleNamespace(ed=SimpleNamespace(undo_push=lambda message: pushed.append(message)))
    monkeypatch.setitem(sys.modules, "bpy", bpy)
    helpers = ModuleType("cm.shared.export_helpers")
    helpers.log_text_to_blender = lambda prefix, text: bpy.logs.append(text) or f"{prefix}_1.log"
    bpy.logs = []
    for name in ("cm", "cm.common", "cm.shared"):
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
        sys.modules[name].__path__ = []
    monkeypatch.setitem(sys.modules, helpers.__name__, helpers)
    spec = importlib.util.spec_from_file_location("cm.common.background_job", SOURCE)
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, mod)
    spec.loader.exec_module(mod)
    return mod


@contextmanager
def shown(context, scene, view_layer):
    before, context.scene = context.scene, scene
    yield
    context.scene = before


def drive(job, limit=10.0):
    """Tick like the modal operator does; the ticks it took."""
    t0, n = time.perf_counter(), 1
    while not job.tick(0.0):
        assert time.perf_counter() - t0 < limit, "the job does not end"
        time.sleep(0.001)
        n += 1
    return n


def counting(bj, log, n=5):
    def steps(job):
        try:
            for i in range(n):
                log.append(i)
                yield bj.progress(i + 1, n, "buildings")
            job.result('INFO', f"{n} done")
        except BaseException:
            log.append("rolled back")
            raise
        finally:
            log.append("closed")
    return steps


@pytest.mark.parametrize("drive_it", ["run", "tick"])
def test_both_drivers_do_the_same(bj, drive_it):
    log = []
    job = bj.Job("Opening S.gml", counting(bj, log))
    assert bj.run(job) is job if drive_it == "run" else drive(job) == 6
    assert log == [0, 1, 2, 3, 4, "closed"]
    assert (job.state, job.level, job.message) == ("done", 'INFO', "5 done")
    assert sys.modules["bpy"].pushed == ["Opening S.gml"]


def test_a_tick_stops_at_its_budget(bj):
    def steps(job):
        for i in range(30):
            time.sleep(0.004)
            yield bj.progress(i, 30)
    job = bj.Job("Slow", steps)
    assert not job.tick(0.02)
    assert 3 <= job.progress.done <= 8
    drive(job)
    assert job.stats["ticks"] > 1 and 0.004 <= job.stats["max_tick_s"] < 0.1


def test_cancel_closes_the_generator_and_pushes_no_undo_step(bj):
    log = []
    job = bj.Job("Opening S.gml", counting(bj, log))
    job.tick(0.0)
    job.cancel()
    assert job.tick(0.0) and job.state == "cancelled"
    assert log == [0, "rolled back", "closed"]
    assert job.message == "Cancelled: Opening S.gml. Nothing was changed."
    assert not sys.modules["bpy"].pushed


def test_what_a_cancelled_job_leaves_is_one_undo_step(bj):
    def steps(job):
        job.changed = True
        yield bj.progress(1, 2)
        yield bj.progress(2, 2)
    job = bj.Job("Repairing", steps)
    job.tick(0.0)
    job.cancel()
    job.tick(0.0)
    assert job.message == "Cancelled: Repairing. What was finished stays; Ctrl+Z removes it."
    assert sys.modules["bpy"].pushed == ["Repairing"]


def test_a_job_cancelled_before_its_first_step_does_nothing(bj):
    log = []
    job = bj.Job("Opening", counting(bj, log))
    job.cancel()
    assert job.tick() and job.state == "cancelled" and not log


def test_the_last_step_ends_the_tick_and_cannot_be_cancelled(bj):
    def steps(job):
        yield bj.last_step("adding to the scene")
        yield bj.progress(1, 1)
    job = bj.Job("Opening S.gml", steps)
    bj._current = job
    assert not job.tick(60.0) and job.last          # the window gets the time to show it
    assert bj.status_text() == "Opening S.gml: adding to the scene · cannot be cancelled"
    job.cancel()
    assert job.tick(60.0) and job.state == "done"


def test_an_error_in_a_step(bj, capsys):
    def steps(job):
        yield bj.progress(1, 3)
        raise ValueError("bad ring.")
    job = bj.Job("Opening S.gml", steps)
    drive(job)
    assert job.state == "failed" and job.message == ("Opening S.gml failed: unexpected error. Details: Text Editor > "
                                                       "city_modeler_error_1.log. Nothing was changed.")
    assert "Traceback" in capsys.readouterr().err and "bad ring" in sys.modules["bpy"].logs[0]
    with pytest.raises(ValueError):
        bj.run(bj.Job("Opening S.gml", steps))
    assert bj.running() is None                     # the next one can run


def test_an_expected_failure_has_no_traceback(bj, capsys):
    def steps(job):
        raise bj.JobFailed("the file is empty")
        yield
    job = bj.Job("Opening S.gml", steps)
    drive(job)
    assert job.message == "Opening S.gml failed: the file is empty. Nothing was changed."
    assert not capsys.readouterr().err


@pytest.mark.parametrize("drive_it", ["run", "tick"])
def test_thread_result_error_and_messages(bj, drive_it):
    got, where = [], []

    def work(job, x):
        where.append(threading.current_thread() is threading.main_thread())
        job.set_progress(1, 2, "tiles")
        for i in range(3):
            job.post(i)
        return x * 2

    def steps(job):
        assert (yield bj.in_thread(work, job, 21, free=True, on_message=got.append)) == 42
        assert got == [0, 1, 2] and job.progress == (1, 2, "tiles") and not job.free
        try:
            yield bj.in_thread(lambda: 1 / 0)
        except ZeroDivisionError:
            got.append("caught")
        yield bj.in_thread(int, "x")
    job = bj.Job("Downloading", steps)
    before = sys.getswitchinterval()
    if drive_it == "run":
        with pytest.raises(ValueError):
            bj.run(job)
    else:
        drive(job)
    assert got == [0, 1, 2, "caught"] and where == [drive_it == "run"]
    assert job.state == "failed" and isinstance(job.error, ValueError)
    assert sys.getswitchinterval() == before


def test_free_wait_words(bj):
    go = threading.Event()

    def steps(job):
        job.set_progress(0, 0, "validating the file")
        yield bj.in_thread(go.wait, 5, free=True)
    job = bj._current = bj.Job("Checking geometry", steps)
    job.tick(0.0)
    assert job.free
    assert bj.status_text() == "Checking geometry: validating the file · you can work · Esc cancels"
    go.set()
    drive(job)
    assert not job.free


def test_cancel_waits_for_a_thread_that_stops(bj):
    ended = []

    def work(job):
        while not job.cancelled():
            time.sleep(0.001)
        ended.append(1)
        raise bj.JobCancelled

    def steps(job):
        try:
            yield bj.in_thread(work, job)
        finally:
            ended.append("closed")
    job = bj.Job("Downloading", steps)
    job.tick(0.0)
    assert not job._thread_runs()   # the window shows it first
    job.tick(0.0)
    job.cancel()
    drive(job)
    assert ended == [1, "closed"] and job.state == "cancelled"


def test_cancel_gives_up_on_a_thread_that_does_not(bj, monkeypatch):
    monkeypatch.setattr(bj, "CANCEL_WAIT_S", 0.05)
    go = threading.Event()
    job = bj.Job("Checking", lambda job: iter_of(bj.in_thread(go.wait, 10)))
    before = sys.getswitchinterval()
    job.tick(0.0)
    t0 = time.perf_counter()
    job.cancel()
    drive(job)
    go.set()
    assert job.state == "cancelled" and time.perf_counter() - t0 < 2 and sys.getswitchinterval() == before


def iter_of(*yields):
    for y in yields:
        yield y


def test_temp_folder_goes_with_the_job(bj):
    seen = []

    def steps(job):
        seen.append(job.temp_dir())
        assert job.temp_dir() == seen[0] and os.path.isdir(seen[0])
        yield bj.progress(1, 1)
    for end in ("done", "cancelled"):
        job = bj.Job("Exporting", steps)
        job.tick(0.0)
        if end == "cancelled":
            job.cancel()
        drive(job)
        assert job.state == end and not os.path.exists(seen.pop())


def test_one_job_at_a_time(bj):
    seen = []

    def inner(job):
        seen.append("inner")
        yield bj.progress(1, 1)

    def steps(job):
        assert bj.refusal() == ""                   # the job's own calls are not a second job
        bj.run(bj.Job("Inner", inner))
        assert bj.running() is job
        yield bj.progress(1, 1)
    bj.run(bj.Job("Outer", steps))
    assert seen == ["inner"] and bj.running() is None
    bj._current = bj.Job("Opening S.gml", steps)
    assert bj.refusal() == "Opening S.gml is running: wait for it or press Esc"
    bj._current.last = True
    assert bj.refusal() == "Opening S.gml is finishing and cannot be cancelled. Please wait."
    with pytest.raises(bj.JobBusy):
        bj.run(bj.Job("Second", inner))


def test_queue_order_and_the_job_that_follows(bj):
    order = []

    def steps(job):
        order.append(job.title)
        yield bj.progress(1, 1)
    a, b, c = (bj.Job(t, steps) for t in "abc")
    a.then = b
    bj._queue.extend([a, c])
    while bj._next():
        job = bj._current
        drive(job)
        bj._ended(job)
    assert order == ["a", "b", "c"] and bj.running() is None
    order.clear()
    a = bj.Job("a", steps)
    a.then = bj.Job("b", steps)
    assert bj.run(a).title == "b" and order == ["a", "b"]


def test_scene_switched_or_removed(bj):
    bpy, seen = sys.modules["bpy"], []

    def steps(job):
        seen.append(bpy.context.scene)
        yield bj.progress(1, 2)
        seen.append(bpy.context.scene)
        assert job.scene() is seen[0]
        yield bj.progress(2, 2)
        job.scene()
    job, mine, other = bj.Job("Loading", steps), bpy.context.scene, SimpleNamespace(session_uid=8)
    job.tick(0.0)
    bpy.context.scene = other
    job.tick(0.0)
    assert seen == [mine, mine] and bpy.context.scene is other     # it works on in its own scene
    bpy.data.scenes.clear()
    drive(job)
    assert job.message == "Loading failed: the scene was removed. Open the file again. Nothing was changed."


def test_an_edit_in_a_free_wait_is_seen(bj):
    bpy = sys.modules["bpy"]

    class City(dict):
        type, parent = 'EMPTY', None

        def __init__(self, uid, props):
            super().__init__(props)
            self.session_uid, self.original, self.matrix_world = uid, self, [(1.0, 0.0)]

    def update(obj):
        return SimpleNamespace(updates=[SimpleNamespace(id=obj, is_updated_geometry=False, is_updated_transform=True)])
    bpy.types.Object = City

    def move(back=False):
        roof = bpy.context.scene.objects[0]
        roof.matrix_world = [(5.0, 0.0)]
        bj._on_depsgraph(None, update(roof))
        if back:
            bj.scene_print(bpy.context.scene)   # a redraw in between
            roof.matrix_world = [(1.0, 0.0)]
            bj._on_depsgraph(None, update(roof))
    edits = {"nothing": lambda: None, "Tab, G and Esc": lambda: bj._on_depsgraph(None, update(bpy.context.scene.objects[0])),
             "moved and back": lambda: move(True), "a camera": lambda: bpy.context.scene.objects.append(City(3, {})),
             "undone, the same": bj._forget_prints, "moved": move, "removed": lambda: bpy.context.scene.objects.pop(),
             "added": lambda: bpy.context.scene.objects.append(City(3, {"gml_id": "c"})),
             "another id": lambda: bpy.context.scene.objects[0].update(gml_id="z")}
    for name, edit in edits.items():
        go, seen = threading.Event(), []
        bpy.context.scene.objects[:] = [City(1, {"gml_id": "a"}), City(2, {"cgml3_feature": "RoofSurface"})]
        bj._prints.clear()

        def steps(job):
            job.watched = True
            yield bj.in_thread(go.wait, 5, free=True)
            seen.append(job.scene_changed())
        job = bj._current = bj.Job("Checking", steps)
        job.tick(0.0)
        edit()
        go.set()
        drive(job)
        assert seen == [name in ("moved", "removed", "added", "another id")], name


def test_cleanup_runs_at_every_end(bj):
    ended = []
    for end in ("done", "cancelled", "never started"):
        job = bj.Job("Checking", counting(bj, []), cleanup=lambda end=end: ended.append(end))
        if end == "never started":
            job.finish("cancelled", push=False)
            continue
        job.tick(0.0)
        if end == "cancelled":
            job.cancel()
        drive(job)
    assert ended == ["done", "cancelled", "never started"]


def test_events_that_only_look(bj):
    def e(type, **mods):
        return SimpleNamespace(type=type, value='PRESS', **{"ctrl": False, "alt": False, "oskey": False, **mods})
    looks = [e('MIDDLEMOUSE'), e('WHEELUPMOUSE'), e('NUMPAD_7'), e('MOUSEMOVE'), e('TIMER')]
    changes = [e('Z', ctrl=True), e('DEL'), e('TAB'), e('LEFTMOUSE'), e('NUMPAD_ENTER'), e('WHEELUPMOUSE', alt=True),
               e('NUMPAD_0', ctrl=True)]
    assert all(bj._filter(x) == {'PASS_THROUGH'} for x in looks + changes)   # no job
    job = bj._current = bj.Job("Opening", counting(bj, []))
    assert all(bj._filter(x) == {'PASS_THROUGH'} for x in looks)
    assert all(bj._filter(x) == {'RUNNING_MODAL'} for x in changes)
    assert bj.status_text() == "Opening is running: wait for it or press Esc"
    bj.running().nudge_until = 0.0
    assert bj._filter(e('LEFT_SHIFT')) == {'RUNNING_MODAL'} and bj.status_text() == "Opening · Esc cancels"
    job.free = True
    assert all(bj._filter(x) == {'PASS_THROUGH'} for x in changes)
    assert bj._filter(e('ESC')) == {'RUNNING_MODAL'} and job.cancelled()
