"""B61 (agent plan A6): repairs that run only when asked, and a self-intersection diagnosis.

- ``fragment_surfaces``: CityDoctor ``SE_BS_UNFRAGMENTED`` ("BoundarySurface unfragmented") says
  the polygons of one boundary surface point in directions more than ~1 degree apart (its
  ``angleDerivation`` is in radians). The surface is split into one surface per orientation
  group; every group keeps the surface type, the polygons and their ids, only the extra groups
  get a new surface gml_id. (Merging the polygons instead would bend them into one non-planar
  polygon.) Holes stay with the polygon they belong to.
- ``weld_t_junctions``: a vertex of one surface lying inside an edge of its neighbour leaves both
  edges used once (``GE_S_NOT_CLOSED``). The vertex is inserted into that edge.
- ``self_intersections``: polygons of the shell that touch or cross without sharing a corner
  (CityDoctor ``GE_S_SELF_INTERSECTION``). Diagnosis only: which two polygons; no repair.
"""
from __future__ import annotations

import math

import bmesh
import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree

from .object_helpers import children_of, descendants_of, hierarchy_changed

DEFAULT_ANGLE_DEG = 1.0
_KEY_DIGITS = 4
THIN_FACE_M = 5e-3  # a face this narrow gets no inserted corner: a corner inserted into a needle makes a spike


def _mat(obj, poly):
    mats = obj.data.materials
    return mats[poly.material_index] if 0 <= poly.material_index < len(mats) else None


def _is_ring_face(obj, poly) -> bool:
    m = _mat(obj, poly)
    return bool(m and m.get("Interior"))


def _world_normal(obj, poly) -> Vector:
    n = obj.matrix_world.to_3x3().inverted().transposed() @ poly.normal
    return n.normalized() if n.length else n


def orientation_groups(obj, angle_deg=DEFAULT_ANGLE_DEG, faces=None):
    """Faces of ``obj`` (or only ``faces``) grouped so that the outer polygons of one group are
    pairwise within ``angle_deg``; each hole face goes with the polygon it belongs to
    (``ExteriorPolyId``)."""
    limit = math.radians(angle_deg)
    pool = obj.data.polygons if faces is None else [obj.data.polygons[i] for i in faces]
    polys = [p for p in pool if not _is_ring_face(obj, p)]
    polys.sort(key=lambda p: -p.area)
    groups = []  # [(normals, faces)]
    for p in polys:
        n = _world_normal(obj, p)
        for normals, faces in groups:
            if all(n.angle(m, 0.0) <= limit for m in normals):
                normals.append(n)
                faces.append(p.index)
                break
        else:
            groups.append(([n], [p.index]))
    group_of_polygon_id = {}
    for gi, (_n, faces) in enumerate(groups):
        for fi in faces:
            m = _mat(obj, obj.data.polygons[fi])
            if m is not None and m.get("gml_polygon_id"):
                group_of_polygon_id[str(m["gml_polygon_id"])] = gi
    out = [list(faces) for _n, faces in groups]
    for p in pool:
        if _is_ring_face(obj, p):
            m = _mat(obj, p)
            gi = group_of_polygon_id.get(str(m.get("ExteriorPolyId") or ""), 0) if out else None
            if gi is None:
                out.append([p.index])
            else:
                out[gi].append(p.index)
    return out


def unfragmented(objs, angle_deg=DEFAULT_ANGLE_DEG):
    """The surface objects among ``objs`` whose polygons point in more than one direction."""
    return [o for o in objs if o.type == 'MESH' and len(orientation_groups(o, angle_deg)) > 1]


def _material_surfaces(obj):
    """``{con_surface_id: [face index]}``: the surfaces an installation keeps on its materials (B40)."""
    out = {}
    for p in obj.data.polygons:
        m = _mat(obj, p)
        sid = str(m.get("con_surface_id") or "") if m is not None else ""
        if sid:
            out.setdefault(sid, []).append(p.index)
    return out


