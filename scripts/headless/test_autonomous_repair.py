"""Autonomous repair with deferred human review, across separate Blender processes (no popup anywhere).

Phases (each its own Blender process; ``all`` runs them one after another):
  A  autonomous work: (1) no dialog, (2) a documented repair on a working copy, (3) a validated draft is kept,
     (4) a repair that makes a check worse is restored, (5) an official roof flatten is rejected, (6) unsafe /
     manual-only procedures are never executed, (7) a repair that moves a window to another wall is undone;
     plus: no workdir / source inside workdir refused, an agent cannot review its own repair
  B  a later session: (8) a person reviews the drafts of A after A ended (accept; reject + restore before.gml)
  C  a repair crashes the process hard (os._exit) while REPAIR_RUNNING
  D  (11) recovery: the attempt becomes AUTO_REJECTED, the source file and the snapshot are intact, B's review
     decisions persisted

Usage: blender -b --python-exit-code 1 --python scripts/headless/test_autonomous_repair.py -- all [<base_dir>]
(the incident log and review queue go to <base_dir>, never to the user's)
"""
import json
import os
import shutil
import subprocess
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

ARGS = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
PHASE = ARGS[0] if ARGS else "all"
BASE = ARGS[1] if len(ARGS) > 1 else tempfile.mkdtemp(prefix="kb_auto_")
os.environ["CITY_MODELER_INCIDENTS"] = os.path.join(BASE, "kb", "incidents.jsonl")
STATE = os.path.join(BASE, "state.json")
WORK = os.path.join(BASE, "work")
SAMPLE = os.path.join(os.environ.get("CITY_MODELER_SAMPLES") or
                      os.path.expanduser("~/Desktop/blender_test_files/buildings"), "buildings_lod3_citygml_3_0.gml")
SRC = os.path.join(BASE, "src", "buildings_lod3_citygml_3_0.gml")  # a copy: the "original source" of this test


def load_state():
    with open(STATE, encoding="utf-8") as f:
        return json.load(f)


def save_state(st):
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1)


def sha(path):
    import hashlib
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def setup():
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    return import_module(addon + ".shared.agent_api"), import_module(addon + ".shared.finding_catalog")


def clear():
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)


def split_building(api, x, window=False):
    """A disposable authored building whose second wall's bottom edge is split: an open shell (T-junction)."""
    bpy.ops.cgml.building_new(points=footprint(width=12.0, depth=8.0, centre=(x, 0.0, 0.0)))
    bid = str(bpy.context.active_object["gml_id"])
    api.add_roof(bid, "3100")
    walls = [s for s in api.inspect(bid)["buildings"][0]["surfaces"] if s["type"] == "WallSurface"]
    if window:
        api.add_opening(walls[0]["gml_id"], 0, 0.5, 0.5, width=1.2, height=1.4)
    wall = api.find_object(walls[1]["gml_id"])
    bm = bmesh.new()
    bm.from_mesh(wall.data)
    e = next(e for e in bm.edges if all(abs((wall.matrix_world @ v.co).z) < 1e-6 for v in e.verts))
    bmesh.utils.edge_split(e, e.verts[0], 0.5)
    bm.to_mesh(wall.data)
    bm.free()
    return bid, walls


def state_of(root):
    return {o.name: (o.parent.name if o.parent else None,
                     tuple(round(c, 6) for v in (o.data.vertices if o.type == 'MESH' else ())
                           for c in (o.matrix_world @ v.co)))
            for o in [root, *root.children_recursive]}


