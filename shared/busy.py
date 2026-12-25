# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Author: Virtual City Systems
# Year: 2026
"""Say what is running while a script's job, an agent's command or Delete holds Blender's main thread.

``with busy("Exporting"):`` sets the wait cursor and the status-bar text and puts both back at the end, also after an
error; ``progress`` changes the text. A block inside another one, or in a step of a job, stays silent: what is outside
already says what runs. Nothing is shown without a window (``blender -b``)."""
from __future__ import annotations

import time
from contextlib import contextmanager

import bpy

from ..common import background_job

REDRAW_S = 0.2   # between two redraws of the status bar inside a loop

_window = None   # set while a block shows its text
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
    global _window
    # an agent's call comes from a timer, where the context has no window
    window = bpy.context.window or next(iter(bpy.context.window_manager.windows), None)
    if _window is not None or background_job.in_step() or bpy.app.background or window is None:
        yield
        return
    _window = window
    try:
        _show(text)
        yield
    finally:
        _window = None
        window.cursor_modal_restore()
        with bpy.context.temp_override(window=window):
            window.workspace.status_text_set(None)


def progress(text):
    if _window is not None and time.monotonic() - _drawn >= REDRAW_S:
        _show(text)
