"""T02 (KB task): the Geometry Findings panel shows a real City Modeler finding with its knowledge-base case,
in a real Blender window. Needs a GUI (not -b): imports the LGV sample (read only), checks it, opens Edit >
Geometry Findings and the knowledge-base popup of the first row, takes screenshots, writes what the panel
drew, quits.

With --enable-event-simulate it also checks the approval workflow: an agent-written approval text and the
Approve Repair operator without its dialog are refused; the dialog opens, nothing happens until OK; after OK
(simulated Return key) the repair is APPLIED and the incident names the dialog.

Usage: blender [--enable-event-simulate] --python scripts/headless/test_geometry_kb_ui.py -- <out_dir>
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
SIMULATE = "--enable-event-simulate" in sys.argv  # then the test also presses OK in the Approve Repair dialog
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
            bpy.context.window_manager.cgml_panel_tab = "CHECK"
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
            if SIMULATE:
                bpy.context.window_manager.windows[0].event_simulate(type='ESC', value='PRESS')
            return 0.5
        if i == 3 and SIMULATE:  # AUTH: only a person's OK in the Approve Repair dialog applies a repair
            import bmesh
            api = STATE["api"]
            for o in list(bpy.data.objects):
                bpy.data.objects.remove(o)
            win, area, region = view3d()
            with bpy.context.temp_override(window=win, area=area, region=region):
                bpy.ops.cgml.building_new(points=json.dumps([[-6, -4, 0], [6, -4, 0], [6, 4, 0], [-6, 4, 0]]))
            bid = next(b["gml_id"] for b in api.inspect()["buildings"])
            api.add_roof(bid, "3100")
            wall = api.find_object(next(s["gml_id"] for s in api.inspect(bid)["buildings"][0]["surfaces"]
                                        if s["type"] == "WallSurface"))
            bm = bmesh.new()
            bm.from_mesh(wall.data)
            e = next(e for e in bm.edges if all(abs((wall.matrix_world @ v.co).z) < 1e-6 for v in e.verts))
            bmesh.utils.edge_split(e, e.verts[0], 0.5)
            bm.to_mesh(wall.data)
            bm.free()
            STATE["bid"] = bid
            r = api.request_targeted_repair(bid, "GE_S_NOT_CLOSED", approval="the user approved this")
            REPORT["auth_text_approval"] = r["decision"]
            try:
                REPORT["auth_exec_without_dialog"] = list(bpy.ops.cgml.approve_repair(
                    'EXEC_DEFAULT', building=bid, repair="GE_S_NOT_CLOSED"))
            except RuntimeError as e:
                REPORT["auth_exec_without_dialog"] = f"refused: {str(e)[:90]}"
            with bpy.context.temp_override(window=win, area=area, region=region):
                REPORT["auth_dialog_opened"] = list(bpy.ops.cgml.approve_repair(
                    'INVOKE_DEFAULT', building=bid, repair="GE_S_NOT_CLOSED", finding_code="CGML_SHELL_OPEN"))
            REPORT["auth_before_ok"] = bpy.context.scene.get("cgml_last_approved_repair")
            return 1.0
        if i == 4 and SIMULATE:
            shot("kb_ui_approve_dialog.png")
            w = bpy.context.window_manager.windows[0]
            w.event_simulate(type='RET', value='PRESS')
            w.event_simulate(type='RET', value='RELEASE')
            return 3.0
        if i == 5 and SIMULATE:
            REPORT["auth_after_ok"] = json.loads(bpy.context.scene.get("cgml_last_approved_repair") or "null")
            fc = import_module(STATE["api"].__name__.rsplit(".", 1)[0] + ".finding_catalog")
            REPORT["auth_incidents"] = [{k: x[k] for k in ("decision", "approval", "repair")}
                                        for x in fc.incidents() if x["building_id"] == STATE["bid"]]
            return 0.5
        if i == 6 and SIMULATE:  # autonomous repair in a windowed Blender: returns, no popup, waits for review
            import bmesh
            import tempfile
            api = STATE["api"]
            win, area, region = view3d()
            with bpy.context.temp_override(window=win, area=area, region=region):
                bpy.ops.cgml.building_new(points=json.dumps([[24, -4, 0], [36, -4, 0], [36, 4, 0], [24, 4, 0]]))
            bid = str(bpy.context.active_object["gml_id"])
            api.add_roof(bid, "3100")
            wall = api.find_object(next(s["gml_id"] for s in api.inspect(bid)["buildings"][0]["surfaces"]
                                        if s["type"] == "WallSurface"))
            bm = bmesh.new()
            bm.from_mesh(wall.data)
            e = next(e for e in bm.edges if all(abs((wall.matrix_world @ v.co).z) < 1e-6 for v in e.verts))
            bmesh.utils.edge_split(e, e.verts[0], 0.5)
            bm.to_mesh(wall.data)
            bm.free()
            r = api.autonomous_repair_building(bid, tempfile.mkdtemp(prefix="kb_ui_work_"))
            REPORT["autonomous_in_gui"] = {"outcome": r.get("outcome"), "attempts": r.get("attempts")}
            STATE["review_attempt"] = (r.get("attempts") or [{}])[0].get("attempt_id")
            return 1.0
        if i == 7 and SIMULATE:
            shot("kb_ui_repair_review_panel.png")
            win, area, region = view3d()
            with bpy.context.temp_override(window=win, area=area, region=region):
                bpy.ops.cgml.repair_review_details('INVOKE_DEFAULT', attempt_id=STATE["review_attempt"])
            return 1.0
        if i == 8 and SIMULATE:
            shot("kb_ui_repair_details.png")
            w = bpy.context.window_manager.windows[0]
            w.event_simulate(type='ESC', value='PRESS')
            w.event_simulate(type='ESC', value='RELEASE')
            return 1.0
        if i == 9 and SIMULATE:
            win, area, region = view3d()
            with bpy.context.temp_override(window=win, area=area, region=region):
                REPORT["review_dialog_opened"] = list(bpy.ops.cgml.review_repair(
                    'INVOKE_DEFAULT', attempt_id=STATE["review_attempt"], decision='ACCEPT'))
            return 1.0
        if i == 10 and SIMULATE:
            shot("kb_ui_review_dialog.png")
            w = bpy.context.window_manager.windows[0]
            w.event_simulate(type='RET', value='PRESS')
            w.event_simulate(type='RET', value='RELEASE')
            return 2.0
        if i == 11 and SIMULATE:
            fc = import_module(STATE["api"].__name__.rsplit(".", 1)[0] + ".finding_catalog")
            it = next((x for x in fc.review_queue() if x["attempt_id"] == STATE["review_attempt"]), {})
            REPORT["review_after_ok"] = {"state": it.get("state"),
                                         "history": [(h["state"], h["by"]) for h in it.get("history", [])]}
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
