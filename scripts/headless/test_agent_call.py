"""cgml.agent_call (narrow agent door) and agent_api.add_opening_from_corners.

- every call goes through bpy.ops.cgml.agent_call and the result is read back from the text block, as a guarded
  agent session does (no import of the extension in the caller's code)
- refused: bad JSON, wrong schema, unknown command, unknown or mistyped argument, a change before a working copy
  exists, import/export while CM_AGENT_WORKDIR is unset, paths outside the work folder, relative paths, non-.gml,
  export onto the working copy's own source file
- allowed with CM_AGENT_WORKDIR: import a copy from the work folder, add_opening_from_corners from four corners in
  file coordinates (a UTM northing) within 1 mm, delete_feature closes the hole, export writes an XSD-valid file
- add_opening_from_corners also directly (headless form) gives the same corners as through the operator
- every call leaves one line in agent_calls.jsonl

Old code: no operator cgml.agent_call, no agent_api.add_opening_from_corners.

Usage (normal start):
  blender -b --python-use-system-env --python-exit-code 1 --python scripts/headless/test_agent_call.py -- <out_dir>
"""
import json
import os
import shutil
import sys
import tempfile
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))
sys.path.insert(0, HERE)

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402
from test_b24_header_tool_strip import check, FAILURES  # noqa: E402

BD = os.environ.get("CITY_MODELER_SAMPLES") or os.path.expanduser("~/Desktop/blender_test_files/buildings")
N = 0


def call(command, args=None, raw=None):
    global N
    N += 1
    req = raw if raw is not None else json.dumps({"schema": "cgml-agent-call/1", "id": str(N), "command": command,
                                                  "args": args or {}})
    r = bpy.ops.cgml.agent_call(request=req)
    assert r == {'FINISHED'}, r
    return json.loads(bpy.data.texts["cgml_agent_result"].as_string())


