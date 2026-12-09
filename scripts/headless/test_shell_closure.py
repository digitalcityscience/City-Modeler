"""Closing an open building shell (GE_S_NOT_CLOSED) and merging coincident corners on export.

- boundary_edges / loops_from_edges: a box without its top has one loop of four boundary edges; the closure polygon
  runs against the side walls' edges (outward normal), the other way round makes every edge doubled
- a hole ring written in the exterior's direction is turned against it (files do that often)
- a skew loop is triangulated in 3D (no plane projection): n-2 triangles, winding follows the loop
- a loop of zero area (a T-junction) is a sliver, not a polygon
- coord_snap.snap_tree: corners 1e-6 m apart become one text, corners 1 m apart stay
- agent_api.repair(GE_S_NOT_CLOSED_FILL) is a known repair code, a bad code still raises

Usage (isolated profile, see tickets/README.md):
  blender -b --factory-startup --python-use-system-env --python-exit-code 1 \\
      --python scripts/headless/test_shell_closure.py
"""
import os
import sys
from importlib import import_module
from xml.etree import ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))
sys.path.insert(0, HERE)

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402
from test_b24_header_tool_strip import check, FAILURES  # noqa: E402

# A 2 x 2 x 1 box, file-style coordinates (UTM scale), polygons wound counter-clockwise seen from outside.
X0, Y0, Z0 = 565000.0, 5934000.0, 10.0
A, B, C, D = (X0, Y0, Z0), (X0 + 2, Y0, Z0), (X0 + 2, Y0 + 2, Z0), (X0, Y0 + 2, Z0)
A2, B2, C2, D2 = (X0, Y0, Z0 + 1), (X0 + 2, Y0, Z0 + 1), (X0 + 2, Y0 + 2, Z0 + 1), (X0, Y0 + 2, Z0 + 1)
GROUND = [A, D, C, B]
WALLS = [[A, B, B2, A2], [B, C, C2, B2], [C, D, D2, C2], [D, A, A2, D2]]
ROOF = [A2, B2, C2, D2]


def building(polys):
    return {"type": "Building", "solid": True,
            "surfaces": [{"type": "WallSurface", "id": f"s{i}", "fillings": [],
                          "polygons": [{"id": f"p{i}", "exterior": p, "interiors": []}]}
                         for i, p in enumerate(polys)]}


def main():
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    sc = import_module(addon + ".shared.shell_closure")
    cs = import_module(addon + ".shared.coord_snap")
    api = import_module(addon + ".shared.agent_api")

    closed = building([GROUND, *WALLS, ROOF])
    edges, _pts, bad = sc.boundary_edges(sc.shell_rings(closed))
    check("a closed box has no boundary edge", not edges and not bad, f"{len(edges)} {bad}")

    open_box = building([GROUND, *WALLS])
    plan = sc.plan_closure(open_box)
    check("box without a roof: one loop, 4 open edges, one polygon", plan["loops"] == 1 and plan["open_edges"] == 4
          and len(plan["polygons"]) == 1, str({k: v for k, v in plan.items() if k != "polygons"}))
    stype, pts = plan["polygons"][0]
    nz = sc._nz(pts)[2]
    check("the closure faces up (outward), type ClosureSurface", nz > 0 and stype == "ClosureSurface", f"{nz} {stype}")
    again = building([GROUND, *WALLS, pts])
    check("with the closure the box is closed and nothing is doubled",
          not sc.boundary_edges(sc.shell_rings(again))[0] and sc.boundary_edges(sc.shell_rings(again))[2] == 0)

    open_floor = building(WALLS + [ROOF])
    plan = sc.plan_closure(open_floor)
    check("box without a floor: the closure is a GroundSurface facing down",
          len(plan["polygons"]) == 1 and plan["polygons"][0][0] == "GroundSurface" and sc._nz(plan["polygons"][0][1])[2] < 0)

    # a hole written in the exterior's direction is turned against it
    wall = {"type": "WallSurface", "id": "w", "fillings": [], "polygons": [{
        "id": "p", "exterior": [A, B, B2, A2],
        "interiors": [[(X0 + .5, Y0, Z0 + .25), (X0 + 1.5, Y0, Z0 + .25), (X0 + 1.5, Y0, Z0 + .75), (X0 + .5, Y0, Z0 + .75)]]}]}
    rings = sc.shell_rings({"surfaces": [wall]})
    check("hole ring is turned against its exterior", sc._nz(rings[0]) != sc._nz(rings[1]) and
          (sc._nz(rings[0])[1] * sc._nz(rings[1])[1] < 0))

    # a skew loop: 3D triangulation, n - 2 triangles, winding follows the loop
    from mathutils import Vector
    skew = [Vector(p) for p in ((0, 0, 0), (2, 0, 0.3), (2, 2, 0), (0, 2, 0.3), (-0.5, 1, 0.1))]
    tris = sc._triangulate_3d(skew)
    check("skew pentagon -> 3 triangles", len(tris) == 3, str(tris))
    check("triangle corners keep the loop order", all(a < b < c for a, b, c in tris), str(tris))

    # a collinear loop (T-junction) has no area
    made, kind = sc.fill_polygons([(X0, Y0, Z0), (X0 + 2, Y0, Z0), (X0 + 1, Y0, Z0)], Z0)
    check("zero-area loop is a sliver", kind == "sliver" and not made, kind)

    # corner merge
    root = ET.fromstring('<a xmlns:gml="http://www.opengis.net/gml/3.2">'
                         '<gml:posList srsDimension="3">1 2 3 4 5 6</gml:posList>'
                         '<gml:posList srsDimension="3">1.000001 2 3 7 8 9</gml:posList>'
                         '<gml:posList srsDimension="3">1.5 2 3 4 5 6.000002</gml:posList></a>')
    res = cs.snap_tree(root, 1e-4)
    texts = [e.text for e in root]
    check("corners 1e-6 apart become one text, 1 m apart stay",
          texts[1].split()[:3] == texts[0].split()[:3] == ["1", "2", "3"] and texts[2].split()[:3] == ["1.5", "2", "3"]
          and texts[2].split()[3:] == ["4", "5", "6"] and res["moved"] == 2, f"{texts} {res}")

    # error codes (a command returns the error, it does not raise)
    bad = api.repair("nothing", "NOPE")
    res = api.repair("nothing", "GE_S_NOT_CLOSED_FILL")
    check("unknown code is refused, GE_S_NOT_CLOSED_FILL is known (NOT_FOUND for a missing building)",
          bad.get("error_code") == "BAD_ARGUMENT" and res.get("error_code") == "NOT_FOUND", f"{bad} {res}")

    if FAILURES:
        raise SystemExit(f"{len(FAILURES)} failed")
    print("ALL OK")


main()
