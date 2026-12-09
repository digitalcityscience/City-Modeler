"""Closing an open building shell (GE_S_NOT_CLOSED) and merging coincident corners on export.

- boundary_edges / loops_from_edges: a box without its top has one loop of four boundary edges; the closure polygon
  runs against the side walls' edges (outward normal), the other way round makes every edge doubled
- a hole ring written in the exterior's direction is turned against it (files do that often)
- a skew loop is triangulated in 3D (no plane projection): n-2 triangles, winding follows the loop
- shell_redraw.segment_fill: a stair-house roof hole between stepped walls is ONE polygon on the roof plane plus one
  vertical triangle per step, closed, planar, no new corner; a bow-tie ring is recognised as touching itself
- a loop of zero area (a T-junction) is a sliver, not a polygon
- coord_snap.snap_tree: corners 1e-6 m apart become one text, corners 1 m apart stay
- agent_api.repair(GE_S_NOT_CLOSED_FILL / GE_REDRAW) are known repair codes, a bad code still raises
- finding_catalog.json: its repairs exist, the panel's codes are explained, a refused repair carries advice
- geometry_repair.rehost_openings: a door in the wrong wall moves to the wall whose notch it fills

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

    # a stair-house roof between stepped walls: one roof polygon, one vertical triangle per step
    sr = import_module(addon + ".shared.shell_redraw")
    side = [(0, 0, 0)]
    for k in range(5):
        side += [(2 * k + 2, 0, k), (2 * k + 2, 0, k + 1)]
    loop = side + [(10, 4, 5), (0, 4, 0)]
    pts = [Vector(p) for p in loop]
    pieces = sr.segment_fill(pts)
    used = {}
    for pc in pieces:
        for a, b in zip(pc, pc[1:] + pc[:1]):
            used[(a, b)] = used.get((a, b), 0) + 1
    n = len(loop)
    border = {(i, (i + 1) % n) for i in range(n)}
    closed_patch = all(used.get(e) == 1 for e in border) and all(
        used.get((b, a)) == 1 for (a, b) in used if (a, b) not in border)
    check("stepped roof hole -> 1 roof polygon of 8 corners + 5 step triangles, closed, planar, no new corner",
          len(pieces) == 6 and max(len(p) for p in pieces) == 8 and closed_patch and len(pts) == n
          and all(sr.deviation([pts[i] for i in p]) <= sr.FILL_TOL_M for p in pieces), str(pieces))
    bow = [Vector(p) for p in ((0, 0, 0), (4, 3, 2), (4, 0, 2), (0, 3, 0))]
    square = [Vector(p) for p in ((0, 0, 0), (4, 0, 2), (4, 3, 2), (0, 3, 0))]
    check("a bow-tie ring touches itself, a square does not",
          sr.ring_touches_itself(bow) and not sr.ring_touches_itself(square))
    made, kind = sc.fill_polygons([tuple(c + o for c, o in zip(p, (X0, Y0, Z0))) for p in loop], Z0)
    check("fill_polygons uses the same pieces for a skew hole", kind == "pieces" and len(made) == 6, f"{kind} {len(made)}")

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
    red = api.repair("nothing", "GE_REDRAW")
    check("unknown code is refused, GE_S_NOT_CLOSED_FILL and GE_REDRAW are known (NOT_FOUND for a missing building)",
          bad.get("error_code") == "BAD_ARGUMENT" and res.get("error_code") == "NOT_FOUND"
          and red.get("error_code") == "NOT_FOUND", f"{bad} {res} {red}")

    # the finding catalog: every repair it names exists, every finding the panel lists has an entry
    fc = import_module(addon + ".shared.finding_catalog")
    vf = import_module(addon + ".shared.validation_findings")
    check("every repair code in finding_catalog.json is an agent_api repair",
          set(fc.fixes().values()) <= set(api.REPAIR_CODES), str(fc.fixes()))
    check("the panel's own check codes and the common CityDoctor codes are explained",
          all(fc.finding(c) for c in [*vf.LABELS, "SE_BS_UNFRAGMENTED", "GE_S_SELF_INTERSECTION",
                                       "GE_S_NON_MANIFOLD_EDGE", "GE_P_INTERIOR_DISCONNECTED"]))
    check("a refused repair carries advice", (res.get("advice") or {}).get("do") is not None, str(res))
    rows = vf.rows({"buildings": {"b": {"details": {}, "citydoctor": {"SE_BS_UNFRAGMENTED": 2}}}})
    check("a CityDoctor row is labelled with the catalog title", rows[0]["label"] == "CityDoctor: Bent surface",
          rows[0]["label"])

    # Relink Openings: a door written into the wrong wall moves to the wall whose notch it fills
    gr = import_module(addon + ".shared.geometry_repair")
    root = bpy.data.objects.new("bldg", None)
    bpy.context.scene.collection.objects.link(root)

    def mesh_obj(name, verts, faces, feature):
        me = bpy.data.meshes.new(name)
        me.from_pydata(verts, [], faces)
        ob = bpy.data.objects.new(name, me)
        bpy.context.scene.collection.objects.link(ob)
        ob["cgml3_feature"], ob["gml_id"] = feature, name
        return ob
    wall_a = mesh_obj("wall_a", [(0, 0, 0), (1, 0, 0), (1, 0, 2), (0, 0, 2)], [(0, 1, 2, 3)], "WallSurface")
    wall_b = mesh_obj("wall_b", [(5, 0, 0), (6, 0, 0), (6, 0, 2), (5, 0, 2)], [(0, 1, 2, 3)], "WallSurface")
    door = mesh_obj("door", [(x, y, z) for y in (-0.02, 0.02) for (x, z) in ((0, 0), (1, 0), (1, 2), (0, 2))],
                    [(0, 1, 2, 3), (4, 7, 6, 5)], "DoorSurface")
    for ob in (wall_a, wall_b):
        ob.parent = root
    door.parent = wall_b
    door["filling_parent_surface_id"] = "wall_b"
    moved = gr.rehost_openings(root)
    check("a door 2 cm off its notch wall (imported prism) moves there from the wrong wall, its link follows",
          moved == 1 and door.parent is wall_a and door["filling_parent_surface_id"] == "wall_a",
          f"{moved} {door.parent.name}")
    check("a door already in its wall stays", gr.rehost_openings(root) == 0)

    if FAILURES:
        raise SystemExit(f"{len(FAILURES)} failed")
    print("ALL OK")


main()