def phase_a():
    api, fc = setup()
    os.makedirs(os.path.dirname(SRC), exist_ok=True)
    shutil.copyfile(SAMPLE, SRC)
    st = {"src_sha": sha(SRC)}
    clear()

    # (1)(2)(3) the unattended loop on a working copy, no dialog
    bid, _w = split_building(api, 0.0, window=True)
    r = api.autonomous_repair_building(bid, WORK, source_path=SRC)
    att = r.get("attempts") or [{}]
    check("1 autonomous repair ran headless, no popup, returned an outcome", r["ok"] and bpy.app.background
          and r.get("outcome") == "NEEDS_HUMAN_REVIEW", r["message"][:160])
    check("2 documented repair (Weld T-Junctions, KB-R-003) ran on the working copy",
          att[0].get("repair") == "GE_S_NOT_CLOSED" and att[0].get("review_state") == "NEEDS_HUMAN_REVIEW", str(att)[:200])
    it = next(i for i in fc.review_queue() if i["attempt_id"] == att[0]["attempt_id"])
    check("2 snapshot before.gml written first, result after.gml, both in workdir/<building>/<attempt>",
          os.path.isfile(it["before_gml"]) and os.path.isfile(it["after_gml"])
          and os.path.normcase(os.path.dirname(it["before_gml"]))
          == os.path.normcase(os.path.abspath(os.path.join(WORK, bid, it["attempt_id"]))))
    check("3 draft kept: the building checks clean, history RUNNING -> AUTO_VALIDATED -> NEEDS_HUMAN_REVIEW",
          not api.validate([bid])["buildings"][bid]["checks"]
          and [h["state"] for h in it["history"]] == ["REPAIR_RUNNING", "AUTO_VALIDATED", "NEEDS_HUMAN_REVIEW"]
          and it["roof_check"] == [] and it["association_check"] == [] and it["identity_check"] == [])
    st["reject_attempt"], st["reject_building"] = att[0]["attempt_id"], bid
    r = api.review_repair(att[0]["attempt_id"], "accept", approval="the human said it is fine")
    check("agent cannot review its own repair", not r["ok"] and r["error_code"] == "REPAIR_NEEDS_REVIEW", r["message"])
    try:
        bpy.ops.cgml.review_repair('EXEC_DEFAULT', attempt_id=att[0]["attempt_id"], decision='ACCEPT')
        msg = ""
    except RuntimeError as e:
        msg = str(e)
    check("review operator without its dialog does nothing", "needs a person" in msg, msg[:100])

    bid2, _w = split_building(api, 40.0)
    r = api.autonomous_repair_building(bid2, WORK, source_path=SRC)
    st["accept_attempt"], st["accept_building"] = r["attempts"][0]["attempt_id"], bid2

    # (6) unsafe or manual-only procedures are never executed unattended
    calls = []
    real = api.repair
    api.repair = lambda *a, **k: calls.append(a) or real(*a, **k)
    try:
        for code in ("SE_BS_UNFRAGMENTED", "CGML_FILLING_RELINK", "REPAIR_ALL", "GE_S_NOT_CLOSED_FILL"):
            r = api.request_targeted_repair(bid2, code, mode="autonomous", workdir=WORK, approval="yes")
            check(f"6 {code} unattended -> NOT_ATTEMPTED", not r["ok"] and r["review_state"] == "NOT_ATTEMPTED",
                  r["message"][:100])
        r = api.request_targeted_repair(bid2, "GE_S_NOT_CLOSED", mode="autonomous")
        check("autonomous without a working copy -> NOT_ATTEMPTED", r["review_state"] == "NOT_ATTEMPTED"
              and "working copy" in r["message"], r["message"][:120])
        r = api.request_targeted_repair(bid2, "GE_S_NOT_CLOSED", mode="autonomous", workdir=BASE, source_path=SRC)
        check("source file inside the working copy folder -> NOT_ATTEMPTED", r["review_state"] == "NOT_ATTEMPTED"
              and "inside workdir" in r["message"], r["message"][:120])
    finally:
        api.repair = real
    check("6 City Modeler repair was never called for them", calls == [], str(calls))

    # (4) the repair makes a check worse -> the previous geometry comes back
    bid3, walls3 = split_building(api, 80.0)
    root3 = api.find_object(bid3)
    before = state_of(root3)
    wall3 = api.find_object(walls3[2]["gml_id"])

    def worse_repair(gid, code, **kw):
        res = real(gid, code, **kw)
        n = wall3.data.polygons[0].normal.copy()
        wall3.data.vertices[wall3.data.polygons[0].vertices[0]].co += n * 0.05  # bends the wall off its plane
        return res
    api.repair = worse_repair
    try:
        r = api.request_targeted_repair(bid3, "GE_S_NOT_CLOSED", mode="autonomous", workdir=WORK, source_path=SRC)
    finally:
        api.repair = real
    check("4 check got worse -> AUTO_REJECTED, snapshot restored", r["review_state"] == "AUTO_REJECTED"
          and r["evidence"].get("restored") and state_of(api.find_object(bid3)) == before, r["message"][:160])

    # (7) a repair that moves a window to another wall is undone
    bid4, walls4 = split_building(api, 120.0, window=True)
    root4 = api.find_object(bid4)
    before = state_of(root4)
    win = next(o for o in root4.children_recursive if api.is_opening(o))
    home, other = win.parent.name, api.find_object(walls4[2]["gml_id"])

    def move_window(gid, code, **kw):
        mw = win.matrix_world.copy()
        win.parent = other
        win.matrix_world = mw
        return api.result(True, message="moved a window", changed=[win["gml_id"]], before=1, after=0)
    api.repair = move_window
    try:
        r = api.request_targeted_repair(bid4, "GE_S_NOT_CLOSED", mode="autonomous", workdir=WORK)
    finally:
        api.repair = real
    check("7 window moved to another wall -> AUTO_REJECTED, back on its wall",
          r["review_state"] == "AUTO_REJECTED" and r["evidence"]["association_check"]
          and bpy.data.objects[win.name].parent.name == home and state_of(api.find_object(bid4)) == before,
          str(r["evidence"].get("association_check"))[:160])

    # (5) official roof (LGV sample imported from the source copy), roof policy "justified" (2026-12-10): a roof
    # change may stay only as a classified JUSTIFIED_GEOMETRY_REPAIR; anything else is rolled back exactly
    clear()
    bpy.ops.cgml3.import_gml_file(filepath=SRC)
    gid = "DEHHALKAJ0000yAZ"
    roof_before = api._roof_state(api.find_object(gid))
    r = api.autonomous_repair_building(gid, WORK, source_path=SRC)
    items = {i["attempt_id"]: i for i in api.list_repair_reviews(gid)["reviews"]}
    ok5 = bool(r["attempts"])
    for att in r["attempts"]:
        it = items.get(att["attempt_id"], {})
        if att["review_state"] == "NEEDS_HUMAN_REVIEW":  # kept: no roof problem may be listed
            ok5 &= it.get("roof_check") == []
        else:  # rolled back: restored
            ok5 &= bool(it.get("restored")) or att["review_state"] in ("NOT_ATTEMPTED", "AUTO_REJECTED")
    if all(a["review_state"] != "NEEDS_HUMAN_REVIEW" for a in r["attempts"]):
        ok5 &= api._roof_state(api.find_object(gid)) == roof_before
    check("5 official roof: kept repairs are classified justified, rejected ones are restored exactly",
          ok5, f"{r['message'][:160]} {[(a['repair'], a['review_state']) for a in r['attempts']]}")
    # (5b) an unsupported roof change (a whole roof polygon lifted 0.5 m) is never kept
    clear()
    bpy.ops.cgml3.import_gml_file(filepath=SRC)
    b5 = api.find_object(gid)
    roof_before = api._roof_state(b5)
    real = api.repair

    def lift_roof(gid_, code, **kw):
        o = next(x for x in api.find_object(gid_).children_recursive if str(x.get("cgml3_feature")) == "RoofSurface")
        for i in o.data.polygons[0].vertices:
            o.data.vertices[i].co.z += 0.5
        o.data.update()
        return api.result(True, message="lifted a roof polygon", changed=[o.name], before=1, after=0)
    api.repair = lift_roof
    try:
        r = api.request_targeted_repair(gid, "GE_S_NOT_CLOSED", mode="autonomous", workdir=WORK, source_path=SRC)
    finally:
        api.repair = real
    check("5b unsupported roof change -> AUTO_REJECTED and roof restored",
          r["review_state"] == "AUTO_REJECTED" and api._roof_state(api.find_object(gid)) == roof_before,
          str(r["evidence"].get("roof_check"))[:200])
    check("source file untouched by the whole phase", sha(SRC) == st["src_sha"])
    check("summary written for the unattended run",
          os.path.isfile(os.path.join(WORK, gid, "autonomous_summary.json")))
    save_state(st)


