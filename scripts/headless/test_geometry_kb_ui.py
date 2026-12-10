"""T02 (KB task): the Geometry Findings panel shows a real City Modeler finding with its knowledge-base case,
in a real Blender window. Needs a GUI (not -b): imports the LGV sample (read only), checks it, opens Edit >
Geometry Findings and the knowledge-base popup of the first row, takes screenshots, writes what the panel
drew, quits.

Usage: blender --python scripts/headless/test_geometry_kb_ui.py -- <out_dir>
"""
import json
import os
import sys
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402

OUT = (sys.argv[sys.argv.index("--") + 1:] or [os.path.join(os.path.expanduser("~"), "kb_ui")])[0]
BD = os.environ.get("CITY_MODELER_SAMPLES") or os.path.expanduser("~/Desktop/blender_test_files/buildings")
REPORT = {"steps": []}
STATE = {"i": 0}


def view3d():
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == 'VIEW_3D':
                return win, area, next(r for r in area.regions if r.type == 'UI')
    return None, None, None


def shot(name):
    win, area, _r = view3d()
    path = os.path.join(OUT, name)
    with bpy.context.temp_override(window=win, area=area):
        bpy.ops.screen.screenshot(filepath=path)
    REPORT["steps"].append({"screenshot": path, "exists": os.path.isfile(path)})


def step():
    i = STATE["i"]
    STATE["i"] += 1
    try:
        if i == 0:
            ok, addon = ensure_addon_enabled()
            STATE["api"] = import_module(addon + ".shared.agent_api")
            STATE["val"] = import_module(addon + ".ops.validation")
            bpy.ops.cgml3.import_gml_file(filepath=os.path.join(BD, "buildings_lod3_citygml_3_0.gml"))
            res = STATE["api"].validate()
            REPORT["validate"] = res["message"]
            bpy.context.window_manager.cgml_panel_tab = "EDIT"
            win, area, region = view3d()
            area.spaces[0].show_region_ui = True
            try:
                region.active_panel_category = "Tool"
            except Exception as e:  # noqa: BLE001
                REPORT["category"] = str(e)
            REPORT["sidebar_category"] = region.active_panel_category
            with bpy.context.temp_override(window=win, area=area,
                                           region=next(r for r in area.regions if r.type == 'WINDOW')):
                bpy.ops.view3d.view_all()
            return 1.5
        if i == 1:
            rows = STATE["val"].last_rows(bpy.context.scene)
            lst = STATE["api"].list_geometry_findings()
            REPORT["panel_rows"] = [{k: r[k] for k in ("building", "code", "label", "value")} for r in rows]
            REPORT["kb_rows"] = [{k: r[k] for k in ("code", "kb_match", "kb_id", "kb_status", "repairs")}
                                 for r in lst["findings"]]
            shot("kb_ui_findings_panel.png")
            win, area, region = view3d()
            with bpy.context.temp_override(window=win, area=area, region=region):
                REPORT["popup"] = list(bpy.ops.cgml.explain_finding(
                    'INVOKE_DEFAULT', code=rows[0]["code"], building=rows[0]["building"]))
            return 1.0
        if i == 2:
            shot("kb_ui_explain_popup.png")
            return 0.5
        with open(os.path.join(OUT, "kb_ui_report.json"), "w", encoding="utf-8") as f:
            json.dump(REPORT, f, indent=1)
        bpy.ops.wm.quit_blender()
        return None
    except Exception as e:  # noqa: BLE001
        import traceback
        REPORT["error"] = traceback.format_exc()
        with open(os.path.join(OUT, "kb_ui_report.json"), "w", encoding="utf-8") as f:
            json.dump(REPORT, f, indent=1)
        bpy.ops.wm.quit_blender()
        return None


os.makedirs(OUT, exist_ok=True)
bpy.app.timers.register(step, first_interval=2.0)
