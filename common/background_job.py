# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
# common/background_job.py
"""The one runner for long operations: the window stays alive, Esc cancels, one undo step at the end.

A job is a generator that runs on the main thread, ``Job(title, steps)`` with ``steps(job)`` returning it. It yields

- ``progress(done, total, text)``: a step ended ("120 of 300 buildings");
- ``result = yield in_thread(fn, *args)``: ``fn`` runs in a worker thread (plain data only, never ``bpy``); with
  ``free=True`` the user may work normally meanwhile, so hold no ``bpy`` reference across it;
- ``last_step(text)``: what follows cannot be cancelled.

``run(job)`` drives it to the end inside the call (scripts, agents, tests, ``blender -b``), ``start(job)`` from a modal
timer operator. Same generator, same result. A cancelled or failed job is closed: roll back in the generator's
``except BaseException`` / ``finally``. The rules for job authors are in AGENTS.md, section "Jobs".
"""

from __future__ import annotations

import queue
import shutil
import sys
import tempfile
import threading
import time
import traceback
import zlib
from array import array
from collections import deque
from contextlib import nullcontext
from typing import Any, NamedTuple, Optional

import bpy

TEMP_PREFIX = "cgml_job_"                # the folder of a job in the system's temp folder
INTERVAL_S = 0.01                        # between two timer events
MIN_BUDGET_S, MAX_BUDGET_S = 0.016, 0.1  # work per tick: twice what a redraw costs, within these
REDRAW_S = 0.08                          # between two redraws the runner asks for
NUDGE_S = 2.0                            # a swallowed key or click: how long the status bar says why
CANCEL_WAIT_S = 2.0                      # Esc: time a worker thread gets to stop by itself
CLOSE_WAIT_S = 30.0                      # quit, another file: time the thread of a last step gets to end or undo it
THREAD_SWITCH_S = 0.0005                 # with Python's 5 ms a busy worker thread leaves the window 4 frames per second


class JobCancelled(Exception):
    """Raised by a worker that saw ``job.cancelled()``."""


class JobFailed(Exception):
    """An expected failure: its text is the reason the user reads, without a traceback."""


class JobBusy(RuntimeError):
    """A second job was run while one is running."""


class progress(NamedTuple):
    done: int
    total: int
    text: str = ""


class last_step(NamedTuple):
    text: str = ""


class in_thread:
    """``fn`` may take the job itself, for ``job.set_progress``, ``job.cancelled`` and ``job.post``; ``on_message``
    gets what it posts, on the main thread and before the generator goes on."""

    def __init__(self, fn, *args, free=False, on_message=None):
        self.fn, self.args, self.free, self.on_message = fn, args, free, on_message
        self.result = self.error = None
        self.done = threading.Event()
        self.thread: Optional[threading.Thread] = None

    def work(self):
        try:
            self.result = self.fn(*self.args)
        except BaseException as exc:  # raised again in the generator
            self.error = exc
        finally:
            self.done.set()

    def start(self):
        self.thread = threading.Thread(target=self.work, name="city-modeler-job", daemon=True)
        self.thread.start()


