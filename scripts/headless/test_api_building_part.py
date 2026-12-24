"""agent_api takes a BuildingPart id in the geometry check / repair commands (the id "Copy Agent Prompt" gives).

Old code: validate / findings_file / repair answered NOT_A_BUILDING for a part, and findings_file for the parent
Building wrote 0 findings although its part had one.

Usage: run_regression.sh <out_dir> test_api_building_part.py
"""
import json
import os
import sys
import tempfile
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled, footprint  # noqa: E402

ok, ADDON = ensure_addon_enabled()
assert ok, ADDON
API = import_module(ADDON + ".shared.agent_api")
build_lod1 = import_module(ADDON + ".ops.building_authoring").build_lod1

for o in list(bpy.data.objects):
    bpy.data.objects.remove(o)
bpy.ops.cgml.building_new(points=footprint(width=10.0, depth=8.0))
building = bpy.context.active_object
bid = str(building["gml_id"])
part = build_lod1(bpy.context, json.loads(footprint(width=6.0, depth=6.0, centre=(20.0, 0.0, 0.0))), 6.0,
                  name="BuildingPart", parent=building)
pid = str(part["gml_id"])
roof = next(o for o in part.children_recursive if o.get("cgml3_feature") == "RoofSurface")
bpy.data.objects.remove(roof)  # the part's shell is now open

r = API.validate([pid])
assert r["ok"] and list(r["buildings"]) == [pid] and r["buildings"][pid]["checks"], r
r = API.validate([bid])
assert r["ok"] and set(r["buildings"]) == {bid, pid}, r

tmp = tempfile.mkdtemp()
for gid in (pid, bid):
    r = API.findings_file(gid, os.path.join(tmp, gid + ".json"), citydoctor=False)
    assert r["ok"] and r["report"]["open"] >= 1, r
assert any(f.get("ids", {}).get("building") == pid for f in r["report"]["findings"]), r["report"]

r = API.add_balcony(pid, (20.0, 3.0, 3.0), (0.0, 1.0, 0.0))
assert r["error_code"] == "NOT_A_BUILDING", r  # authoring commands stay top-level only

r = API.repair(pid, "GE_S_NOT_CLOSED_FILL")
assert r["ok"] and r["after"] == 0 and r["before"] > 0, r
r = API.validate([pid])
assert r["ok"] and not r["buildings"][pid]["checks"], r
print("PASS test_api_building_part")