def unfragmented_material_surfaces(obj, angle_deg=DEFAULT_ANGLE_DEG):
    """``[(surface id, orientation groups)]`` of an installation's bent surfaces."""
    out = []
    for sid, faces in _material_surfaces(obj).items():
        groups = orientation_groups(obj, angle_deg, faces)
        if len(groups) > 1:
            out.append((sid, groups))
    return out


def fragment_material_surfaces(obj, angle_deg=DEFAULT_ANGLE_DEG):
    """Give every extra orientation group of a bent installation surface its own surface id
    (copied materials, same surface type). Returns the new surface ids."""
    from .authoring_core.domain.ids import mint_gml_id
    new_ids = []
    mesh = obj.data
    for _sid, groups in unfragmented_material_surfaces(obj, angle_deg):
        for faces in groups[1:]:
            gid, ms_id = mint_gml_id(), mint_gml_id()
            copies = {}
            for fi in faces:
                poly = mesh.polygons[fi]
                old = poly.material_index
                if old not in copies:
                    c = mesh.materials[old].copy()
                    c["con_surface_id"] = gid
                    if "gml_multisurface_id" in c:
                        c["gml_multisurface_id"] = ms_id
                    mesh.materials.append(c)
                    copies[old] = len(mesh.materials) - 1
                poly.material_index = copies[old]
            new_ids.append(gid)
    return new_ids


def fragment_surfaces(objs, angle_deg=DEFAULT_ANGLE_DEG):
    """Split each unfragmented surface object of ``objs`` (see module docstring).
    Returns ``[(original, [new objects])]``."""
    from ..common.builder_support.scene_build import SceneBuild
    from ..common.builder_support.semantic_explode import _extract_face_subset
    from .authoring_core.domain.ids import mint_gml_id
    done = []
    for obj in unfragmented(objs, angle_deg):
        groups = orientation_groups(obj, angle_deg)
        keep, rest = groups[0], groups[1:]
        children = list(children_of(obj))
        new_objs = []
        for faces in rest:
            gid = mint_gml_id()
            build = SceneBuild()
            new = _extract_face_subset(obj, faces, f"{obj.get('cgml3_feature', 'Surface')}_{gid}", build)
            build.commit()   # its material slots
            for k in obj.keys():  # surface attributes travel along, the identity is new
                if k not in ("gml_id", "cgml_rings"):
                    new[k] = obj[k]
            new["gml_id"] = gid
            ms_id = mint_gml_id()
            slots = []
            for m in new.data.materials:
                c = m.copy()
                c["con_surface_id"] = gid
                if "gml_multisurface_id" in c:
                    c["gml_multisurface_id"] = ms_id
                slots.append(c)
            for i, c in enumerate(slots):
                new.data.materials[i] = c
            for coll in obj.users_collection:
                coll.objects.link(new)
            new.parent = obj.parent
            new.matrix_world = obj.matrix_world.copy()
            new_objs.append((new, set(faces)))
        _delete_faces(obj, [f for faces in rest for f in faces])
        for child in children:  # openings go with the surface they sit on
            target = _host_of(child, [obj] + [n for n, _f in new_objs])
            if target is not None and target is not obj:
                mw = child.matrix_world.copy()
                child.parent = target
                child.matrix_world = mw
                relink_opening(child, target)
        done.append((obj, [n for n, _f in new_objs]))
        hierarchy_changed()
    return done


OPENING_HOST_KEYS = ("filling_parent_surface_id", "opening_surface_id", "cgml_parent_id")