class Job:
    """``title`` names it for the user ("Opening S.gml"). The generator tells its result with ``job.result(level,
    text)``, sets ``job.changed`` once something stays in the scene even when it is cancelled, and ``job.then`` to a
    job that follows. ``undo=False``: it changes nothing that Ctrl+Z should bring back. ``object_mode=True``: Edit
    Mode is left before the first step; ``job.back`` is for ``edit_mode_again``. ``on_panel=True``: a panel shows the
    result, so a warning needs no popup. ``cleanup`` is called at every end, also of a job that never started.
    The generator sets ``job.watched`` before its first free wait when it will ask ``job.scene_changed()``."""

    def __init__(self, title: str, steps, *, name: str = "", undo: bool = True, object_mode: bool = False,
                 on_panel: bool = False, cleanup=None):
        self.title, self.steps, self.name = title, steps, name
        self.undo, self.object_mode, self.on_panel, self.cleanup = undo, object_mode, on_panel, cleanup
        self.state = "waiting"          # then starting, running, and done, cancelled or failed
        self.free = self.last = self.changed = self.watched = False
        self.level, self.message = 'INFO', ""
        self.error: Optional[BaseException] = None
        self.then: Optional[Job] = None
        self.back = None
        self.stats = {"ticks": 0, "max_tick_s": 0.0, "max_last_s": 0.0, "max_gap_s": 0.0}
        self.progress = progress(0, 0)
        self.nudge_until = 0.0
        self._scene = bpy.context.scene.session_uid
        self._gen = self._task = self._dir = self._cancelled_at = self._tick_end = self._seen = None
        self._t0 = time.perf_counter()
        self._cancel = threading.Event()
        self.closing = threading.Event()   # Blender does not wait for the job: end the last step or take it back
        self._messages: "queue.SimpleQueue[Any]" = queue.SimpleQueue()

    # --- for the generator and its worker thread
    def set_progress(self, done: int, total: int, text: str = "") -> None:
        self.progress = progress(done, total, text)

    def what(self) -> str:
        done, total, text = self.progress
        return f"{done:,} of {total:,} {text}".rstrip() if total else text

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def post(self, msg: Any) -> None:
        self._messages.put(msg)

    def result(self, level: str, text: str) -> None:
        self.level, self.message = level, text

    def temp_dir(self) -> str:
        """A folder of this job, deleted when it ends."""
        if self._dir is None:
            self._dir = tempfile.mkdtemp(prefix=TEMP_PREFIX)
        return self._dir

    def scene(self):
        """The scene the job was started in; fails when it was removed in a free wait. ``bpy.context.scene`` is this
        one in every step, also when the window shows another."""
        scene = self._own_scene()
        if scene is None:
            raise JobFailed("the scene was removed. Open the file again")
        return scene

    def scene_changed(self) -> bool:
        """The city objects of the scene are not what they were when the first free wait of this ``watched`` job began:
        what it read before is about an earlier state. An edit that was taken back is none."""
        return self._seen is not None and self._seen != _scene_state(self.scene())

    def prints(self) -> dict:
        """``building_prints`` of the state the job read."""
        if self._seen is not None:
            return self._seen[0]
        bpy.context.view_layer.update()
        return building_prints(self.scene())

    def _own_scene(self):
        return next((s for s in bpy.data.scenes if s.session_uid == self._scene), None)

    def _in_own_scene(self):
        scene = self._own_scene()
        if scene is None or bpy.context.scene == scene:
            return nullcontext()
        return bpy.context.temp_override(scene=scene, view_layer=scene.view_layers[0])

    # --- for the drivers
    @property
    def finished(self) -> bool:
        return self.state in {"done", "cancelled", "failed"}

    def cancel(self) -> None:
        if not self.last:
            self._cancel.set()

    def tick(self, budget_s: float = MIN_BUDGET_S, sync: bool = False) -> bool:
        """Work for about ``budget_s``; True once the job has ended. ``sync``: thread work runs right here."""
        global _stepping
        if self.finished:
            return True
        t0 = time.perf_counter()
        if self._tick_end is not None:
            self.stats["max_gap_s"] = max(self.stats["max_gap_s"], t0 - self._tick_end)
        was_last = self.last
        _stepping += 1
        try:
            with self._in_own_scene():
                self._work(t0, budget_s, sync)
        finally:
            _stepping -= 1
        self._tick_end = time.perf_counter()
        key = "max_last_s" if was_last else "max_tick_s"
        self.stats["ticks"] += 1
        self.stats[key] = max(self.stats[key], self._tick_end - t0)
        self.stats["seconds"] = self._tick_end - self._t0
        return self.finished

    def _work(self, t0, budget_s, sync):
        was_last = self.last
        try:
            if self._gen is None and not self.cancelled():
                self._begin()
            while True:
                if self.cancelled():
                    if self._thread_runs() and self._waited(t0) < CANCEL_WAIT_S:
                        break
                    raise JobCancelled
                if not self._step(sync) or self.last != was_last or time.perf_counter() - t0 >= budget_s:
                    break  # a new last step is shown before it blocks the window
        except StopIteration:
            self.finish("done")
        except JobCancelled:
            self.finish("cancelled")
        except BaseException as exc:
            self.finish("failed", exc)

    def _begin(self):
        # its own state: the add-on's handlers still work, so leaving Edit Mode syncs windows and wall holes as always
        self.state = "starting"
        if self.object_mode:
            self.back = leave_edit_mode()
        self._gen = self.steps(self)
        self.state = "running"

    def _thread_runs(self) -> bool:
        return self._task is not None and self._task.thread is not None and not self._task.done.is_set()

    def _waited(self, now) -> float:
        self._cancelled_at = self._cancelled_at or now
        return now - self._cancelled_at

    def _step(self, sync) -> bool:
        """One step; False when there is nothing to do before the next tick."""
        task = self._task
        if task is None:
            out = next(self._gen)
        elif task.thread is None and not sync:
            _fast_switch(True)
            task.start()
            return False
        else:
            ended = task.done.is_set()  # read before the messages: none can come after it
            try:
                msg = self._messages.get_nowait()
            except queue.Empty:
                if not ended:
                    return False
            else:
                if task.on_message is not None:
                    task.on_message(msg)
                return True
            self._end_thread()
            out = self._gen.throw(task.error) if task.error is not None else self._gen.send(task.result)
        if isinstance(out, in_thread):
            self._task, self.free = out, out.free
            if out.free and self.watched and not sync and self._seen is None:
                bpy.context.view_layer.update()   # what the job itself changed is not an edit of the user
                self._seen = _scene_state(self.scene())
            if not sync:   # starts in the next tick: a redraw beside a busy worker thread takes ten times as long
                return False
            out.work()
        elif isinstance(out, last_step):
            self.last = not self.cancelled()
            self.progress = progress(0, 0, out.text)
        elif isinstance(out, progress):
            self.progress = out
            if sync and _stepping == 1 and not bpy.app.background:   # what a step of another job drives stays silent
                from ..shared import busy
                busy.progress(f"{self.title}: {self.what()}")
        else:
            raise TypeError(f"a job yields progress, in_thread or last_step, not {out!r}")
        return True

    def _end_thread(self):
        self._task, self.free = None, False
        _fast_switch(False)

    def finish(self, state: str, error: Optional[BaseException] = None, push: bool = True) -> None:
        """End the job: roll back, delete its temp folder, one undo step, the result line."""
        if self.finished:
            return
        self.state, self.error = state, error
        if state != "done":
            self._cancel.set()  # an abandoned worker thread stops at its next look
        self._end_thread()
        if self._gen is not None:
            try:
                self._gen.close()
            except BaseException as exc:
                traceback.print_exc()
                self.state, self.error = "failed", self.error or exc
        if self._dir is not None:
            shutil.rmtree(self._dir, ignore_errors=True)
        if self.cleanup is not None:
            self.cleanup()
        if self.state != "done" and not self.message:
            kept = " What was finished stays; Ctrl+Z removes it." if self.changed else " Nothing was changed."
            if self.state == "cancelled":
                self.result('WARNING', f"Cancelled: {self.title}.{kept}")
            elif isinstance(self.error, JobFailed):
                why = (str(self.error).strip().splitlines() or [""])[-1][:300].rstrip(".")
                if "nothing written" in why.lower() and not self.changed:   # it says so itself
                    kept = ""
                self.result('ERROR', f"{self.title} failed: {why or 'no reason given'}.{kept}")
            else:
                self.result('ERROR', f"{self.title} failed: {unexpected('city_modeler_error', self.error)}.{kept}")
        if push and self.undo and (self.state == "done" or self.changed):
            try:
                bpy.ops.ed.undo_push(message=self.title)
            except RuntimeError:  # blender -b without a window: no undo
                pass


