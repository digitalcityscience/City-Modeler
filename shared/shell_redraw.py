"""Redraw broken shell polygons the way an operator does it in Blender.

An operator who finds a broken polygon does not patch it: they delete it, merge the corners and draw a new planar
polygon on the same outline. The same steps here, with Blender's own mesh operators:

- ``fix_flipped``: a polygon whose edges run the same way as its neighbours' is turned (Flip Normals). CityDoctor sees
  such an edge as used twice in one direction and the shell cannot close.
- ``broken_faces`` / ``redraw_broken``: needle polygons (narrower than ``SLIVER_M``) whose ring touches itself
  (``GE_R_SELF_INTERSECTION``: three corners on a line) are deleted; the shell's weld then puts their corners into
  the neighbour's edge. A polygon bent by more than ``REDRAW_BENT_M`` (flattening would move its corners that far) is
  deleted and redrawn on its outline as planar pieces, keeping its surface type.
- ``planar_pieces``: Fill, Limited Dissolve, Split Non-Planar Faces on one outline: the fewest planar polygons that
  cover it with its own corners. ``shell_closure`` uses it for a skew hole instead of a fan of triangles.
- ``segment_fill``: how an operator closes a skew hole (a missing stair-house roof between stepped wall tops). The
  plane that holds the most corners of the hole is the surface that is missing: ONE polygon on it; the corners off
  that plane (the steps) are closed by their own small planar polygons, recursively; a cut-off run that is only a
  needle joins the big polygon instead. No corner moves, so the
  neighbours stay as they are. There is no aerial image or point cloud here to say how a roof runs over a hole:
  the hole's own corners are the estimate.

A polygon that holds a window or door hole is never deleted (its openings would lose their wall): flatten it instead.
"""
from __future__ import annotations

import math
from collections import Counter

import bmesh
import bpy
from mathutils import Vector

from .object_helpers import descendants_of, hierarchy_changed
from .planarity import best_fit_plane, deviation

PLANAR_TOL_M = 0.01      # CityDoctor's planarity distance
FILL_TOL_M = 0.01        # a corner this near a plane belongs to it (CityDoctor's planarity distance; source corners are
                         # noisy by mm-cm, a stricter value cuts a ramp into needles)
REDRAW_BENT_M = 0.05     # a polygon bent more than this is redrawn as planar pieces, not flattened
MIN_AREA_M2 = 2e-6       # the exporter refuses polygons of 1e-6 m2 or less (CM-004)
RANSAC_TRIES = 3000      # plane candidates for a hole of more than RANSAC_ALL corners
RANSAC_ALL = 30          # up to this many corners every triple is tried
SLIVER_M = 0.005         # a polygon narrower than this (2 * area / longest edge) is a needle: deleted
TOUCH_M = 1e-4           # CityDoctor's minVertexDistance: a corner this near a non-adjacent edge touches it
DISSOLVE_DEG = 5.0       # Limited Dissolve angle; what comes out bent is split again
SPLIT_DEG = 0.5          # Split Non-Planar Faces angle
NOTE_KEY = "cgml_repair_note"
AUTO_CLOSURE_NOTES = ("closure of an open shell",)


# ------------------------------------------------------------------ planar pieces of one outline
def planar_pieces(pts, tol=FILL_TOL_M):
    """Index lists into ``pts`` (a closed outline, mathutils Vectors in loop order): planar polygons that cover the
    outline with its own corners and keep its winding. One polygon when the outline is planar."""
    from .shell_closure import _triangulate_3d
    n = len(pts)
    if n < 3:
        return []
    if deviation(pts) <= tol:
        return [list(range(n))]
    bm = bmesh.new()
    try:
        lay = bm.verts.layers.int.new("i")
        vs = []
        for i, p in enumerate(pts):
            v = bm.verts.new(p)
            v[lay] = i
            vs.append(v)
        for a, b, c in _triangulate_3d(pts):  # Fill
            try:
                bm.faces.new((vs[a], vs[b], vs[c]))
            except ValueError:
                pass
        bm.normal_update()  # Limited Dissolve compares face normals: new faces have none yet
        inner = [e for e in bm.edges if len(e.link_faces) == 2]
        bmesh.ops.dissolve_limit(bm, angle_limit=math.radians(DISSOLVE_DEG), use_dissolve_boundaries=False,
                                 verts=[], edges=inner, delimit=set())
        for _ in range(8):  # Split Non-Planar Faces until every piece is within tol
            bad = [f for f in bm.faces if deviation([v.co for v in f.verts]) > tol]
            if not bad:
                break
            bmesh.ops.connect_verts_nonplanar(bm, angle_limit=math.radians(SPLIT_DEG), faces=bad)
            bm.normal_update()
        bad = [f for f in bm.faces if deviation([v.co for v in f.verts]) > tol]
        if bad:
            bmesh.ops.triangulate(bm, faces=bad)
        out = [[v[lay] for v in f.verts] for f in bm.faces]
        used = {i for f in out for i in f}
        if len(used) != n:  # a corner was dissolved: the neighbour still has it, so keep the plain triangles
            return [list(t) for t in _triangulate_3d(pts)]
        return out
    finally:
        bm.free()


