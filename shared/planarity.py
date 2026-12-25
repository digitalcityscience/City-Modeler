# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Author: Virtual City Systems
# Year: 2026
"""B55: polygon planarity check and repair (CityGML / CityDoctor ``GE_P_NON_PLANAR``).

A polygon is planar when every vertex lies within ``tolerance`` of its best-fit
plane (Newell normal through the centroid) - CityDoctor's "distance" rule,
default 1 cm. Repair projects the vertices onto that plane; vertices shared by
neighbouring faces of the same mesh are re-projected for a few passes.
"""
from __future__ import annotations

import bmesh
from mathutils import Vector

DEFAULT_TOLERANCE_M = 0.01  # CityDoctor R_GE_P_NON_PLANAR distanceTolerance default
_REPAIR_PASSES = 20


def best_fit_plane(points):
    """``(centroid, unit normal)`` - Newell's method; normal is zero for a degenerate loop."""
    c = sum(points, Vector()) / len(points)
    n = Vector()
    for a, b in zip(points, points[1:] + points[:1]):
        n += Vector(((a.y - b.y) * (a.z + b.z), (a.z - b.z) * (a.x + b.x), (a.x - b.x) * (a.y + b.y)))
    return c, (n.normalized() if n.length > 0.0 else n)


def deviation(points) -> float:
    """Largest distance of a vertex from the best-fit plane (0 for triangles / degenerate loops)."""
    if len(points) < 4:
        return 0.0
    c, n = best_fit_plane(points)
    return max(abs((p - c).dot(n)) for p in points) if n.length else 0.0


def non_planar_faces(obj, tolerance=DEFAULT_TOLERANCE_M):
    """``[(face_index, deviation_m)]`` of ``obj``'s faces off-plane by more than ``tolerance`` (world space)."""
    mw = obj.matrix_world
    verts = [mw @ v.co for v in obj.data.vertices]
    out = []
    for f in obj.data.polygons:
        d = deviation([verts[i] for i in f.vertices])
        if d > tolerance:
            out.append((f.index, d))
    return out


def _degenerate(bms) -> int:
    """Faces the writer would refuse (fewer than 3 distinct corners or zero area, ``writer_geometry.validate_ring``)."""
    from .writer_geometry import validate_ring
    return sum(1 for o, bm in bms.items() for f in bm.faces
               if not validate_ring([tuple(o.matrix_world @ v.co) for v in f.verts]).valid)


def flatten(objects, tolerance=DEFAULT_TOLERANCE_M) -> int:
    """Project the vertices of every face in ``objects`` that is off-plane by more than ``tolerance`` onto its
    best-fit plane. A vertex sitting at the same place in another of ``objects`` (the neighbouring surface's
    corner) moves with it, so shared edges - and the closed shell - stay intact.
    CM-016: moving shared corners can squash a small neighbour to a line, which the writer then refuses; when the
    result has more such faces than before, nothing is changed.
    Returns how many faces are still off-plane by more than ``tolerance`` afterwards."""
    steps = flatten_steps(objects, tolerance)
    while True:
        try:
            next(steps)
        except StopIteration as end:
            return write_flat(end.value, tolerance)


def flatten_steps(objects, tolerance=DEFAULT_TOLERANCE_M, tell=lambda done, total: None):
    """``flatten`` in small steps that change nothing yet: yields ``tell(objects read, objects)`` after each object
    read and each group of touching objects flattened; returns what ``write_flat`` writes:
    ``(non-planar objects, {object: bmesh}, keep them)``."""
    corners, bad = {}, []   # {place: objects with a corner there}
    for done, o in enumerate(objects, 1):
        for v in o.data.vertices:
            corners.setdefault(_place(o, v), {})[o] = None
        if non_planar_faces(o, tolerance):
            bad.append(o)
        yield tell(done, len(objects))
    order, seen, bms, worse = {o: i for i, o in enumerate(objects)}, set(), {}, 0
    for start in bad:
        if start in seen:
            continue
        seen.add(start)
        group = [start]   # a move can only reach what is connected through shared corners
        for o in group:
            near = dict.fromkeys(n for v in o.data.vertices for n in corners[_place(o, v)])
            group += [n for n in near if n not in seen]
            seen.update(near)
        worse += _flatten_group(sorted(group, key=order.get), tolerance, bms)
        yield tell(len(objects), len(objects))
    return bad, bms, worse <= 0


def _place(obj, vert):
    return tuple(round(c, 5) for c in obj.matrix_world @ vert.co)


def _flatten_group(objects, tolerance, bms) -> int:
    """Flatten bmeshes of ``objects``, added to ``bms``; how many more degenerate faces they have now."""
    clusters, mine = {}, {}
    for o in objects:
        bm = bms[o] = mine[o] = bmesh.new()
        bm.from_mesh(o.data)
        for v in bm.verts:
            clusters.setdefault(_place(o, v), []).append((o, v))
    cluster_of = {(o, v): members for members in clusters.values() for o, v in members}
    inv = {o: o.matrix_world.inverted() for o in objects}
    degenerate_before = _degenerate(mine)
    for _ in range(_REPAIR_PASSES):
        moved = False
        for o, bm in mine.items():
            mw = o.matrix_world
            for f in bm.faces:
                pts = [mw @ v.co for v in f.verts]
                if deviation(pts) <= tolerance:
                    continue
                c, n = best_fit_plane(pts)
                if not n.length:
                    continue
                for v, p in zip(f.verts, pts):
                    q = p - n * (p - c).dot(n)
                    for o2, v2 in cluster_of[(o, v)]:
                        v2.co = inv[o2] @ q
                moved = True
        if not moved:
            break
    return _degenerate(mine) - degenerate_before


def write_flat(plan, tolerance=DEFAULT_TOLERANCE_M) -> int:
    """Write what ``flatten_steps`` made; how many faces are still off-plane by more than ``tolerance``."""
    bad, bms, keep = plan
    for o, bm in bms.items():
        if keep:
            bm.to_mesh(o.data)
            o.data.update()
        bm.free()
    return sum(len(non_planar_faces(o, tolerance)) for o in bms)
