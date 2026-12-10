"""Geometry error knowledge base in Blender: the agent_api functions on disposable fixtures (nothing is written
back to a source file). Acceptance ids of the KB task:

- T02 a real City Modeler finding carries its knowledge-base case (list_geometry_findings, Explain / Knowledge Base
  operators run; the panel itself needs a window: see test_geometry_kb_ui.py)
- T04 an arbitrary window position does not bypass placement: a roof face, a centre off the wall and a duplicate are
  refused by add_opening / apply_facade_layout, nothing is created
- T05 an unsafe repair (Split Bent Surfaces) is refused with NEEDS_REVIEW even with an approval; nothing changes
- T06 an unknown finding code becomes a candidate incident, no repair
- T07 an approved targeted repair (Weld T-Junctions on a split wall edge) is applied, revalidated, recorded
- T08 Flatten on the LGV sample whose non-planar polygons are official roofs is rejected and the roof put back
- T09 a repair that moves a window to another wall (fault injected like CM-017) is rejected and undone
- T11 the case ids in the findings list are the catalog's
- T12 incidents are in the log file and read back
- AUTH an agent-written approval text, a forged/reused/expired token, a token for another building or repair, and
  the Approve Repair / Fix operators run without their dialog cannot authorize a repair

Usage: blender -b --python-exit-code 1 --python scripts/headless/test_geometry_kb.py
(sets CITY_MODELER_INCIDENTS to a temp file, so the user's incident log is not touched)
"""
import json
import os
import sys
import tempfile
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))
sys.path.insert(0, HERE)

import bmesh  # noqa: E402
import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled, footprint  # noqa: E402
from test_b24_header_tool_strip import check, FAILURES  # noqa: E402

BD = os.environ.get("CITY_MODELER_SAMPLES") or os.path.expanduser("~/Desktop/blender_test_files/buildings")
TMP = tempfile.mkdtemp(prefix="kb_")
os.environ["CITY_MODELER_INCIDENTS"] = os.path.join(TMP, "incidents.jsonl")
AGENT_TEXT = "approved by the user for this disposable building"  # what an agent might write


def person_ok(api, gid, code):
    """stands in for a person pressing OK in the Approve Repair dialog (the GUI test presses it for real)"""
    return api._grant_approval(gid, code, "test: Approve Repair dialog")


def clear():
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)


def authored(api, window=True):
    """A 12 x 8 m authored building with a gable roof and (optionally) one window on its first wall."""
    clear()
    bpy.ops.cgml.building_new(points=footprint(width=12.0, depth=8.0))
    bid = str(bpy.context.active_object["gml_id"])
    check("fixture: roof added", api.add_roof(bid, "3100")["ok"])
    info = api.inspect(bid)["buildings"][0]
    walls = [s for s in info["surfaces"] if s["type"] == "WallSurface"]
    roof = next(s for s in info["surfaces"] if s["type"] == "RoofSurface")
    if window:
        res = api.add_opening(walls[0]["gml_id"], 0, 0.5, 0.5, width=1.2, height=1.4)
        check("fixture: window placed by add_opening", res["ok"], res["message"])
    return bid, walls, roof


def object_state(root):
    return {o.name: (o.parent.name if o.parent else None, len(o.data.vertices) if o.type == 'MESH' else None,
                     tuple(round(c, 6) for v in (o.data.vertices if o.type == 'MESH' else ()) for c in (o.matrix_world @ v.co)))
            for o in [root, *root.children_recursive]}