def segment_fill(pts, tol=FILL_TOL_M):
    """Index lists into ``pts`` (a closed outline in loop order): the polygon on the plane that holds the most corners,
    then the cut-off runs of corners off that plane, filled the same way. Every polygon keeps the loop's winding; a
    chord is used once in each direction, so the patch is closed."""
    return _segment(pts, list(range(len(pts))), tol, 0)


def _segment(pts, loop, tol, depth):
    import itertools
    import random
    m = len(loop)
    if m < 3:
        return []
    P = [pts[i] for i in loop]
    if m == 3 or deviation(P) <= tol:
        return [loop] if _area(P) > MIN_AREA_M2 else []
    if depth > 40:
        return [[loop[i] for i in piece] for piece in planar_pieces(P, tol)]
    if m <= RANSAC_ALL:
        triples = itertools.combinations(range(m), 3)
    else:
        rnd = random.Random(m)
        triples = (tuple(rnd.sample(range(m), 3)) for _ in range(RANSAC_TRIES))
    cands = {}
    for a, b, c in triples:
        nrm = (P[b] - P[a]).cross(P[c] - P[a])
        if nrm.length < 1e-6:
            continue
        nrm.normalize()
        inl = tuple(k for k in range(m) if abs((P[k] - P[a]).dot(nrm)) <= tol)
        if len(inl) >= 3 and inl not in cands:
            cands[inl] = _area([P[k] for k in inl])
    # the plane with the most corners whose polygon is a proper ring (a stepped wall's own plane closes through
    # its step corners: that ring touches itself, so the next plane is tried)
    inl = next((list(k) for k, ar in sorted(cands.items(), key=lambda kv: (-len(kv[0]), -kv[1]))
                if ar > MIN_AREA_M2 and not ring_touches_itself([P[i] for i in k])), None)
    if inl is None or len(inl) == m:
        return [[loop[i] for i in piece] for piece in planar_pieces(P, tol)]
    inl = _take_needles(P, inl)
    out = [[loop[k] for k in inl]]
    for k1, k2 in zip(inl, inl[1:] + inl[:1]):
        gap = (k2 - k1) % m
        if gap > 1:
            out += _segment(pts, [loop[(k1 + t) % m] for t in range(gap + 1)], tol, depth + 1)
    return out


def _needle(pts):
    longest = max((a - b).length for a, b in zip(pts, pts[1:] + pts[:1]))
    return longest == 0 or 2.0 * _area(pts) / longest < SLIVER_M


def _take_needles(P, inl):
    """A run of corners cut off by the chosen plane that is only a needle (narrower than ``SLIVER_M``) is not drawn
    on its own (CityDoctor calls such a ring self-intersecting): its corners join the big polygon, which they are
    then within ``SLIVER_M`` of. Skipped when the big polygon would touch itself."""
    m = len(P)
    keep = set(inl)
    for k1, k2 in zip(inl, inl[1:] + inl[:1]):
        gap = (k2 - k1) % m
        run = [(k1 + t) % m for t in range(gap + 1)]
        if gap > 1 and _needle([P[k] for k in run]):
            trial = sorted(keep | set(run))
            if not ring_touches_itself([P[k] for k in trial]):
                keep = set(trial)
    return sorted(keep)


# ------------------------------------------------------------------ what is broken
def _mat(obj, poly):
    ms = obj.data.materials
    return ms[poly.material_index] if 0 <= poly.material_index < len(ms) else None


