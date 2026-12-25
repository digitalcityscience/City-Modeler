"""Close an open building shell with closure surfaces (CityDoctor ``GE_S_NOT_CLOSED``).

A shell polygon edge that no neighbour uses in the opposite direction is a boundary edge. The boundary edges of a
shell form loops (a hole under a dormer or balcony, a missing ground face, a gap between two roof parts). Each loop
is filled by planar polygons traversed in the opposite direction (one when the loop is planar, else see
``shell_redraw.segment_fill``), so the solid becomes watertight and keeps its outward
normals. CityGML has a surface type for exactly this: ``ClosureSurface`` ("a virtual surface that closes the solid
where an installation or a part is attached"). A horizontal loop on the building's lowest level facing down becomes a
``GroundSurface``.

What it does NOT do (it reports these instead): edges used twice in the same direction (duplicate or flipped
polygons), loops that are only a T-junction (zero area; use "Weld T-Junctions" first), and chains that do not close.

The loops are read from the file the exporter writes (``geometry_checks``), the same coordinates CityDoctor sees; the
new polygons are written back as one ``ClosureSurface`` object per building, in scene coordinates (file coordinate
minus the scene origin), so a later export writes them exactly.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict

import bpy
from mathutils import Vector

from . import geometry_checks as gc
from ..common.builder_support.scene_build import held_build
from .object_helpers import descendants_of, hierarchy_changed, parent_now

MIN_AREA_M2 = 2e-6        # the exporter refuses polygons of 1e-6 m2 or less (CM-004); a smaller gap stays open and is reported
MIN_WIDTH_M = 3e-3       # a loop narrower than this (2 * area / longest edge) is a T-junction gap, not a hole
PLANAR_TOL_M = 0.01       # a loop within 1 cm of its plane is one polygon, else it is triangulated
GROUND_BAND_M = 0.3


# ------------------------------------------------------------------ boundary and loops
def _nz(ring):
    """Newell normal of a ring as a tuple (plain floats: file coordinates do not fit float32)."""
    nx = ny = nz = 0.0
    for (x1, y1, z1), (x2, y2, z2) in zip(ring, ring[1:] + ring[:1]):
        nx += (y1 - y2) * (z1 + z2)
        ny += (z1 - z2) * (x1 + x2)
        nz += (x1 - x2) * (y1 + y2)
    return nx, ny, nz


def _hole_against(exterior, hole):
    """The hole ring turned opposite to its exterior ring (files often write holes in the exterior's direction)."""
    a, b = _nz(exterior), _nz(hole)
    return hole[::-1] if a[0] * b[0] + a[1] * b[1] + a[2] * b[2] > 0 else hole


def shell_rings(bldg):
    """Every ring of the shell, oriented as a solid needs: exterior rings as written, holes opposite to their
    exterior, fillings' rings as written."""
    rings = []
    for s in bldg["surfaces"]:
        for p in s["polygons"]:
            if len(p["exterior"]) >= 3:
                rings.append(p["exterior"])
                rings.extend(_hole_against(p["exterior"], h) for h in p["interiors"] if len(h) >= 3)
        for f in s["fillings"]:
            rings.extend(fp["exterior"] for fp in f["polygons"] if len(fp["exterior"]) >= 3)
    return rings


def boundary_edges(rings):
    """``(edges, points, bad)``: directed boundary edges ``(a, b)`` (used once more than their reverse), the
    point for every key, and the number of edges used twice in the same direction (not closable here)."""
    uses = Counter()
    points = {}
    for ring in rings:
        keys = []
        for p in ring:
            k = gc._key(p)
            points.setdefault(k, p)
            keys.append(k)
        for a, b in zip(keys, keys[1:] + keys[:1]):
            if a != b:
                uses[(a, b)] += 1
    edges, bad = [], 0
    for (a, b), n in uses.items():
        extra = n - uses.get((b, a), 0)
        if extra == 1:
            edges.append((a, b))
        elif extra > 1:
            bad += 1
    return edges, points, bad


def loops_from_edges(edges):
    """Simple cycles of the closing direction (every boundary edge reversed). ``(loops, left_over_edges)``;
    a loop is a list of keys. Walks the edge graph and cuts a cycle off as soon as a vertex repeats."""
    out = defaultdict(list)
    for a, b in edges:
        out[b].append(a)  # the closure polygon runs b -> a
    loops, stuck = [], []
    for start in list(out):
        while out[start]:
            path, pos = [start], {start: 0}
            cur = start
            while True:
                if not out[cur]:
                    stuck.extend(zip(path, path[1:]))
                    path = []
                    break
                nxt = out[cur].pop()
                if nxt in pos:
                    i = pos[nxt]
                    cyc = path[i:]
                    if len(cyc) >= 3:
                        loops.append(cyc)
                    for k in path[i + 1:]:
                        del pos[k]
                    path = path[:i + 1]
                    cur = nxt
                    if len(path) == 1 and not out[cur]:
                        break
                    continue
                pos[nxt] = len(path)
                path.append(nxt)
                cur = nxt
    return loops, stuck


def _newell(pts):
    n = Vector()
    for a, b in zip(pts, pts[1:] + pts[:1]):
        n.x += (a.y - b.y) * (a.z + b.z)
        n.y += (a.z - b.z) * (a.x + b.x)
        n.z += (a.x - b.x) * (a.y + b.y)
    return n


def _plane_dev(pts, n):
    c = sum(pts, Vector()) / len(pts)
    return max(abs((p - c).dot(n)) for p in pts)


def fill_polygons(loop_points, zmin, min_width=MIN_WIDTH_M):
    """``([(surface type, [points])], kind)`` for one loop: one polygon when planar, else one polygon on the plane
    that holds the most corners plus planar polygons for the rest (``shell_redraw.segment_fill``). The geometry is
    evaluated relative to the loop's first point (absolute UTM coordinates do not fit mathutils' float32), the
    returned points are the original file coordinates, so they match their neighbours' corners exactly."""
    ref = loop_points[0]
    pts = [Vector((p[0] - ref[0], p[1] - ref[1], p[2] - ref[2])) for p in loop_points]
    nv = _newell(pts)
    area = nv.length / 2.0
    longest = max((a - b).length for a, b in zip(pts, pts[1:] + pts[:1]))
    if area < MIN_AREA_M2 or (longest > 0 and 2.0 * area / longest < min_width):
        return [], "sliver"  # CityDoctor calls a ring this narrow self-intersecting: weld it instead (T-junction)
    n = nv.normalized()
    zhi = max(p[2] for p in loop_points)
    ground = n.z < -0.95 and zhi - zmin < GROUND_BAND_M
    stype = "GroundSurface" if ground else "ClosureSurface"
    if _plane_dev(pts, n) <= PLANAR_TOL_M:
        return [(stype, list(loop_points))], "polygon"
    from .shell_redraw import segment_fill
    return [(stype, [loop_points[i] for i in piece]) for piece in segment_fill(pts)], "pieces"


DP_MAX = 70


def _tri_area(a, b, c):
    return (b - a).cross(c - a).length / 2.0


def _triangulate_3d(pts):
    """Triangles ``(i, j, k)`` (indices into ``pts``, in loop order, so the winding follows the loop) of a skew
    polygon, without projecting it to a plane: minimum total area by dynamic programming (``DP_MAX`` corners), else
    greedy ear removal of the smallest ear. A zero-area triangle (three collinear corners) is avoided when possible."""
    n = len(pts)
    if n <= 3:
        return [(0, 1, 2)] if n == 3 else []
    big = 1e9
    if n <= DP_MAX:
        cost = [[0.0] * n for _ in range(n)]
        cut = [[0] * n for _ in range(n)]
        for span in range(2, n):
            for a in range(0, n - span):
                b = a + span
                best, bk = None, a + 1
                for k in range(a + 1, b):
                    ar = _tri_area(pts[a], pts[k], pts[b])
                    c = cost[a][k] + cost[k][b] + (ar if ar > 1e-6 else big)
                    if best is None or c < best:
                        best, bk = c, k
                cost[a][b], cut[a][b] = best, bk
        out, stack = [], [(0, n - 1)]
        while stack:
            a, b = stack.pop()
            if b - a < 2:
                continue
            k = cut[a][b]
            out.append((a, k, b))
            stack += [(a, k), (k, b)]
        return out
    idx = list(range(n))
    out = []
    while len(idx) > 3:
        m = len(idx)
        best = min(range(m), key=lambda t: _tri_area(pts[idx[t - 1]], pts[idx[t]], pts[idx[(t + 1) % m]])
                   if _tri_area(pts[idx[t - 1]], pts[idx[t]], pts[idx[(t + 1) % m]]) > 1e-6 else big)
        out.append((idx[best - 1], idx[best], idx[(best + 1) % m]))
        del idx[best]
    out.append((idx[0], idx[1], idx[2]))
    return out


def plan_closure(bldg, min_width=MIN_WIDTH_M):
    """Everything needed to close ``bldg`` (a ``geometry_checks`` building dict):
    ``{"polygons": [(type, points)], "loops": n, "slivers": n, "thin": [points of each slit], "stuck": n,
    "doubled": n}``."""
    rings = shell_rings(bldg)
    edges, points, doubled = boundary_edges(rings)
    loops, stuck = loops_from_edges(edges)
    zs = [p[2] for r in rings for p in r]
    zmin = min(zs) if zs else 0.0
    polys, thin = [], []
    for loop in loops:
        pts = [points[k] for k in loop]
        made, kind = fill_polygons(pts, zmin, min_width)
        if kind == "sliver":
            thin.append(pts)
        polys.extend(made)
    return {"polygons": polys, "loops": len(loops), "slivers": len(thin), "thin": thin, "stuck": len(stuck),
            "doubled": doubled, "open_edges": len(edges)}


# ------------------------------------------------------------------ scene objects
def _template_surface(root):
    from .ring_opening_sync import is_boundary_surface
    for o in [root, *descendants_of(root)]:
        if o.type == 'MESH' and is_boundary_surface(o) and str(o.get("cgml3_feature")) in (
                "WallSurface", "RoofSurface", "GroundSurface"):
            return o
    return None


def _file_offset():
    """The scene origin as python floats (a mathutils Vector would round it to float32)."""
    from . import georef as gr
    w = gr.world()
    if w and all(k in w for k in (gr.X_ORIGIN, gr.Y_ORIGIN, gr.Z_ORIGIN)):
        return (float(w[gr.X_ORIGIN]), float(w[gr.Y_ORIGIN]), float(w[gr.Z_ORIGIN]))
    return (0.0, 0.0, 0.0)


def check_offset(root, bldg):
    """True when file coordinate = scene coordinate + scene origin for this building (no CRS change, no per-object
    origin): a file point lies within a millimetre of a scene vertex under ``root``."""
    off = _file_offset()
    objs = [o for o in [root, *descendants_of(root)] if o.type == 'MESH' and o.data.vertices]
    ring = next((p["exterior"] for s in bldg["surfaces"] for p in s["polygons"] if p["exterior"]), None)
    if not ring or not objs:
        return False
    fp = Vector(tuple(c - o for c, o in zip(ring[0], off)))
    return any(((o.matrix_world @ v.co) - fp).length < 1e-3 for o in objs for v in o.data.vertices)


def add_closure_objects(root, polygons, note="closure of an open shell (shell_closure.py)"):
    """One ``ClosureSurface`` and one ``GroundSurface`` object under ``root`` holding the new polygons.
    Returns the new objects."""
    from ..modeltyper.citygml import get_surface_color
    from .authoring_core.domain.ids import mint_gml_id
    from .semantic_appearance import get_palette_entry
    tpl = _template_surface(root)
    if tpl is None or not polygons:
        return []
    off = _file_offset()
    made = []
    by_type = defaultdict(list)
    for stype, pts in polygons:
        by_type[stype].append(pts)
    for stype, plist in by_type.items():
        gid = mint_gml_id()
        ms_id = mint_gml_id()
        name = f"{stype}_{gid}"
        mesh = bpy.data.meshes.new(name)
        verts, faces, face_types = [], [], []
        for pts in plist:
            idx = []
            for p in pts:
                idx.append(len(verts))
                verts.append(tuple(c - o for c, o in zip(p, off)))
            faces.append(idx)  # the writer keeps the Blender loop order (checked: reversing makes every edge doubled)
        mesh.from_pydata(verts, [], faces)
        mesh.update()
        mats = []
        for k, pts in enumerate(plist):
            pid, rid = mint_gml_id(), mint_gml_id()
            mat = bpy.data.materials.new(f"{stype}_{pid}")
            mat["SurfaceTyp"] = mat["surface_type"] = mat["Typ"] = stype
            mat["lod"] = str(tpl.get("lod", 3))
            mat["gml_polygon_id"] = pid
            mat["gml_ring_id"] = rid
            mat["con_surface_id"] = gid
            mat["gml_multisurface_id"] = ms_id
            mat["is_multisurface_member"] = True
            mat["app_target_or_uri"] = pid
            mats.append(mat)
            mesh.polygons[k].material_index = k
        obj = bpy.data.objects.new(name, mesh)
        for key in ("cgml_schema_version", "lod"):
            if key in tpl:
                obj[key] = tpl[key]
        obj["cgml3_feature"] = stype
        obj["gml_id"] = gid
        src = str(tpl.get("cgml_source_element") or "")
        obj["cgml_source_element"] = src.replace(str(tpl.get("cgml3_feature")), stype) if src else ""
        obj["cgml_repair_note"] = note
        with held_build() as build:
            build.slots[mesh] = mats
            imported = get_palette_entry(stype)   # beside imported walls a new one must not show as a patch
            build.plain.update(dict.fromkeys(mats, imported.color if imported else get_surface_color(stype, version="3.0")))
            for coll in build.collections_of(tpl):
                build.link(coll, obj)
            parent = parent_now(tpl)
            if parent is not None:  # the corners are scene coordinates already: a moved parent must not shift them
                build.parent(obj, parent, parent.matrix_world.inverted())
            hierarchy_changed()
        made.append(obj)
    return made