def relink_opening(opening, host) -> bool:
    """Make ``opening`` (a Window/Door object) name ``host`` as its surface, on the object AND on its materials: the
    writer puts a filling under the surface its material names, so a stale material id writes the window into a wall
    that has no hole for it (CGML_FILLING_WITHOUT_HOLE). Returns True when something changed."""
    gid = str(host.get("gml_id") or "")
    if not gid:
        return False
    changed = False
    for key in OPENING_HOST_KEYS:
        if key in opening and str(opening[key]) != gid:
            opening[key] = gid
            changed = True
    mats = opening.data.materials if opening.type == 'MESH' else []
    for i, m in enumerate(mats):
        if m is None or not any(k in m and str(m[k]) != gid for k in OPENING_HOST_KEYS[:2]):
            continue
        if m.users > 1:  # shared with another opening: give this one its own copy
            m = m.copy()
            mats[i] = m
        for key in OPENING_HOST_KEYS[:2]:
            if key in m:
                m[key] = gid
        changed = True
    return changed


def stale_openings(root):
    """Window/Door objects under ``root`` whose object or material names a surface other than their parent."""
    out = []
    for o in descendants_of(root):
        if not _is_opening(o) or o.parent is None:
            continue
        gid = str(o.parent.get("gml_id") or "")
        names = {str(o[k]) for k in OPENING_HOST_KEYS if k in o}
        names |= {str(m[k]) for m in o.data.materials if m for k in OPENING_HOST_KEYS[:2] if k in m}
        if gid and names - {gid}:
            out.append(o)
    return out


OPENING_FEATURES = ("Window", "Door", "WindowSurface", "DoorSurface")  # authored / imported names


def _is_opening(o):
    return o.type == 'MESH' and str(o.get("cgml3_feature") or "") in OPENING_FEATURES


def _ring_index(root):
    """``(holes, outlines)``: ``[(wall object, [world corners], bbox min, bbox max)]`` of every hole ring face and
    every outer polygon of the surfaces under ``root``."""
    holes, outlines = [], []
    for o in [root, *descendants_of(root)]:
        if o.type != 'MESH' or _is_opening(o):
            continue
        mw = o.matrix_world
        co = [mw @ v.co for v in o.data.vertices]
        for p in o.data.polygons:
            ring = [co[i] for i in p.vertices]
            lo = Vector((min(q.x for q in ring), min(q.y for q in ring), min(q.z for q in ring)))
            hi = Vector((max(q.x for q in ring), max(q.y for q in ring), max(q.z for q in ring)))
            (holes if _is_ring_face(o, p) else outlines).append((o, ring, lo, hi))
    return holes, outlines


HOST_TOL_M = 0.002  # in the wall's plane: file corners are mm values, Blender holds float32 offsets
HOST_DEPTH_M = 0.05  # across it: an imported opening is a prism (cgml_synthetic_opening_depth), the file writes it flat


def _hosts(o, holes, outlines):
    """Walls that hold opening ``o``: a hole whose corners all lie on corners of ``o``, or (a door in a notch at the
    wall foot) an outer polygon with 4 corners on corners of ``o``; "on" = within ``HOST_TOL_M`` in the ring's
    plane and ``HOST_DEPTH_M`` across it."""
    mw = o.matrix_world
    pts = [mw @ v.co for v in o.data.vertices]
    if not pts:
        return []
    pad = HOST_DEPTH_M
    lo = Vector((min(p.x for p in pts) - pad, min(p.y for p in pts) - pad, min(p.z for p in pts) - pad))
    hi = Vector((max(p.x for p in pts) + pad, max(p.y for p in pts) + pad, max(p.z for p in pts) + pad))

    def count_on(ring, rlo, rhi):
        if any(rhi[k] < lo[k] or rlo[k] > hi[k] for k in range(3)):
            return 0
        n = Vector()
        for a, b in zip(ring, ring[1:] + ring[:1]):
            n += a.cross(b)
        if not n.length:
            return 0
        n.normalize()
        hit = 0
        for q in ring:
            for x in pts:
                d = q - x
                across = d.dot(n)
                if abs(across) <= HOST_DEPTH_M and (d - n * across).length <= HOST_TOL_M:
                    hit += 1
                    break
        return hit

    fits = [w for w, ring, rlo, rhi in holes if count_on(ring, rlo, rhi) == len(ring)]
    return fits or [w for w, ring, rlo, rhi in outlines if count_on(ring, rlo, rhi) >= 4]