def rect_corners(frame, off, w=1.0, h=1.2):
    """Four corners of a w x h rectangle at the centre of a face frame, in file coordinates (doubles)."""
    o, u, v = frame["origin"], frame["u_axis"], frame["v_axis"]
    cx, cy = frame["width"] / 2, frame["height"] / 2
    pts = []
    for x, y in ((cx - w / 2, cy - h / 2), (cx + w / 2, cy - h / 2), (cx + w / 2, cy + h / 2), (cx - w / 2, cy + h / 2)):
        pts.append([o[k] + u[k] * x + v[k] * y + off[k] for k in range(3)])
    return pts


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    out = argv[0] if argv else tempfile.mkdtemp(prefix="agent_call_")
    os.makedirs(out, exist_ok=True)
    ok, addon = ensure_addon_enabled()
    check("add-on enabled", ok, addon)
    api = import_module(addon + ".shared.agent_api")
    journal = import_module(addon + ".shared.error_journal").journal_path()
    audit = os.path.join(os.path.dirname(journal), "agent_calls.jsonl")
    audit_before = sum(1 for _ in open(audit, encoding="utf-8")) if os.path.exists(audit) else 0
    os.environ.pop("CM_AGENT_WORKDIR", None)
    bpy.ops.wm.read_homefile(use_empty=True)

    work = os.path.join(out, "work")
    os.makedirs(work, exist_ok=True)
    src = os.path.join(work, "copy.gml")
    shutil.copyfile(os.path.join(BD, "buildings_lod3_citygml_3_0.gml"), src)

    # ------------------------------------------------------------------ refusals
    check("bad JSON refused", call(None, raw="{nope")["error_code"] == "BAD_REQUEST")
    check("wrong schema refused", call(None, raw=json.dumps({"schema": "x", "command": "inspect"}))["error_code"]
          == "BAD_REQUEST")
    check("unknown command refused (repairs are not offered)", call("repair", {})["error_code"] == "UNKNOWN_COMMAND")
    check("unknown argument refused", call("inspect", {"tolerance": 1})["error_code"] == "BAD_REQUEST")
    check("mistyped argument refused", call("delete_feature", {"gml_id": 5})["error_code"] == "BAD_REQUEST")
    r = call("import", {"path": src})
    check("files off without CM_AGENT_WORKDIR: import refused", r["error_code"] == "FILES_DISABLED", r["message"])
    r = call("delete_feature", {"gml_id": "x"})
    check("no change before a working copy exists", r["error_code"] == "NOT_A_WORKING_COPY", r["message"])
    check("inspect runs on any scene", call("inspect")["ok"])

    os.environ["CM_AGENT_WORKDIR"] = work
    elsewhere = os.path.join(out, "outside.gml")
    shutil.copyfile(src, elsewhere)
    codes = [call("import", {"path": elsewhere})["error_code"], call("import", {"path": "work/copy.gml"})["error_code"],
             call("import", {"path": os.path.join(work, "..", "outside.gml")})["error_code"]]
    open(os.path.join(work, "note.txt"), "w").close()
    codes.append(call("import", {"path": os.path.join(work, "note.txt")})["error_code"])
    check("outside, relative, '..' out of the folder and non-.gml paths refused", codes == ["PATH_REFUSED"] * 4,
          str(codes))

    # ------------------------------------------------------------------ working copy
    own = bpy.data.objects.new("users_own_object", None)
    r = call("import", {"path": src})
    check("import does not clear a scene that holds the user's own object", r["error_code"] == "BAD_REQUEST"
          and "users_own_object" in bpy.data.objects, r["message"])
    bpy.data.objects.remove(own)
    jobs = import_module(addon + ".common.background_job")
    refusal, jobs.refusal = jobs.refusal, lambda: "a job is running"
    r = call("import", {"path": src})
    jobs.refusal = refusal
    check("BUSY while a job runs", r["error_code"] == "BUSY", r["message"])
    r = call("import", {"path": src})
    check("import of the work-folder copy", r["ok"], r["message"])
    off = import_module(addon + ".shared.shell_closure")._file_offset()
    info = call("inspect")
    cands = [(f["area"], s["gml_id"], f["index"], f["frame"]) for b in info["buildings"] for s in b["surfaces"]
             for f in s["faces"] if f.get("can_host") and f.get("frame") and f["frame"]["width"] >= 4
             and f["frame"]["height"] >= 4 and f["area"] >= 0.98 * f["frame"]["width"] * f["frame"]["height"]]
    check("a rectangular host face >= 4 x 4 m", bool(cands))
    _a, wid, face, fr = max(cands)
    corners = rect_corners(fr, off)
    check("the corners sit at a real northing", abs(corners[0][1]) > 5.0e6, str(corners[0]))
    r = call("add_opening_from_corners", {"corners": corners, "kind": "Window", "source": "agent_call_test",
                                          "extras": {"derived_source": "detector"}})
    check("add_opening_from_corners through the operator", r["ok"] and r["wall_id"] == wid,
          f"{r.get('error_code')} {r.get('message')}")
    check("corners within 1 mm (doubles before Vectors)", r.get("corner_error_m", 1) <= 1e-3, str(r.get("corner_error_m")))
    win = r["created"][0]
    ring_faces = import_module(addon + ".shared.ring_opening_sync").wall_interior_ring_faces
    rings = len(list(ring_faces(api.find_object(wid))))
    r = call("export", {"path": src})
    check("export onto the working copy's source refused", r["error_code"] == "PATH_REFUSED", r.get("message"))
    r = call("export", {"path": elsewhere.replace("outside", "outside2")})
    check("export outside the work folder refused", r["error_code"] == "PATH_REFUSED", r.get("message"))
    target = os.path.join(work, "with_window.gml")
    r = call("export", {"path": target, "version": "3.0"})
    check("export into the work folder, XSD valid", r["ok"] and r["export"].get("xsd") == "valid", r.get("message"))
    text = open(target, encoding="utf-8").read()
    check("the exported window carries its provenance", "placement_source" in text and "agent_call_test" in text)
    r = call("delete_feature", {"gml_id": win})
    check("delete_feature closes the hole", r["ok"] and len(list(ring_faces(api.find_object(wid)))) == rings - 1,
          r.get("message"))
    r = call("validate", {"citydoctor": False})
    check("validate through the operator", r["ok"] and "buildings" in r, r.get("message"))

    # ------------------------------------------------------------------ same function, headless form
    d = api.add_opening_from_corners(corners, kind="Window")
    check("headless add_opening_from_corners: same face, within 1 mm", d["ok"] and d["wall_id"] == wid
          and d["face"] == face and d["corner_error_m"] <= 1e-3, f"{d.get('message')} {d.get('corner_error_m')}")
    far = [[c[0], c[1] + 500.0, c[2]] for c in corners]
    check("corners on no wall refused", api.add_opening_from_corners(far)["error_code"] == "BAD_FACE")

    lines = sum(1 for _ in open(audit, encoding="utf-8")) if os.path.exists(audit) else 0
    check("every operator call is one audit line", lines - audit_before == N, f"{lines - audit_before} lines, {N} calls")

    print("ALL PASS" if not FAILURES else f"FAILED: {len(FAILURES)}")
    sys.exit(1 if FAILURES else 0)


main()