def _ring_face(obj, poly):
    m = _mat(obj, poly)
    return bool(m and m.get("Interior"))


def hole_hosts(objs):
    """Polygon ids of the polygons that hold a hole ring (a window or door sits in it)."""
    out = set()
    for o in objs:
        for p in o.data.polygons:
            m = _mat(o, p)
            if m and m.get("Interior") and m.get("ExteriorPolyId"):
                out.add(str(m["ExteriorPolyId"]))
    return out


def _protected(obj, poly, hosts):
    m = _mat(obj, poly)
    return _ring_face(obj, poly) or bool(m and str(m.get("gml_polygon_id") or "") in hosts)


def _seg_dist2d(p, a, b):
    ab = b - a
    ll = ab.length_squared
    t = 0.0 if ll == 0 else max(0.0, min(1.0, (p - a).dot(ab) / ll))
    return (a + ab * t - p).length


def _cross2d(a, b, c, d):
    def orient(p, q, r):
        return (q.x - p.x) * (r.y - p.y) - (q.y - p.y) * (r.x - p.x)
    o1, o2, o3, o4 = orient(a, b, c), orient(a, b, d), orient(c, d, a), orient(c, d, b)
    return o1 * o2 < 0 and o3 * o4 < 0


def _spread_normal(pts):
    """Normal of the triangle of three far-apart corners. Newell's normal of a crossed ring (a bow-tie) cancels to
    almost nothing and would project the ring onto a line."""
    a = pts[0]
    b = max(pts, key=lambda p: (p - a).length)
    ab = b - a
    if not ab.length:
        return Vector()
    c = max(pts, key=lambda p: ab.cross(p - a).length)
    n = ab.cross(c - a)
    return n.normalized() if n.length > 1e-9 else Vector()


def ring_touches_itself(pts):
    """True when the outline crosses itself or a corner lies on a non-adjacent edge (in its best-fit plane)."""
    n = len(pts)
    if n < 4:
        return False
    nrm = _spread_normal(pts)
    if not nrm.length:
        return True
    ax = max(range(3), key=lambda i: abs(nrm[i]))
    keep = [i for i in range(3) if i != ax]
    q = [Vector((p[keep[0]], p[keep[1]])) for p in pts]
    for i in range(n):
        a, b = q[i], q[(i + 1) % n]
        for j in range(n):
            if j in (i, (i + 1) % n):
                continue
            if _seg_dist2d(q[j], a, b) < TOUCH_M:
                return True
        for j in range(i + 2, n):
            if (j + 1) % n == i:
                continue
            if _cross2d(a, b, q[j], q[(j + 1) % n]):
                return True
    return False


def broken_faces(objs, bent=REDRAW_BENT_M):
    """``[(obj, face index, reason)]``: ``degenerate`` (a needle whose ring touches itself: corners on one line),
    ``bent`` (off its plane by more than ``bent``). Hole rings and polygons holding a hole are left alone."""
    hosts = hole_hosts(objs)
    out = []
    for o in objs:
        mw = o.matrix_world
        vs = [mw @ v.co for v in o.data.vertices]
        for p in o.data.polygons:
            if _protected(o, p, hosts):
                continue
            pts = [vs[i] for i in p.vertices]
            longest = max((a - b).length for a, b in zip(pts, pts[1:] + pts[:1]))
            area = _area(pts)
            if longest == 0 or (2.0 * area / longest < SLIVER_M and ring_touches_itself(pts)):
                out.append((o, p.index, "degenerate"))
            elif deviation(pts) > bent:
                out.append((o, p.index, "bent"))
    return out


def _area(pts):
    n = Vector()
    for a, b in zip(pts, pts[1:] + pts[:1]):
        n += a.cross(b)
    return n.length / 2.0