def unexpected(log_prefix: str, exc: BaseException) -> str:
    """The user's words for an error nobody expected; its traceback goes to a text block and the console."""
    from ..shared.export_helpers import log_text_to_blender
    text = "".join(traceback.format_exception(exc))
    print(text, file=sys.stderr)
    return f"unexpected error. Details: Text Editor > {log_text_to_blender(log_prefix, text)}"


# --------------------------------------------------------------------------- did the user change the scene
_prints: dict = {}   # scene -> ({object: its print}, {object: the object Blender reported as edited since})


def _object_print(o) -> Optional[int]:
    """A number for where a city object is and its mesh, the same in Edit Mode, after undo and in the reopened file;
    None: not a city object. shortcut: what a modifier takes from other objects is not in it, add it when needed."""
    if not (o.get("gml_id") or o.get("cgml3_feature")):
        return None
    parts = [v for row in o.matrix_world for v in row]
    if o.type == 'MESH':
        if o.data.is_editmode:
            import bmesh
            bm = bmesh.from_edit_mesh(o.data)
            bm.verts.index_update()
            arrays = (array('f', [c for v in bm.verts for c in v.co]),
                      array('i', [v.index for f in bm.faces for v in f.verts]),
                      array('i', [len(f.verts) for f in bm.faces]), array('i', [f.material_index for f in bm.faces]))
        else:
            arrays = []
            for seq, attr, code, width in ((o.data.vertices, "co", 'f', 3), (o.data.loops, "vertex_index", 'i', 1),
                                           (o.data.polygons, "loop_total", 'i', 1),
                                           (o.data.polygons, "material_index", 'i', 1)):
                arrays.append(array(code, bytes(4 * len(seq) * width)))
                seq.foreach_get(attr, arrays[-1])
        parts += map(zlib.crc32, arrays)
        for m in o.modifiers:
            values = [getattr(m, p.identifier) for p in m.bl_rna.properties if not p.is_readonly
                      and p.type in {'BOOLEAN', 'INT', 'FLOAT', 'ENUM', 'STRING'} and not getattr(p, "is_array", False)]
            parts.append(zlib.crc32(repr(values).encode()))
    return hash(tuple(parts))   # of numbers only: the same in every session