def phase_b():
    api, fc = setup()
    st = load_state()
    clear()  # a new session: nothing of A is in the scene
    lst = api.list_repair_reviews(state="NEEDS_HUMAN_REVIEW")
    ids = {i["attempt_id"] for i in lst["reviews"]}
    check("8 the drafts of the ended process are in the queue", {st["accept_attempt"], st["reject_attempt"]} <= ids,
          str(ids))
    r = api.review_repair(st["accept_attempt"], "accept", note="looks right",
                          approval=api._grant_approval(st["accept_attempt"], "REVIEW", "test: person in review dialog"))
    check("8 a person accepts later -> HUMAN_APPROVED", r["ok"] and r["state"] == "HUMAN_APPROVED", r["message"])
    r = api.review_repair(st["reject_attempt"], "reject", restore=True,
                          approval=api._grant_approval(st["reject_attempt"], "REVIEW", "test: person in review dialog"))
    back = api.validate([st["reject_building"]]) if r["ok"] else {"buildings": {}}
    check("8 a person rejects later and restores before.gml: the original finding is back",
          r["ok"] and r["state"] == "HUMAN_REJECTED"
          and "CGML_SHELL_OPEN" in back["buildings"].get(st["reject_building"], {}).get("checks", {}), r["message"])
    r = api.review_repair(st["accept_attempt"], "reject",
                          approval=api._grant_approval(st["accept_attempt"], "REVIEW", "test: person"))
    check("a reviewed attempt cannot be reviewed twice", not r["ok"], r["message"])


