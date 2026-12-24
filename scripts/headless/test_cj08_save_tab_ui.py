"""CJ-08 in a real window (not -b; not in the regression set): opens the 3DBAG excerpt, exports it as the file dialog
does, and takes screenshots of the Save tab after a good and after a refused export, and of the export dialog.

Usage: blender --python scripts/headless/test_cj08_save_tab_ui.py -- <out_dir>
"""
import json
import os
import sys
import traceback
from importlib import import_module
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path[:0] = [os.path.join(HERE, "pydeps"), os.path.join(HERE, "..", "tests")]

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402

OUT = sys.argv[sys.argv.index("--") + 1]
OP = SimpleNamespace(asked=True, report=lambda level, text: print("REPORT", level, text))
MODS = {}


def view():
    win = bpy.context.window_manager.windows[0]
    area = next(a for a in win.screen.areas if a.type == 'VIEW_3D')
    return win, area, next(r for r in area.regions if r.type == 'WINDOW')


def shot(name):
    with bpy.context.temp_override(window=bpy.context.window_manager.windows[-1]):
        bpy.ops.screen.screenshot(filepath=os.path.join(OUT, name))


def load():
    MODS["er"] = import_module(f"{ensure_addon_enabled()[1]}.ui.export_result")
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    bpy.ops.cgml3.import_gml_file(filepath=os.path.join(ROOT, "test_files", "CityJSON", "3dbag_delft_5.city.json"),
                                  cityjson_lod="2.2")
    path = os.path.abspath(os.path.join(OUT, "delft.city.json"))
    bpy.ops.cgml3.export_cityjson_file(filepath=path)
    MODS["er"].done(OP, bpy.context.scene, path)
    win, area, region = view()
    area.spaces.active.show_region_ui = True
    bpy.context.window_manager.cgml_panel_tab = 'SAVE'


def tool_tab():
    win, area, region = view()
    next(r for r in area.regions if r.type == 'UI').active_panel_category = "Tool"


def invalid():
    """What a file cjval rejects looks like (our own files are valid, so the record is changed by hand)."""
    scene = bpy.context.scene
    rec = json.loads(scene["cgml_last_export"])
    rec.update(cjval="invalid", cjval_lines=["3 x semantics arrays: Geometry #0 of NL.IMBAG.Pand.0503100000009061-0: "
                                             "'values' has not the same dimension as 'boundaries'"])
    scene["cgml_last_export"] = json.dumps(rec)
    MODS["er"]._redraw()


def refuse():
    MODS["er"].failed(OP, bpy.context.scene, os.path.join(OUT, "delft.gml"),
                      "identity conflict: two objects have the gml:id NL.IMBAG.Pand.0503100000009061. Rename one of "
                      "them on the Attributes card, then export again.", "CityGML Export")


def dialog():
    win, area, region = view()
    with bpy.context.temp_override(window=win, area=area, region=region):
        bpy.ops.cgml3.export_cityjson_file('INVOKE_DEFAULT', filepath=os.path.join(OUT, "delft.city.json"))


STEPS = [load, tool_tab, lambda: shot("save_ok.png"), invalid, lambda: shot("save_invalid.png"),
         refuse, lambda: shot("save_refused.png"), dialog, lambda: None,
         lambda: shot("dialog.png"), bpy.ops.wm.quit_blender]


def step():
    try:
        STEPS.pop(0)()
    except Exception:
        traceback.print_exc()
    return 1.5 if STEPS else None


bpy.app.timers.register(step, first_interval=2.0)