def scene_print(scene) -> int:
    """The same number as long as the city objects of ``scene`` are the same. The first call, and the one after undo or
    another file, reads them all (65 ms for 4,200 objects); the others only what Blender reported as edited since."""
    known = _prints.get(scene.session_uid)
    if known is None:
        _prints[scene.session_uid] = known = {o.session_uid: _object_print(o) for o in scene.objects}, {}
    prints, edited = known
    new = [uid for uid in edited if uid not in prints]
    for uid, obj in edited.items():
        try:
            prints[uid] = _object_print(obj)
        except ReferenceError:   # removed since
            prints.pop(uid, None)
    edited.clear()
    if new or len(scene.objects) != len(prints):
        here = {o.session_uid: o for o in scene.objects}
        for uid in prints.keys() - here.keys():
            del prints[uid]
        prints.update((uid, _object_print(here[uid])) for uid in here.keys() - prints.keys())
    return add_prints(filter(None, prints.values()))


def add_prints(prints) -> int:
    return sum(prints) & 0xffffffffffffffff


def building_prints(scene) -> dict:
    """``scene_print`` by the gml:id of the Building or BuildingPart an object belongs to (else of its top object):
    ``add_prints`` of the values is the scene's."""
    scene_print(scene)   # brings ``_prints`` up to date
    prints, out = _prints[scene.session_uid][0], {}
    for o in scene.objects:
        n = prints.get(o.session_uid)
        if n is not None:
            while o.parent is not None and o.get("cgml3_feature") not in ("Building", "BuildingPart"):
                o = o.parent
            gid = str(o.get("gml_id") or "")
            out[gid] = add_prints((out.get(gid, 0), n))
    return out


def _scene_state(scene) -> tuple:
    # an id is a custom property: Blender does not report its edit
    return building_prints(scene), frozenset((o.session_uid, gid) for o in scene.objects if (gid := o.get("gml_id")))


@bpy.app.handlers.persistent
def _forget_prints(*_args):
    _prints.clear()


@bpy.app.handlers.persistent
def _on_depsgraph(_scene, depsgraph):
    """Collects what may be edited. A selection has neither flag; Tab, or a move that is taken back, has one."""
    if _prints:
        edited = {u.id.original.session_uid: u.id.original for u in depsgraph.updates
                  if (u.is_updated_geometry or u.is_updated_transform) and isinstance(u.id, bpy.types.Object)}
        for _known, suspects in _prints.values():
            suspects.update(edited)


# --------------------------------------------------------------------------- one job at a time
_queue: "deque[Job]" = deque()
_current: Optional[Job] = None
_stepping = 0            # > 0 while a job's own code runs: what it calls is not a second job
_old_switch: Optional[float] = None


def _fast_switch(on: bool) -> None:
    global _old_switch
    if on and _old_switch is None:
        _old_switch = sys.getswitchinterval()
        sys.setswitchinterval(THREAD_SWITCH_S)
    elif not on and _old_switch is not None:
        sys.setswitchinterval(_old_switch)
        _old_switch = None


def running() -> Optional[Job]:
    """The job that runs, or is about to."""
    return _current or (_queue[0] if _queue else None)