def rehost_openings(root) -> int:
    """Move every Window/Door whose parent wall does not hold it (no hole, no notch for it) to the wall that does
    (a file can write a window into the wrong wall; the import then parents it there). Returns how many moved."""
    holes, outlines = _ring_index(root)
    by_wall = {}
    for kind, items in (("h", holes), ("o", outlines)):
        for it in items:
            by_wall.setdefault(it[0], ([], []))[0 if kind == "h" else 1].append(it)
    moved = 0
    for o in [c for c in descendants_of(root) if _is_opening(c)]:
        own = by_wall.get(o.parent, ([], []))
        if _hosts(o, *own):  # its own wall holds it: the usual case, checked first
            continue
        fits = _hosts(o, holes, outlines)
        if not fits:
            continue
        host = fits[0]
        keep = o.matrix_world.copy()
        o.parent = host
        o.matrix_world = keep
        relink_opening(o, host)
        moved += 1
    if moved:
        hierarchy_changed()
    return moved


def relink_openings(root) -> int:
    """Relink every stale opening under ``root`` to its parent surface. Returns how many changed."""
    return sum(relink_opening(o, o.parent) for o in stale_openings(root))


def _delete_faces(obj, face_indices):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.faces.ensure_lookup_table()
    bmesh.ops.delete(bm, geom=[bm.faces[i] for i in face_indices], context='FACES')
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def _host_of(child, candidates):
    if child.type != 'MESH' or not child.data.vertices:
        return None
    c = sum((child.matrix_world @ v.co for v in child.data.vertices), Vector()) / len(child.data.vertices)
    best = None
    for o in candidates:
        for p in o.data.polygons:
            centre = o.matrix_world @ p.center
            n = _world_normal(o, p)
            d = abs((c - centre).dot(n))
            if best is None or d < best[0]:
                best = (d, o)
    return best[1] if best else None


# ------------------------------------------------------------------ duplicate faces
def duplicate_faces(objs):
    """``[(obj, face index)]`` of faces that repeat an earlier face of the shell: same corners, same direction.
    Two surfaces written on top of each other use every edge twice the same way (the shell can neither close nor be
    valid). Hole-ring faces are not shell faces."""
    seen, dup = set(), []
    for o in objs:
        mw = o.matrix_world
        keys = [_key(mw @ v.co) for v in o.data.vertices]
        for p in o.data.polygons:
            if _is_ring_face(o, p):
                continue
            ring = [keys[i] for i in p.vertices]
            if len(set(ring)) < 3:
                continue
            i = ring.index(min(ring))
            canon = tuple(ring[i:] + ring[:i])
            if canon in seen:
                dup.append((o, p.index))
            else:
                seen.add(canon)
    return dup


def remove_duplicate_faces(objs) -> int:
    """Delete the later copy of every duplicated face (see ``duplicate_faces``). Returns how many were deleted."""
    by_obj = {}
    for o, i in duplicate_faces(objs):
        by_obj.setdefault(o, []).append(i)
    for o, idx in by_obj.items():
        _delete_faces(o, idx)
    return sum(len(v) for v in by_obj.values())


# ------------------------------------------------------------------ T-junctions
def _key(v):
    return tuple(round(c, _KEY_DIGITS) for c in v)


