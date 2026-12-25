# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Author: Virtual City Systems
# Year: 2026
"""Say what is running while an export, check or repair holds Blender's main thread.

``with busy("Exporting"):`` sets the wait cursor and the status-bar text and puts both back when the outermost block
ends, also after an error. A nested block (a check runs an export) shows its own text meanwhile. ``each_building`` and
``progress`` report a loop; what runs nested inside a reporting loop stays silent. Without a window (``blender -b``)
nothing is shown. In a step of a background job the text goes to the job's status line instead."""
from __future__ import annotations

import time
from contextlib import contextmanager

import bpy

from ..common import background_job

REDRAW_S = 0.2   # at most one status-bar redraw per this time inside a loop

_window = None   # set while the outermost block runs
_texts = []      # one per open block
_loop = None     # depth of the block whose loop reports progress
_drawn = 0.0     # time of the last redraw


def _show(text):
    """Write the status bar now: Blender redraws by itself only when everything is done."""
    global _drawn
    with bpy.context.temp_override(window=_window):
        _window.workspace.status_text_set(f"City Modeler: {text}...")
        try:
            bpy.ops.wm.redraw_timer(type='DRAW_SWAP', iterations=1)  # only what is tagged: the status bar
        except RuntimeError:  # nothing to draw in this context
            pass
    _window.cursor_modal_set('WAIT')  # redraw_timer puts the normal cursor back
    _drawn = time.monotonic()


@contextmanager
def busy(text):
    global _window, _loop
    job = background_job.stepping()
    if job is not None:  # redraw_timer inside the runner's modal operator would draw in the middle of its step
        job.set_progress(0, 0, text)
        yield
        return
    wm = bpy.context.window_manager
    # an agent's call comes from a timer, where the context has no window
    window = _window or bpy.context.window or next(iter(wm.windows), None)
    if window is None or bpy.app.background:
        yield
        return
    _texts.append(text)
    try:
        if _window is None:
            _window = window
            wm.progress_begin(0, 100)
        if _loop is None:
            _show(text)
        yield
    finally:
        _texts.pop()
        if _loop is not None and _loop > len(_texts):
            _loop = None
        if not _texts:
            _window = None
            wm.progress_end()
            window.cursor_modal_restore()
            with bpy.context.temp_override(window=window):
                window.workspace.status_text_set(None)
        elif _loop is None:
            _show(_texts[-1])


def progress(i, n, text):
    """The innermost open block works on item ``i`` (from 1) of ``n``: ``text`` says so ("Exporting 12 of 300 ...")."""
    global _loop
    job = background_job.stepping()
    if job is not None:
        job.set_progress(0, 0, text)
        return
    if not _texts or (_loop is not None and _loop < len(_texts)):
        return
    _loop = len(_texts)
    if i == 1 or i == n or time.monotonic() - _drawn >= REDRAW_S:
        _show(text)
        bpy.context.window_manager.progress_update(100 * (i - 1) // max(n, 1))


def each_building(objs, verb):
    """``objs`` unchanged; every Building that comes by is one step of the progress."""
    n, i = sum(o.get("cgml3_feature") == "Building" for o in objs), 0
    for o in objs:
        if o.get("cgml3_feature") == "Building":
            i += 1
            progress(i, n, f"{verb} {i} of {n} buildings")
        yield o