def refusal() -> str:
    """Why no other job may start now, "" when it may. The job's own calls are not refused."""
    job = running()
    return _busy_text(job) if job is not None and not _stepping else ""


def _busy_text(job: Job) -> str:
    return (f"{job.title} is finishing and cannot be cancelled. Please wait." if job.last
            else f"{job.title} is running: wait for it or press Esc")


def in_step() -> bool:
    """A step of a job makes this very call."""
    return _stepping > 0


def in_scene_phase() -> bool:
    """A job changes the scene between redraws: the add-on's handlers stay out of it."""
    return JobRunner.live is not None and _current is not None and _current.state == "running" and not _current.free


def cancel_current() -> bool:
    job = running()
    if job is not None:
        job.cancel()
    return job is not None


def _next() -> Optional[Job]:
    global _current
    if _current is None and _queue:
        _current = _queue.popleft()
    return _current


def _ended(job: Job) -> None:
    global _current
    _current = None
    if job.state == "done" and job.then is not None:
        _queue.appendleft(job.then)


def leave_edit_mode():
    """To Object Mode, where the edit mesh is written to the object; what ``edit_mode_again`` needs, or None."""
    obj = bpy.context.view_layer.objects.active
    if bpy.context.mode == 'OBJECT':
        return None
    back = (obj.name, obj.mode) if obj is not None else None
    bpy.ops.object.mode_set(mode='OBJECT')
    return back


def edit_mode_again(back) -> None:
    """B85: back to the mode ``leave_edit_mode`` left, when its object is still the active one."""
    obj = bpy.context.view_layer.objects.active
    if back and obj is not None and obj.name == back[0] and bpy.context.mode == 'OBJECT':
        try:
            bpy.ops.object.mode_set(mode=back[1])
        except RuntimeError:
            pass   # stays in Object Mode


def _shown(job: Job):
    """A window that waits for ``run`` says why."""
    if bpy.app.background:
        return nullcontext()
    from ..shared.busy import busy
    return busy(job.title)


def _drain(job: Job) -> Job:
    """Drive ``job`` and what follows it to the end; the last one that ran."""
    global _current
    why = refusal()
    if why:
        raise JobBusy(why)
    outer = _current
    try:
        while True:
            _current = job
            with _shown(job):
                while not job.tick(float("inf"), sync=True):
                    pass
            if job.state != "done" or job.then is None:
                return job
            job = job.then
    finally:
        _current = outer


def run(job: Job) -> Job:
    """Drive ``job`` to the end inside this call; an error in it reaches the caller. Returns the last job that ran
    (``job`` or one it named in ``then``)."""
    job = _drain(job)
    if job.error is not None:
        raise job.error
    return job


def start(job: Job) -> None:
    """Drive ``job`` in the background, after those that wait already."""
    if bpy.app.background:  # no event loop
        run(job)
        return
    _queue.append(job)
    if JobRunner.live is None:
        try:
            with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]):
                bpy.ops.cgml3.background_job('INVOKE_DEFAULT')
        except BaseException:
            _queue.remove(job)
            job.finish("cancelled", push=False)
            raise


def cancel_all() -> None:
    """Stop at once, without an undo step or a message: another file, quit, or the add-on goes."""
    waiting = list(_queue)
    _queue.clear()
    job, live = _current, JobRunner.live
    if live is not None:
        live.stop()
        if job is not None and not job.finished:
            task = job._task
            job._cancel.set()
            job.closing.set()
            if task is not None and task.thread is not None:
                task.thread.join(CLOSE_WAIT_S if job.last else 1.0)  # it may still write into the job's folder
            job.finish("cancelled", push=False)
            _ended(job)
    for job in waiting:
        job.finish("cancelled", push=False)


# --------------------------------------------------------------------------- operators
def _poll_idle(cls, context):
    why = refusal()
    if why:
        cls.poll_message_set(why)
    return not why


poll_idle = classmethod(_poll_idle)  # ``poll = background_job.poll_idle`` in an operator that is not a JobOperator