def _edge_uses(objs):
    """``{frozenset(key a, key b): [(obj, vert index a, vert index b, keys of that face's corners, thin)]}`` over
    the face loops; ``thin`` marks a needle face (width under ``THIN_FACE_M``)."""
    uses = {}
    for o in objs:
        mw = o.matrix_world
        keys = [_key(mw @ v.co) for v in o.data.vertices]
        for p in o.data.polygons:
            if _is_ring_face(o, p):
                continue  # a hole is the absence of surface: its filling polygon is another object, not an open edge
            vs = list(p.vertices)
            own = frozenset(keys[i] for i in vs)
            longest = max((Vector(keys[a]) - Vector(keys[b])).length for a, b in zip(vs, vs[1:] + vs[:1]))
            thin = longest > 0 and p.area / longest < THIN_FACE_M  # a needle: mean width under THIN_FACE_M
            for a, b in zip(vs, vs[1:] + vs[:1]):
                if keys[a] != keys[b]:
                    uses.setdefault(frozenset((keys[a], keys[b])), []).append((o, a, b, own, thin))
    return uses


def t_junctions(objs, tol=5e-3):
    """``[(obj, vert a, vert b, [world points inside a-b])]``: open edges with a corner of another
    open edge lying inside them. A corner of the edge's own face is never inserted (that would pinch the ring
    against itself: GE_R_SELF_INTERSECTION)."""
    uses = _edge_uses(objs)
    open_edges = [(e, u[0]) for e, u in uses.items() if len(u) == 1]
    corners = {k for e, _u in open_edges for k in e}
    out = []
    for e, (o, a, b, own, thin) in open_edges:
        if thin:
            continue
        pa, pb = (Vector(k) for k in sorted(e))
        ab = pb - pa
        ll = ab.length_squared
        if ll < 1e-12:
            continue
        inside = []
        for k in corners:
            if k in e or k in own:
                continue
            p = Vector(k)
            if (p - pa).length < MERGE_CORNER_M or (p - pb).length < MERGE_CORNER_M:
                continue  # a corner this near the end is a mm-wide sliver: inserting it makes a spike in the ring
            t = (p - pa).dot(ab) / ll
            if 1e-6 < t < 1 - 1e-6 and (pa + ab * t - p).length <= tol:
                inside.append(p)
        if inside:
            out.append((o, a, b, inside))
    return out


MERGE_CORNER_M = 5e-3   # two open corners this close are one corner that two surfaces wrote a few mm apart