def phase_c():
    api, fc = setup()
    st = load_state()
    clear()
    bid, _w = split_building(api, 0.0)
    st["crash_building"] = bid
    save_state(st)
    api.repair = lambda *a, **k: os._exit(3)  # the process dies inside the repair, no finally, no cleanup
    api.request_targeted_repair(bid, "GE_S_NOT_CLOSED", mode="autonomous", workdir=WORK, source_path=SRC)


def phase_d():
    api, fc = setup()
    st = load_state()
    running = [i for i in fc.review_queue(state="REPAIR_RUNNING") if i["building_id"] == st["crash_building"]]
    check("11 the crash left its attempt REPAIR_RUNNING with its snapshot on disk",
          len(running) == 1 and os.path.isfile(running[0]["before_gml"]), str(running)[:200])
    r = api.recover_interrupted_repairs()
    it = next(i for i in fc.review_queue() if i["attempt_id"] == running[0]["attempt_id"])
    check("11 recovery: AUTO_REJECTED (interrupted), record kept, snapshot kept", r["ok"]
          and running[0]["attempt_id"] in r["recovered"] and it["state"] == "AUTO_REJECTED" and it.get("interrupted")
          and os.path.isfile(it["before_gml"]))
    check("11 source file intact after the crash", sha(SRC) == st["src_sha"])
    states = {i["attempt_id"]: i["state"] for i in fc.review_queue()}
    check("review decisions persisted across sessions", states.get(st["accept_attempt"]) == "HUMAN_APPROVED"
          and states.get(st["reject_attempt"]) == "HUMAN_REJECTED", str(states)[:200])


def run_all():
    os.makedirs(BASE, exist_ok=True)
    codes = {}
    for ph in ("A", "B", "C", "D"):
        p = subprocess.run([bpy.app.binary_path, "-b", "--python-use-system-env", "--python-exit-code", "1", "--python", __file__, "--", ph, BASE],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        codes[ph] = p.returncode
        for line in p.stdout.splitlines():
            if line.strip().startswith(("[OK]", "[FAIL]")):
                print(f"  {ph}{line}")
        if p.returncode not in (0, 3):
            print("\n".join(f"  {ph}! {x}" for x in (p.stdout + p.stderr).splitlines()
                            if "Error" in x or "Traceback" in x or x.startswith("  File"))[-3000:])
    check("phases A, B, D passed; C died inside the repair (exit 3)",
          codes == {"A": 0, "B": 0, "C": 3, "D": 0}, str(codes))
    print("base:", BASE)


{"all": run_all, "A": phase_a, "B": phase_b, "C": phase_c, "D": phase_d}[PHASE]()
if PHASE != "all":
    print("PHASE OK" if not FAILURES else f"PHASE FAILED: {len(FAILURES)}")
else:
    print("ALL PASS" if not FAILURES else f"FAILED: {len(FAILURES)}")
sys.exit(1 if FAILURES else 0)