class JobOperator:
    """Mixin of an operator that starts a job: ``build_job(context)`` returns it, or None after a ``self.report``.
    A button, menu or dialog starts it in the background; a script (EXEC) gets the finished result. No 'UNDO' in
    ``bl_options``: the job pushes its own step."""

    poll = poll_idle

    def execute(self, context):
        job = self.build_job(context)
        if job is None:
            return {'CANCELLED'}
        if self.options.is_invoke and not bpy.app.background:
            start(job)
            return {'FINISHED'}
        job = _drain(job)
        if job.error is not None and not isinstance(job.error, JobFailed):
            raise job.error
        if job.message:
            self.report({job.level}, job.message)
        return {'FINISHED'} if job.state == "done" and job.level != 'ERROR' else {'CANCELLED'}


_LOOK = {'NONE', 'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE', 'WINDOW_DEACTIVATE', 'MIDDLEMOUSE', 'TRACKPADPAN',
         'TRACKPADZOOM', 'MOUSEROTATE', 'MOUSESMARTZOOM', 'NDOF_MOTION'}
_MODIFIERS = {'LEFT_SHIFT', 'RIGHT_SHIFT', 'LEFT_CTRL', 'RIGHT_CTRL', 'LEFT_ALT', 'RIGHT_ALT', 'OSKEY'}


def _looks(e) -> bool:
    """Events that only move the view. Alt+wheel changes the frame and Ctrl+Numpad 0 the camera: not those."""
    return e.type in _LOOK or (not (e.ctrl or e.alt or e.oskey) and e.type != 'NUMPAD_ENTER'
                               and e.type.startswith(('WHEEL', 'NUMPAD_')))


def _filter(event):
    job = running()
    if job is None:
        return {'PASS_THROUGH'}
    if event.type == 'ESC' and event.value == 'PRESS' and not job.last:
        job.cancel()
        return {'RUNNING_MODAL'}
    if job.free or event.type == 'TIMER' or _looks(event):
        return {'PASS_THROUGH'}
    if event.value == 'PRESS' and event.type not in _MODIFIERS:
        job.nudge_until = time.perf_counter() + NUDGE_S
    return {'RUNNING_MODAL'}


class CGML3_OT_job_guard(bpy.types.Operator):
    """A modal operator sees the events of one window: this one keeps the others look-only"""
    bl_idname = "cgml3.job_guard"
    bl_label = "City Modeler is working"
    bl_options = {'INTERNAL'}

    def invoke(self, context, event):
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        return _filter(event) if JobRunner.live is not None else {'FINISHED', 'PASS_THROUGH'}


class JobRunner(bpy.types.Operator):
    """Drives the waiting jobs, one after the other"""
    bl_idname = "cgml3.background_job"
    bl_label = "City Modeler is working"
    bl_options = {'INTERNAL'}

    live = None  # the instance that runs
    _shown_at = _tick_end = 0.0

    def invoke(self, context, event):
        if JobRunner.live is not None:
            return {'CANCELLED'}
        wm = context.window_manager
        self._timer = wm.event_timer_add(INTERVAL_S, window=context.window)
        wm.modal_handler_add(self)
        self._guarded = {context.window.as_pointer()}
        self._budget, self._redraw_at, self._drawn, self._text = MIN_BUDGET_S, 0.0, False, ""
        JobRunner.live = self
        return {'RUNNING_MODAL'}

    def stop(self) -> None:
        JobRunner.live = None
        bpy.context.window_manager.event_timer_remove(self._timer)
        try:
            _redraw()
        except Exception:  # Blender is closing
            pass

    def cancel(self, context):  # another file, quit, its window closed; not called for the other ends
        if JobRunner.live is self:
            cancel_all()

    def modal(self, context, event):
        if JobRunner.live is not self:
            return {'CANCELLED', 'PASS_THROUGH'}
        if event.type != 'TIMER':
            return _filter(event)
        try:
            self._tick(context)
        except Exception:  # Blender would drop the operator without cancel() and leave its timer
            traceback.print_exc()
            cancel_all()
        return {'PASS_THROUGH'} if JobRunner.live is self else {'FINISHED', 'PASS_THROUGH'}

    def _tick(self, context):
        for window in context.window_manager.windows:
            if window.as_pointer() not in self._guarded:
                self._guarded.add(window.as_pointer())
                with context.temp_override(window=window):
                    bpy.ops.cgml3.job_guard('INVOKE_DEFAULT')
        now = time.perf_counter()
        if now < self._redraw_at:  # a second timer event before the last step's text is drawn
            return
        if self._drawn:
            self._budget = min(MAX_BUDGET_S, max(MIN_BUDGET_S, 2 * (now - self._tick_end)))
            self._drawn = False
        job = _next()
        before = job.last, job._task
        if job.tick(self._budget):
            if job.message:
                notify(job.level, job.message)
            _ended(job)
            if not _queue:
                self.stop()
                return
        text, now = status_text(), time.perf_counter()
        if (job.last, job._task) != before and (job.last or job._task is not None):   # shown before it starts
            self._redraw_at = now + INTERVAL_S / 2
        elif now - self._shown_at < REDRAW_S or (text == self._text and job._thread_runs()):
            self._tick_end = now
            return
        _redraw()
        self._text, self._shown_at, self._drawn = text, now, True
        self._tick_end = time.perf_counter()


