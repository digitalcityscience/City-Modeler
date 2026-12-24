"""Copy Agent Prompt: the last checks as a prompt for a local agent (Blender MCP).

A georeferenced authored building (Hamburg, EPSG:25832) with a wall removed (open shell) and one bent
face (non-planar): Check Geometry + Check Planarity, then the prompt of one finding, one building and
all of them must name the Blender object and the gml:id, the open edges / faces, the location (CRS
bbox, lat/lon in Hamburg), the session and the agent API import, and the knowledge base's guidance.
In background mode the clipboard is not reliable: the Text block is read.

Usage (isolated profile, see tickets/README.md):
  bash scripts/headless/run_regression.sh <out> test_agent_prompt.py
"""
import json
import os
import sys
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))
sys.path.insert(0, HERE)

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled, footprint  # noqa: E402
from test_b24_header_tool_strip import check, FAILURES  # noqa: E402


def prompt(**kw):
    r = bpy.ops.cgml.copy_agent_prompt(**kw)
    t = bpy.data.texts.get("city_modeler_agent_prompt")
    return r, (t.as_string() if t else "")


def main():
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    api = import_module(addon + ".shared.agent_api")
    gr = import_module(addon + ".shared.georef")
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    w = gr.georef_world(bpy.context.scene)
    w[gr.CRS] = "EPSG:25832"
    for k, v in ((gr.X_ORIGIN, 565000.0), (gr.Y_ORIGIN, 5934000.0), (gr.Z_ORIGIN, 10.0)):
        gr.set_world_float(w, k, v)

    r, _ = prompt(scope='ALL')
    check("nothing checked yet: cancelled", r == {'CANCELLED'})

    bpy.ops.cgml.building_new(points=footprint(width=12.0, depth=8.0))
    bid = str(bpy.context.active_object["gml_id"])
    walls = [s for s in api.inspect(bid)["buildings"][0]["surfaces"] if s["type"] == "WallSurface"]
    bpy.data.objects.remove(api.find_object(walls[0]["gml_id"]))
    bent = api.find_object(walls[1]["gml_id"])
    face = next(p for p in bent.data.polygons if len(p.vertices) >= 4)
    bent.data.vertices[face.vertices[0]].co += face.normal * 0.05
    for o in bpy.context.scene.objects:
        o.select_set(False)
    bpy.ops.cgml.check_geometry()
    rows = import_module(addon + ".ops.validation").last_rows(bpy.context.scene) or []
    check("check found findings on the building", any(r["building"] == bid for r in rows), str(rows)[:200])

    i_open = next((i for i, r in enumerate(rows) if r["code"] in ("GE_S_NOT_CLOSED", "CGML_SHELL_OPEN")), None)
    r, text = prompt(scope='ROW', index=i_open if i_open is not None else 0)
    check("ROW: copied", r == {'FINISHED'} and text)
    check("ROW: gml:id and the finding code", f"Building `{bid}`" in text and f"**{rows[i_open or 0]['code']}**" in text)
    check("ROW: agent API import with this add-on's module", f'import_module("{addon}.shared.agent_api")' in text)
    check("ROW: session (Blender version, CRS, origin)", bpy.app.version_string in text and "EPSG:25832" in text
          and "565000.000" in text)
    check("ROW: open edges in CRS coordinates and Blender vertex indices",
          "Open edges (CRS)" in text and "vertex indices" in text, text[:2000])
    check("ROW: lat/lon in Hamburg and a map link", "Centre lat/lon 53." in text and "openstreetmap.org" in text)
    check("ROW: knowledge base guidance", "Knowledge base:" in text and "Next step (catalog)" in text)
    check("ROW: the rules (never api.repair, review later)", "Never: `api.repair`" in text and "Changes to Review" in text)
    objs = [o for o in bpy.context.scene.objects if str(o.get("gml_id") or "") == bid]
    check("ROW: the building's Blender object is named", objs and f"`{objs[0].name}`" in text)

    r, text = prompt(scope='BUILDING', building=bid)
    n_rows = sum(1 for x in rows if x["building"] == bid)
    check("BUILDING: every finding of the building", r == {'FINISHED'} and text.count("- **") == n_rows,
          f"{text.count('- **')} vs {n_rows}")

    check("never tried: no such line", "Already tried" not in text)
    fc = import_module(addon + ".shared.finding_catalog")
    code = rows[i_open or 0]["code"]
    for attempt, gid in (("INC-mine", bid), ("INC-other", "some_other_building")):
        fc.review_event(attempt, "NOT_ATTEMPTED", "test", building_id=gid, finding_code=code, repair=None, note="x")
    r, text = prompt(scope='ALL')
    check("an earlier attempt on this building is in the prompt, another building's is not",
          "Already tried 2" in text and "INC-mine" in text and "INC-other" not in text, text[-1500:])

    bpy.ops.cgml.check_planarity()
    rec = json.loads(bpy.context.scene.get("cgml_last_planarity", "{}"))
    check("Check Planarity keeps its result for the prompt", any(e["object"] == bent.name for e in rec.get("objects", [])),
          str(rec)[:200])
    r, text = prompt(scope='ALL')
    check("ALL: geometry rows and Check Planarity faces", r == {'FINISHED'} and "Not planar (Check Planarity)" in text
          and f"object `{bent.name}` face indices" in text, text[-1500:])
    print("----- example prompt (scope ALL) -----\n" + text + "----- end -----")
    check("ALL: says when both checks ran", "geometry checked 2" in text and "planarity checked 2" in text)

    sc = bpy.context.scene
    old = dict(json.loads(sc["cgml_last_planarity"]), time="2000-01-01 00:00:00")
    sc["cgml_last_planarity"] = json.dumps(old)
    r, text = prompt(scope='ALL')
    check("ALL: a newer geometry check replaces the older planarity result",
          "Not planar (Check Planarity)" not in text and "planarity checked" not in text, text[-800:])
    bpy.ops.cgml.clear_findings()
    check("Clear Findings forgets the planarity result too",
          "cgml_last_planarity" not in sc and prompt(scope='ALL')[0] == {'CANCELLED'})

    print("FAILED:" if FAILURES else "ALL OK", FAILURES)
    if FAILURES:
        raise SystemExit(1)


main()