def merge_open_corners(objs, tol=MERGE_CORNER_M) -> int:
    """Move open-edge corners that lie within ``tol`` of each other onto one point (the first one), unless two of
    them are corners of the same face (that would collapse an edge of the face). A T-junction corner 2 mm from the
    end of the edge it touches would otherwise leave a 2 mm sliver edge after the weld. Returns how many corner
    positions changed."""
    uses = _edge_uses(objs)
    hole_corners = set()  # corners of a wall's hole rings: the opening polygons sit on them, they must not move
    for o in objs:
        mw = o.matrix_world
        for p in o.data.polygons:
            if _is_ring_face(o, p):
                hole_corners.update(_key(mw @ o.data.vertices[i].co) for i in p.vertices)
    for e, u in uses.items():  # corners of needle faces stay too: moving one collapses the face
        if any(t for *_x, t in u):
            hole_corners.update(e)
    open_keys = sorted({k for e, u in uses.items() if len(u) == 1 for k in e if k not in hole_corners})
    if len(open_keys) < 2:
        return 0
    face_of = {}
    for e, u in uses.items():
        for o, a, b, own, thin in u:
            for k in e:
                face_of.setdefault(k, []).append(own)
    cell, inv_t = {}, 1.0 / tol
    for k in open_keys:
        cell.setdefault(tuple(int(c * inv_t // 1) for c in k), []).append(k)
    rep = {}
    for k in open_keys:
        if k in rep:
            continue
        group = [k]
        ci = tuple(int(c * inv_t // 1) for c in k)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for m in cell.get((ci[0] + dx, ci[1] + dy, ci[2] + dz), ()):
                        if m != k and m not in rep and max(abs(a - b) for a, b in zip(k, m)) <= tol:
                            if not any(m in own and k in own for own in face_of.get(k, [])):
                                group.append(m)
        for m in group[1:]:
            rep[m] = k
    if not rep:
        return 0
    moved = 0
    for o in objs:
        mw, inv = o.matrix_world, o.matrix_world.inverted()
        for v in o.data.vertices:
            k = _key(mw @ v.co)
            if k in rep:
                v.co = inv @ Vector(rep[k])
                moved += 1
        o.data.update()
    return moved


def weld_t_junctions(objs, tol=5e-3, passes=5, touched=None) -> int:
    """Merge open corners a few mm apart, then insert each T-junction corner into the edge it lies on.
    Returns how many corners were inserted (merged corners are not counted); ``touched``: a set that gets the objects
    either of the two may have changed."""
    total = 0
    if merge_open_corners(objs) and touched is not None:
        touched.update(objs)
    for _ in range(passes):
        found = t_junctions(objs, tol)
        if not found:
            break
        by_obj = {}
        for o, a, b, pts in found:
            by_obj.setdefault(o, []).append((a, b, pts))
        for o, items in by_obj.items():
            inv = o.matrix_world.inverted()
            bm = bmesh.new()
            bm.from_mesh(o.data)
            bm.verts.ensure_lookup_table()
            for a, b, pts in items:
                bm.verts.ensure_lookup_table()  # CM-014: edge_split below appends vertices, the table goes stale
                va, vb = bm.verts[a], bm.verts[b]
                edge = bm.edges.get((va, vb))
                if edge is None:
                    continue
                start = va.co.copy()
                # split from the far end so earlier splits keep the remaining edge a-b
                for p in sorted((inv @ q for q in pts), key=lambda q: -(q - start).length):
                    if edge is None or not edge.is_valid:
                        break
                    e_new, v_new = bmesh.utils.edge_split(edge, va, 0.5)
                    v_new.co = p
                    total += 1
                    edge = bm.edges.get((va, v_new))
            bm.to_mesh(o.data)
            bm.free()
            o.data.update()
        if touched is not None:
            touched.update(by_obj)
    return total


# ------------------------------------------------------------------ self-intersection (diagnosis)
SHRINK_M = 0.002  # neighbours sharing an edge stop touching; a real crossing stays


def self_intersections(objs, shrink=SHRINK_M):
    """Pairs of shell polygons that touch or cross each other beyond a shared edge or corner:
    ``[{"a": {object, surface, face, polygon_id}, "b": {...}}]``. Every polygon is shrunk by
    ``shrink`` towards its centre first, so neighbours meeting along an edge (or at a T-junction)
    are not reported, while two polygons that cross, fold through or overlap each other are."""
    verts, polys, owner = [], [], []
    for o in objs:
        if o.type != 'MESH':
            continue
        mw = o.matrix_world
        world = [mw @ v.co for v in o.data.vertices]
        for p in o.data.polygons:
            if _is_ring_face(o, p):
                continue  # a hole is the absence of surface, not a polygon of the shell
            pts = [world[i] for i in p.vertices]
            if len(pts) < 3:
                continue
            c = sum(pts, Vector()) / len(pts)
            start = len(verts)
            for q in pts:
                d = c - q
                verts.append(q + d * min(1.0, shrink / d.length) if d.length > 1e-12 else q)
            polys.append(list(range(start, start + len(pts))))
            owner.append((o, p.index))
    if not polys:
        return []
    tree = BVHTree.FromPolygons(verts, polys, all_triangles=False, epsilon=0.0)
    out, seen = [], set()
    for i, j in tree.overlap(tree):
        if i == j or (min(i, j), max(i, j)) in seen:
            continue
        seen.add((min(i, j), max(i, j)))
        pair = []
        for k in (i, j):
            o, fi = owner[k]
            m = _mat(o, o.data.polygons[fi])
            pair.append({"object": o.name, "surface": str(o.get("gml_id") or ""), "face": fi,
                         "polygon_id": str(m.get("gml_polygon_id") or "") if m else ""})
        out.append({"a": pair[0], "b": pair[1]})
    return out