# --------------------------------------------------------------------------- what the user reads
def status_text() -> str:
    job = running()
    if job is None:
        return ""
    if job.cancelled():
        return f"{job.title}: {_hint(job)}"
    if time.perf_counter() < job.nudge_until:
        return _busy_text(job)
    return " · ".join((": ".join(filter(None, (job.title, job.what()))), _hint(job)))


def _hint(job: Job) -> str:
    if job.cancelled():
        return "cancelling, please wait"
    return ("you can work · " if job.free else "") + ("cannot be cancelled" if job.last else "Esc cancels")


def draw_running(layout) -> bool:
    """The running job and those that wait, one line each for title, progress and hint; False when there is none."""
    job = running()
    if job is None:
        return False
    done, total, _text = job.progress
    layout.label(text=job.title, icon='SORTTIME')
    if total:
        layout.progress(factor=min(1.0, done / total), type='BAR', text=job.what())
    elif job.what():
        layout.label(text=job.what())
    layout.label(text=_hint(job))
    before = job
    for waiting in _queue:
        if waiting is not job:
            layout.label(text=f"Waiting: {waiting.title} after {before.title}")
            before = waiting
    return True


def _draw_status_bar(self, context):
    text = status_text()
    if text:   # a progress widget has a fixed width here and cuts its text
        self.layout.label(text=text, icon='SORTTIME')


def notify(level: str, message: str) -> None:
    """The result of the job that just ended: Blender's report line, shown once no job waits. A popup takes the next
    key, so it is only for a failure, or for a warning that no panel shows."""
    print(f"[City Modeler] {message}")
    job = _current
    if bpy.app.background or job is None or JobRunner.live is None:
        return
    if level != 'ERROR' and (level != 'WARNING' or job.on_panel or job.state != "done"):
        JobRunner.live.report({level}, message)
        return
    icon = 'CANCEL' if level == 'ERROR' else 'ERROR'
    try:
        bpy.context.window_manager.popup_menu(lambda self, ctx: self.layout.label(text=message),
                                              title="City Modeler", icon=icon)
    except Exception:
        pass


def tag_redraw_all() -> None:
    wm = getattr(bpy.context, "window_manager", None)
    if wm is None:
        return
    for window in wm.windows:
        for area in window.screen.areas:
            if area.type in {'VIEW_3D', 'PROPERTIES', 'PREFERENCES'}:
                area.tag_redraw()


def _redraw() -> None:
    for window in bpy.context.window_manager.windows:
        window.workspace.status_text_set(None)  # nothing else redraws the status bar
    tag_redraw_all()


@bpy.app.handlers.persistent
def _on_undo_pre(*_args):
    """A script's undo gets past the event filter, and every object the job holds is dead after it."""
    if in_scene_phase():
        _current.cancel()


classes = (CGML3_OT_job_guard, JobRunner)
_handlers = (("undo_pre", _on_undo_pre), ("undo_post", _forget_prints), ("redo_post", _forget_prints),
             ("load_post", _forget_prints), ("depsgraph_update_post", _on_depsgraph))


def register():
    bpy.types.STATUSBAR_HT_header.append(_draw_status_bar)
    for name, handler in _handlers:
        getattr(bpy.app.handlers, name).append(handler)


def unregister():
    """Before any class goes: Blender drops a running operator silently and leaves its timer."""
    cancel_all()
    bpy.types.STATUSBAR_HT_header.remove(_draw_status_bar)
    for name, handler in _handlers:
        getattr(bpy.app.handlers, name).remove(handler)
    _prints.clear()