# ------------------------------------------------------------------ repairs
def fix_flipped(objs) -> int:
    """Turn polygons most of whose edges run the same way as a neighbour's edge (and none the opposite way).
    Returns how many were turned."""
    from .geometry_repair import _key
    hosts = hole_hosts(objs)
    faces = []
    uses = Counter()
    for o in objs:
        keys = [_key(o.matrix_world @ v.co) for v in o.data.vertices]
        for p in o.data.polygons:
            if _protected(o, p, hosts):
                if not _ring_face(o, p):
                    vs = list(p.vertices)
                    uses.update((keys[a], keys[b]) for a, b in zip(vs, vs[1:] + vs[:1]) if keys[a] != keys[b])
                continue
            vs = list(p.vertices)
            edges = [(keys[a], keys[b]) for a, b in zip(vs, vs[1:] + vs[:1]) if keys[a] != keys[b]]
            uses.update(edges)
            faces.append((o, p.index, edges))
    flip = {}
    for o, i, edges in faces:
        same = sum(1 for e in edges if uses[e] > 1 and uses[(e[1], e[0])] == 0)
        if edges and same * 2 > len(edges):
            uses.subtract(edges)
            uses.update((b, a) for a, b in edges)
            flip.setdefault(o, []).append(i)
    for o, idx in flip.items():
        bm = bmesh.new()
        bm.from_mesh(o.data)
        bm.faces.ensure_lookup_table()
        bmesh.ops.reverse_faces(bm, faces=[bm.faces[i] for i in idx])
        bm.to_mesh(o.data)
        bm.free()
        o.data.update()
    return sum(len(v) for v in flip.values())


def split_non_planar(objs, tol=PLANAR_TOL_M, bent=REDRAW_BENT_M * 4):
    """GE_P_NON_PLANAR_SPLIT: every polygon off its plane by more than ``tol`` (and at most ``bent``) is replaced, IN
    ITS OWN OBJECT (same surface, same gml surface id), by ``planar_pieces`` on its own corners: no corner moves, so no
    neighbour changes and shared edges stay (unlike flatten, CM-016 / iteration 4 on DEHHALKAJ0000yxy). Each piece
    after the first gets a copy of the polygon's material with its own ``gml_polygon_id`` / ``gml_ring_id``
    (``<id>_p<k>``; the writer groups faces by polygon id). Loop UVs are copied corner by corner, so a source texture
    stays where it was. Hole rings and polygons holding a hole are left alone (their ring would lose its host).
    Returns ``(polygons split, pieces written, polygons skipped: hole hosts or pieces that would be needles or
    self-touching rings)``."""
    hosts = hole_hosts(objs)
    split = pieces_n = skipped = 0
    for o in objs:
        mw = o.matrix_world
        todo = []
        for p in o.data.polygons:
            pts = [mw @ o.data.vertices[i].co for i in p.vertices]
            dev = deviation(pts)
            if dev <= tol or dev > bent:
                continue
            if _protected(o, p, hosts):
                skipped += 1
                continue
            pieces = planar_pieces(pts, tol)
            # a piece that is a needle or touches itself is a new GE_R_SELF_INTERSECTION (iteration 11 on
            # DEHHALKAJ0000yxy: CityDoctor 4 -> 9): such a polygon stays as it is (an inherited finding)
            if any(_needle([pts[i] for i in pc]) or ring_touches_itself([pts[i] for i in pc]) for pc in pieces):
                skipped += 1
                continue
            if len(pieces) > 1:
                todo.append((p.index, pieces))
        if not todo:
            continue
        bm = bmesh.new()
        bm.from_mesh(o.data)
        bm.faces.ensure_lookup_table()
        uv_layers = list(bm.loops.layers.uv.values())
        face_layers = [lay for coll in (bm.faces.layers.int, bm.faces.layers.float, bm.faces.layers.string,
                                        bm.faces.layers.bool if hasattr(bm.faces.layers, "bool") else ())
                       for lay in coll.values()]
        dead = []
        for f, pieces in [(bm.faces[fi], pieces) for fi, pieces in todo]:  # resolve before adding faces (CM-014)
            verts = list(f.verts)
            uvs = {lp.vert: [lp[L].uv.copy() for L in uv_layers] for lp in f.loops}
            mat = o.data.materials[f.material_index] if 0 <= f.material_index < len(o.data.materials) else None
            for k, piece in enumerate(pieces):
                try:
                    nf = bm.faces.new([verts[i] for i in piece])
                except ValueError:  # the piece already exists as a face: leave the polygon as it is
                    nf = None
                if nf is None:
                    continue
                # BMFace.copy_from invalidates the new face in Blender 5.2: copy what the writer reads by hand
                nf.material_index, nf.smooth = f.material_index, f.smooth
                for lay in face_layers:
                    nf[lay] = f[lay]
                for lp in nf.loops:
                    for L, uv in zip(uv_layers, uvs[lp.vert]):
                        lp[L].uv = uv
                if k and mat is not None:
                    m2 = mat.copy()
                    for key in ("gml_polygon_id", "gml_ring_id"):
                        if m2.get(key):
                            m2[key] = f"{mat[key]}_p{k}"
                    o.data.materials.append(m2)
                    nf.material_index = len(o.data.materials) - 1
                pieces_n += 1
            dead.append(f)
            split += 1
        bmesh.ops.delete(bm, geom=dead, context='FACES_ONLY')
        bm.to_mesh(o.data)
        bm.free()
        o.data.update()
    return split, pieces_n, skipped