def main():
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    api = import_module(addon + ".shared.agent_api")
    fc = import_module(addon + ".shared.finding_catalog")

    # ---- T04: placement goes through City Modeler and its checks
    bid, walls, roof = authored(api)
    n_before = len(bpy.data.objects)
    r = api.add_opening(roof["gml_id"], 0, 0.5, 0.5)
    check("T04 window on a roof face refused (NOT_A_WALL)", not r["ok"] and r["error_code"] == "NOT_A_WALL", r["message"])
    r = api.add_opening(walls[1]["gml_id"], 0, 1.6, 0.5)
    check("T04 window centre off the wall refused", not r["ok"] and r["error_code"] in ("PLACEMENT_REFUSED", "BAD_ARGUMENT"),
          f"{r['error_code']} {r['message']}")
    r = api.add_opening(walls[0]["gml_id"], 0, 0.5, 0.5, width=1.2, height=1.4)
    check("T04 second window on the same place refused or skipped", not r["created"], r["message"])
    bad = {"schema": "cgml-facade-layout/1", "building_gml_id": bid, "wall_gml_id": walls[1]["gml_id"], "face_index": 0,
           "openings": [{"kind": "Window", "u": 0.5, "v": 0.5, "width": 99.0, "height": 1.4}]}
    r = api.apply_facade_layout(bad)
    check("T04 a 99 m wide window (valid JSON, impossible on the wall) is not placed (City Modeler skips it)",
          not r["created"] and "0 placed" in r["message"], f"{api.validate_layout(bad)} {r['error_code']} {r['message'][:100]}")
    bad["openings"][0]["u"] = 7.0
    check("T04 an invented u outside the wall frame is a layout error", api.validate_layout(bad))
    check("T04 nothing was created", len(bpy.data.objects) == n_before)

    check("T02 Explain Finding runs", bpy.ops.cgml.explain_finding(code="GE_S_NOT_CLOSED") == {'FINISHED'})
    check("T02 Knowledge Base search writes the text", bpy.ops.cgml.kb_browse(query="CM-017") == {'FINISHED'}
          and "CM-017" in bpy.data.texts["city_modeler_knowledge_base"].as_string())
    h = api.get_repair_history("CGML_FILLING_WITHOUT_HOLE")
    check("T02 history names CM-017 as a failed case", "CM-017" in [i["incident_id"] for i in h["failed"]])

    # ---- T05: unsafe repair refused, nothing changes
    root = api.find_object(bid)
    st = object_state(root)
    r = api.request_targeted_repair(bid, "SE_BS_UNFRAGMENTED", approval=person_ok(api, bid, "SE_BS_UNFRAGMENTED"))
    check("T05 Split Bent Surfaces -> NEEDS_REVIEW", not r["ok"] and r["decision"] == "NEEDS_REVIEW"
          and r["error_code"] == "REPAIR_NEEDS_REVIEW", r["message"][:120])
    check("T05 nothing changed", object_state(root) == st)
    r = api.request_targeted_repair(bid, "GE_S_NOT_CLOSED")
    check("unverified repair without approval -> NEEDS_REVIEW", r["decision"] == "NEEDS_REVIEW")

    # ---- AUTH: an agent cannot approve a geometry-changing repair itself
    st = object_state(root)
    for text in (AGENT_TEXT, "APPROVAL-" + "0" * 32, "true", "admin: yes"):
        r = api.request_targeted_repair(bid, "GE_S_NOT_CLOSED", approval=text)
        check(f"AUTH text approval {text[:24]!r} -> NEEDS_REVIEW", not r["ok"] and r["decision"] == "NEEDS_REVIEW"
              and any("not a valid one-time token" in x for x in r["permission"]["reasons"]), r["message"][:120])
    tok = person_ok(api, bid, "GE_P_NON_PLANAR")
    r = api.request_targeted_repair(bid, "GE_S_NOT_CLOSED", approval=tok)
    check("AUTH token for another repair -> NEEDS_REVIEW", r["decision"] == "NEEDS_REVIEW")
    r = api.request_targeted_repair(bid, "GE_P_NON_PLANAR", approval=tok)
    check("AUTH a token works once only (used up by the refused call)", r["decision"] == "NEEDS_REVIEW")
    tok = person_ok(api, "SOME_OTHER_BUILDING", "GE_S_NOT_CLOSED")
    r = api.request_targeted_repair(bid, "GE_S_NOT_CLOSED", approval=tok)
    check("AUTH token for another building -> NEEDS_REVIEW", r["decision"] == "NEEDS_REVIEW")
    tok = person_ok(api, bid, "GE_S_NOT_CLOSED")
    api._APPROVALS[tok]["expires"] = 0
    r = api.request_targeted_repair(bid, "GE_S_NOT_CLOSED", approval=tok)
    check("AUTH expired token -> NEEDS_REVIEW", r["decision"] == "NEEDS_REVIEW")
    for op, kw in ((bpy.ops.cgml.approve_repair, {"building": bid, "repair": "GE_S_NOT_CLOSED"}),
                   (bpy.ops.cgml.fix_finding, {"index": 0})):
        try:
            res, msg = op('EXEC_DEFAULT', **kw), ""
        except RuntimeError as e:
            res, msg = None, str(e)
        check(f"AUTH {op.idname_py()} without its dialog is refused", res is None and "needs a person" in msg, msg[:120])
    inc = [x for x in fc.incidents() if x["building_id"] == bid and x["kind"] == "repair"]
    now = object_state(root)
    check("AUTH nothing changed in the building", now == st,
          str([(k, st.get(k, "-")[:2], now.get(k, "-")[:2]) for k in set(st) | set(now) if st.get(k) != now.get(k)])[:300])
    check("AUTH no APPLIED incident, agent text never recorded as approval",
          not any(x["decision"] == "APPLIED" for x in inc)
          and all(x["approval"] is None or x["approval"].startswith("test: Approve Repair dialog") for x in inc),
          str([(x["decision"], x["approval"]) for x in inc]))

    # ---- T06: unknown finding
    r = api.find_known_error("XX_UNKNOWN_FINDING")
    inc = api.record_error_incident("XX_UNKNOWN_FINDING", bid, raw={"validator": "test", "count": 1})
    check("T06 unknown finding -> candidate incident, no repair", r["match"] == "unknown"
          and inc["incident"]["status"] == "candidate" and inc["incident"]["repair"] is None
          and not api.get_repair_guidance("XX_UNKNOWN_FINDING")["repairs"])

    # ---- T09: a repair that moves a window to another wall is undone (fault injected like CM-017)
    root = api.find_object(bid)
    win = next(o for o in root.children_recursive if api.is_opening(o))
    home, other = win.parent.name, api.find_object(walls[1]["gml_id"])
    st = object_state(root)
    real_repair = api.repair

    def bad_repair(gid, code, **kw):
        mw = win.matrix_world.copy()
        win.parent = other
        win.matrix_world = mw
        junk = bpy.data.objects.new("kb_junk", bpy.data.meshes.new("kb_junk"))
        bpy.context.scene.collection.objects.link(junk)
        junk.parent = root
        return api.result(True, message="moved a window", changed=[win["gml_id"]], before=1, after=0)
    api.repair = bad_repair
    try:
        r = api.request_targeted_repair(bid, "GE_S_NOT_CLOSED", approval=person_ok(api, bid, "GE_S_NOT_CLOSED"),
                                        finding_code="GE_S_NOT_CLOSED")
    finally:
        api.repair = real_repair
    check("T09 window moved to another wall -> REJECTED", not r["ok"] and r["decision"] == "REJECTED"
          and any("wall" in p for p in r["problems"]), str(r.get("problems"))[:200])
    check("T09 window back on its wall, junk object gone, building as before",
          bpy.data.objects[win.name].parent.name == home and "kb_junk" not in bpy.data.objects
          and object_state(api.find_object(bid)) == st)

    # ---- T07: approved targeted repair on a disposable building (b61's split wall edge)
    bid, walls, roof = authored(api, window=False)
    wall = api.find_object(walls[0]["gml_id"])
    bm = bmesh.new()
    bm.from_mesh(wall.data)
    mw = wall.matrix_world
    bottom = next(e for e in bm.edges if all(abs((mw @ v.co).z) < 1e-6 for v in e.verts))
    bmesh.utils.edge_split(bottom, bottom.verts[0], 0.5)
    bm.to_mesh(wall.data)
    bm.free()
    api.validate([bid])  # T02 / T11: a real City Modeler finding with its case
    lst = api.list_geometry_findings(bid)
    rows = [x for x in lst["findings"] if x["code"] == "CGML_SHELL_OPEN"]
    check("T02 the open shell is listed as known KB-F-004 with its repairs", lst["ok"] and rows
          and rows[0]["kb_match"] == "known" and rows[0]["kb_id"] == fc.finding("CGML_SHELL_OPEN")["kb_id"] == "KB-F-004"
          and rows[0]["repairs"].get("GE_S_NOT_CLOSED") == "unverified", str(lst["findings"])[:300])
    p = api.preview_geometry_repair(bid, "GE_S_NOT_CLOSED")
    check("T07 preview: 1 T-junction, not allowed without approval, no roof in reach",
          p["ok"] and p["found"] >= 1 and p["permission"]["decision"] == "NEEDS_REVIEW" and not p["roof_polygons_in_reach"],
          p["message"])
    ev_dir = os.path.join(TMP, "t07")
    r = api.request_targeted_repair(bid, "GE_S_NOT_CLOSED", approval=person_ok(api, bid, "GE_S_NOT_CLOSED"),
                                    finding_code="GE_S_NOT_CLOSED", evidence_dir=ev_dir)
    check("T07 approved weld APPLIED, the incident names the dialog", r["ok"] and r["decision"] == "APPLIED"
          and fc.incidents()[-1]["approval"].startswith("test: Approve Repair dialog"), r["message"][:200])
    ev = r["evidence"]
    check("T07 evidence: before/after counts, geometry diff, before/after GML",
          ev["before"].get("CityModeler:CGML_SHELL_OPEN") and not ev["after"]
          and ev["geometry_diff"]["changed"] and os.path.isfile(ev["before_gml"]) and os.path.isfile(ev["after_gml"]),
          json.dumps({k: ev.get(k) for k in ("before", "after")}))
    v = api.validate_repair_result(bid, ev["before"])
    check("T07 revalidated: nothing worse, open shell gone", v["ok"] and "CityModeler:CGML_SHELL_OPEN" in v["better"]
          and not v["counts"],
          str(v.get("better")))

    # ---- T08: official roof (LGV sample, read-only import) is not flattened
    clear()
    bpy.ops.cgml3.import_gml_file(filepath=os.path.join(BD, "buildings_lod3_citygml_3_0.gml"))
    gid = "DEHHALKAJ0000yAZ"
    p = api.preview_geometry_repair(gid, "GE_P_NON_PLANAR")
    check("T08 preview names the roof in reach", p["roof_polygons_in_reach"], p["message"])
    root = api.find_object(gid)
    st = object_state(root)
    r = api.request_targeted_repair(gid, "GE_P_NON_PLANAR", approval=person_ok(api, gid, "GE_P_NON_PLANAR"),
                                    finding_code="GE_P_NON_PLANAR_POLYGON_DISTANCE_PLANE")
    check("T08 flatten of an official roof -> REJECTED", not r["ok"] and r["decision"] == "REJECTED"
          and any(x.startswith("roof ") for x in r["problems"]), str(r.get("problems"))[:200])
    check("T08 roof and building exactly as before", object_state(api.find_object(gid)) == st)

    # ---- T12: the log holds every case and reads back
    log = fc.incidents()
    decisions = [x["decision"] for x in log]
    check("T12 incidents in the log file", os.path.isfile(fc.incidents_path()) and
          {"NEEDS_REVIEW", "REJECTED", "APPLIED", "RECORDED"} <= set(decisions), str(decisions))
    check("T12 every incident is a candidate", all(x["status"] == "candidate" for x in log))
    hist = api.get_repair_history("GE_P_NON_PLANAR_POLYGON_DISTANCE_PLANE")
    check("T12 history: CM-016/CM-020 and the rejected roof flatten",
          {"CM-016", "CM-020"} <= {i["incident_id"] for i in hist["historical"]}
          and any(x["decision"] == "REJECTED" for x in hist["recorded"]))
    print("incident log:", fc.incidents_path())
    print("ALL PASS" if not FAILURES else f"FAILED: {len(FAILURES)}")
    sys.exit(1 if FAILURES else 0)


main()
