# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
"""For the windowed tests (run_windowed.sh): the test is a generator driven by a timer, so Blender's event loop runs
between its steps; it yields the seconds to wait. Never simulate NDOF_MOTION: Blender 5.2 crashes on it."""
import importlib
import os
import sys
import time
import traceback

import bpy

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tests"))
from addon_test_utils import ensure_addon_enabled  # noqa: E402

FAILURES = []


def check(label, ok, info=""):
    print(f"{'PASS' if ok else 'FAIL'} {label}" + (f" -- {info}" if str(info) else ""), flush=True)
    if not ok:
        FAILURES.append(label)


def addon(name):
    ok, module = ensure_addon_enabled()
    assert ok, module
    return importlib.import_module(f"{module}.{name}")


def windows():
    return bpy.context.window_manager.windows


def view(window=None):
    """Context override: the 3D view of ``window``."""
    window = window or windows()[0]
    area = next(a for a in window.screen.areas if a.type == 'VIEW_3D')
    return bpy.context.temp_override(window=window, area=area, region=next(r for r in area.regions if r.type == 'WINDOW'))


def event(kind, value='PRESS', window=None, dx=0, dy=0, **mods):
    window = window or windows()[0]
    area = next((a for a in window.screen.areas if a.type == 'VIEW_3D'), window.screen.areas[0])
    window.event_simulate(type=kind, value=value, x=area.x + area.width // 2 + dx, y=area.y + area.height // 2 + dy, **mods)


def key(kind, window=None, **mods):
    event('MOUSEMOVE', 'NOTHING', window)
    yield 0.04
    event(kind, 'PRESS', window, **mods)
    yield 0.04
    event(kind, 'RELEASE', window, **mods)
    yield 0.08


def main(test):
    """Run the generator ``test()``, write the file run_windowed.sh asks for when nothing failed, quit."""
    bpy.context.preferences.view.show_splash = False
    bpy.context.preferences.view.use_save_prompt = False
    steps = test()

    def tick():
        try:
            return next(steps) or 0.0
        except StopIteration:
            if not FAILURES:
                with open(sys.argv[-1], "w", encoding="utf-8") as fh:
                    fh.write(time.strftime("%H:%M:%S"))
        except BaseException:
            traceback.print_exc()
        with bpy.context.temp_override(window=windows()[0]):
            bpy.ops.wm.quit_blender()
    bpy.app.timers.register(tick, first_interval=1.5, persistent=True)
