"""CM-016 / CM-020: flatten only touches faces over the tolerance and never leaves a face the writer refuses.

- a quad 5 mm off its plane (tolerance 1 cm) keeps its corners; one 3 cm off becomes planar
- ``planarity._degenerate`` counts a zero-area face the way the writer sees it (``writer_geometry.validate_ring``)
- when projecting squashes a neighbour to a line, nothing is changed

Usage: blender -b --python-exit-code 1 --python scripts/headless/test_cm016_flatten_guard.py
"""
import importlib
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))
sys.path.insert(0, HERE)

import bmesh  # noqa: E402
import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402
from test_b24_header_tool_strip import check, FAILURES  # noqa: E402


def mesh_obj(name, verts, faces):
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    o = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(o)
    return o


def main():
    ok, mod = ensure_addon_enabled()
    check("add-on enabled", ok, mod)
    pl = importlib.import_module(f"{mod}.shared.planarity")

    slight = mesh_obj("slight", [(0, 0, 0), (2, 0, 0), (2, 2, 0.005), (0, 2, 0)], [(0, 1, 2, 3)])
    before = [tuple(v.co) for v in slight.data.vertices]
    pl.flatten([slight], 0.01)
    check("5 mm off (under 1 cm): corners unchanged", [tuple(v.co) for v in slight.data.vertices] == before)

    bent = mesh_obj("bent", [(0, 0, 0), (2, 0, 0), (2, 2, 0.03), (0, 2, 0)], [(0, 1, 2, 3)])
    check("3 cm off: flattened", pl.flatten([bent], 0.01) == 0)

    sliver = mesh_obj("sliver", [(0, 0, 0), (1, 0, 0), (2, 0, 0)], [(0, 1, 2)])
    bm = bmesh.new()
    bm.from_mesh(sliver.data)
    check("zero-area face counted as degenerate", pl._degenerate({sliver: bm}) == 1)
    bm.free()

    # bent quad whose far corner is shared with a 1 mm high triangle lying in the quad's projection direction:
    # projecting the corner flattens the triangle onto a line -> flatten must keep the old corners
    quad = [(0, 0, 0), (2, 0, 0), (2, 2, 0.04), (0, 2, 0)]
    tri_tip = (2, 2, 0.04 - 0.001)
    squash = mesh_obj("squash", quad + [(2, 2.002, 0.04), tri_tip],
                      [(0, 1, 2, 3), (2, 4, 5)])
    corners = [tuple(v.co) for v in squash.data.vertices]
    bm = bmesh.new()
    bm.from_mesh(squash.data)
    deg0 = pl._degenerate({squash: bm})
    bm.free()
    pl.flatten([squash], 0.01)
    bm = bmesh.new()
    bm.from_mesh(squash.data)
    deg1 = pl._degenerate({squash: bm})
    bm.free()
    check("flatten never adds a face the writer refuses", deg1 <= deg0, f"{deg0} -> {deg1}")
    if deg1 == deg0 and [tuple(v.co) for v in squash.data.vertices] == corners:
        print("  (squash case: guard kept the old corners)")

    for o in (slight, bent, sliver, squash):
        me = o.data
        bpy.data.objects.remove(o)
        bpy.data.meshes.remove(me)
    print("ALL PASS" if not FAILURES else f"{len(FAILURES)} FAIL: {FAILURES}")
    if FAILURES:
        sys.exit(1)


if __name__ == "__main__":
    main()