NEEDLE_HOLE_M = 0.01  # KB-F-011 / CM-021: a hole narrower than 1 cm along an LGV roof seam is not an opening


def remove_needle_holes(objs, width=NEEDLE_HOLE_M):
    """GE_P_NEEDLE_HOLE (CM-021's manual fix as a procedure): delete hole-ring faces narrower than ``width``
    (2 x area / longest edge) and any polygon drawn on exactly the same corners (the needle that covers the hole and
    makes its edges used four times), then weld T-junctions so the host's outline takes the corners. Holes of windows
    and doors (wider) are never touched. Returns ``(rings removed, covering needles removed, corners welded)``."""
    from .geometry_repair import _delete_faces, weld_t_junctions
    rings = covers = 0
    for o in objs:
        mw = o.matrix_world
        vs = [mw @ v.co for v in o.data.vertices]
        key = lambda p: tuple(sorted(tuple(round(c, 5) for c in vs[i]) for i in p.vertices))
        thin = set()
        for p in o.data.polygons:
            if not _ring_face(o, p):
                continue
            pts = [vs[i] for i in p.vertices]
            longest = max((a - b).length for a, b in zip(pts, pts[1:] + pts[:1]))
            if longest and 2.0 * _area(pts) / longest < width:
                thin.add(key(p))
        if not thin:
            continue
        dead = [p.index for p in o.data.polygons if key(p) in thin]
        rings += sum(1 for i in dead if _ring_face(o, o.data.polygons[i]))
        covers += sum(1 for i in dead if not _ring_face(o, o.data.polygons[i]))
        _delete_faces(o, dead)
    welded = weld_t_junctions(objs) if rings or covers else 0
    return rings, covers, welded


def remove_auto_closures(root) -> int:
    """Delete the closure objects an earlier automatic closing made (fans of triangles, needles); they are drawn
    again, planar. Closure surfaces that came with the data stay. Returns how many objects were deleted."""
    gone = 0
    for o in [o for o in descendants_of(root) if o.type == 'MESH']:
        note = str(o.get(NOTE_KEY) or o.get("hdh_note") or "")
        if note.startswith(AUTO_CLOSURE_NOTES):
            mesh, mats = o.data, [m for m in o.data.materials if m]
            bpy.data.objects.remove(o)
            if mesh.users == 0:
                bpy.data.meshes.remove(mesh)
            for m in mats:
                if m.users == 0:
                    bpy.data.materials.remove(m)
            gone += 1
            hierarchy_changed()
    return gone


def redraw_broken(owner, objs, offset, bent=REDRAW_BENT_M):
    """Delete the broken polygons of one shell; redraw the bent ones on their outline as planar pieces of the same
    surface type (new objects under ``owner``). ``offset``: file coordinate = scene coordinate + offset.
    Returns ``(Counter of reasons, number of new polygons)``."""
    from .geometry_repair import _delete_faces
    from .shell_closure import add_closure_objects
    found = broken_faces(objs, bent)
    redraw = []
    by_obj = {}
    for o, i, why in found:
        by_obj.setdefault(o, []).append(i)
        if why == "bent":
            p = o.data.polygons[i]
            pts = [o.matrix_world @ o.data.vertices[k].co for k in p.vertices]
            stype = str(o.get("cgml3_feature") or "ClosureSurface")
            for piece in segment_fill(pts):
                redraw.append((stype, [tuple(float(c) + off for c, off in zip(pts[k], offset)) for k in piece]))
    for o, idx in by_obj.items():
        _delete_faces(o, idx)
    if redraw:
        add_closure_objects(owner, redraw, note="redrawn planar (shell_redraw.py)")
    return Counter(why for _o, _i, why in found), len(redraw)
