"""Agent API (agent plan A3/A4): read the scene as JSON and author without the mouse.

No ``bpy.context`` selection, active object or mode is read or changed: an agent (or a
script) names everything by ``gml_id`` and gets plain JSON-serialisable dicts back.
See ``docs/agent-api.md``.

Coordinates: Blender world metres. CRS coordinate = world + ``offset`` (``inspect()["offset"]``).
A surface face's frame is ``origin`` (min-u/min-v corner), ``u_axis`` (horizontal), ``v_axis``
(up the face), ``width``/``height`` (m); a placement's ``(u, v)`` is the fractional centre in it.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from types import SimpleNamespace

import bpy
from mathutils import Vector

from ..common import background_job, temp_folders
from ..common.builder_support.scene_build import held_build
from .authoring_core.blender.registry import REGISTRY
from .busy import busy
from .export_scope import scope_ids, top_level_features
from .facade_surface_resolver import compute_facade_frame
from .lod_helpers import object_lod
from .object_helpers import descendants_of, face_material, hierarchy_changed, parent_now, scene_map, scene_maps
from .planarity import DEFAULT_TOLERANCE_M, non_planar_faces
from .geometry_checks import NON_PLANAR_TOL_M as NON_PLANAR_TOL
from .ring_opening_sync import wall_interior_ring_faces
from .semantic_tree import build_semantic_tree, is_boundary_surface, is_opening

SCHEMA = "cgml-inspect/1"
BUILDING_TYPES = ("Building", "BuildingPart")
TRANSPORTATION_TYPES = ("Road", "Railway", "Track", "Square")
FURNITURE_TYPES = ("CityFurniture",)
HOST_TYPES = ("WallSurface",)
# an opening's prism sits on its wall face; farther than this it belongs to another face
_OPENING_PLANE_TOL_M = 0.15


def _r(x, nd=4):
    return round(float(x), nd)


def _vec(v, nd=4):
    return [_r(c, nd) for c in v]


def _attributes(obj) -> dict:
    """The object's CityGML attributes: custom properties named ``prefix:name`` with scalar values."""
    out = {}
    for key in obj.keys():
        if ":" not in key or key.startswith("cgml"):
            continue
        val = obj[key]
        if isinstance(val, (str, int, float, bool)) and val != "":
            out[key] = val
    return out


def _objects_by_id(scene) -> dict:
    out = {}
    for o in scene.objects:
        gid = str(o.get("gml_id") or "").strip()
        if gid and gid not in out:
            out[gid] = o
    return out


def find_object(gml_id: str, scene=None):
    """The scene object carrying ``gml_id`` (first one), or ``None``."""
    scene = scene or bpy.context.scene
    return scene_map(("ids", scene.session_uid), lambda: _objects_by_id(scene)).get(gml_id)


def _newell_area(points) -> float:
    n = Vector()
    for a, b in zip(points, points[1:] + points[:1]):
        n += a.cross(b)
    return n.length / 2.0


def _opening_rect(opening, frame):
    """``(u, v, width, height, plane_distance)`` of ``opening``'s world vertices in ``frame``."""
    mw = opening.matrix_world
    o, h, v, n = (Vector(frame.origin), Vector(frame.horizontal_axis),
                  Vector(frame.vertical_axis), Vector(frame.normal))
    pts = [mw @ p.co - o for p in opening.data.vertices]
    if not pts:
        return None
    us, vs = [p.dot(h) for p in pts], [p.dot(v) for p in pts]
    dist = min(abs(p.dot(n)) for p in pts)
    w, ht = max(us) - min(us), max(vs) - min(vs)
    cu, cv = (max(us) + min(us)) / 2, (max(vs) + min(vs)) / 2
    return (cu / frame.width if frame.width > 1e-9 else 0.5,
            cv / frame.height if frame.height > 1e-9 else 0.5, w, ht, dist)


def _opening_kind(obj) -> str:
    """``Window`` / ``Door`` (imported 2.0 objects say ``WindowSurface`` / ``DoorSurface``)."""
    t = str(obj.get("cgml_semantic_type") or obj.get("cgml3_feature") or "").split(":")[-1]
    return t[:-7] if t in ("WindowSurface", "DoorSurface") else t


def _faces(obj, semantic_type, openings, merged: bool):
    """Per-face records of a surface object (or of a merged building's mesh)."""
    mw = obj.matrix_world
    verts = [mw @ v.co for v in obj.data.vertices]
    ring_faces = {fi for fi, _pts, _link in wall_interior_ring_faces(obj)} if not merged else set()
    faces = []
    for poly in obj.data.polygons:
        pts = [verts[i] for i in poly.vertices]
        ftype = semantic_type
        if merged:
            mat = face_material(obj.data, poly)
            ftype = str((mat.get("SurfaceTyp") or mat.get("surface_type") or "") if mat else "")
        rec = {"index": poly.index, "type": ftype, "area": _r(_newell_area(pts), 3)}
        if poly.index in ring_faces:
            rec.update(role="interior_ring", can_host=False, reason="hole of an opening (the opening owns it)")
            faces.append(rec)
            continue
        rec["role"] = "polygon"
        try:
            frame = compute_facade_frame([tuple(p) for p in pts])
        except ValueError as e:
            rec.update(can_host=False, reason=f"no facade frame: {e}")
            faces.append(rec)
            continue
        rec["normal"] = _vec(frame.normal)
        rec["frame"] = {"origin": _vec(frame.origin, 6), "u_axis": _vec(frame.horizontal_axis, 6),
                        "v_axis": _vec(frame.vertical_axis, 6), "width": _r(frame.width, 6),
                        "height": _r(frame.height, 6)}
        if ftype not in HOST_TYPES:
            rec.update(can_host=False, reason=f"{ftype or 'untyped face'}: only WallSurface faces take openings")
        else:
            rec.update(can_host=True,
                       reason="merged building: split into surfaces on the first placement" if merged else "")
        rec["openings"] = []
        rec["_frame"] = frame
        faces.append(rec)
    # each opening goes to the polygon face it sits on (centre inside the frame, nearest plane)
    for op in openings:
        best = None
        for rec in faces:
            frame = rec.get("_frame")
            if frame is None or op.type != 'MESH':
                continue
            rect = _opening_rect(op, frame)
            if rect is None:
                continue
            u, v, w, h, dist = rect
            if -1e-3 <= u <= 1 + 1e-3 and -1e-3 <= v <= 1 + 1e-3 and dist < _OPENING_PLANE_TOL_M:
                if best is None or dist < best[0]:
                    best = (dist, rec, (u, v, w, h))
        if best is not None:
            _d, rec, (u, v, w, h) = best
            rec["openings"].append({
                "gml_id": str(op.get("gml_id") or ""), "object": op.name,
                "type": _opening_kind(op),
                "u": _r(u), "v": _r(v), "width": _r(w, 3), "height": _r(h, 3),
            })
    for rec in faces:
        rec.pop("_frame", None)
    return faces


def _planarity_errors(objs, tolerance):
    errs = []
    for o in objs:
        if o.type != 'MESH':
            continue
        for fi, d in non_planar_faces(o, tolerance):
            errs.append({"code": "GE_P_NON_PLANAR_POLYGON_DISTANCE_PLANE", "object": o.name,
                         "gml_id": str(o.get("gml_id") or ""), "face": fi, "value_m": _r(d)})
    return errs


def _bbox(objs):
    pts = [o.matrix_world @ Vector(c) for o in objs if o.type == 'MESH' and o.data.vertices for c in o.bound_box]
    if not pts:
        return None
    return {"min": _vec([min(p[i] for p in pts) for i in range(3)], 3),
            "max": _vec([max(p[i] for p in pts) for i in range(3)], 3)}


def inspect_building(root, tolerance=DEFAULT_TOLERANCE_M) -> dict:
    """One Building/BuildingPart as a JSON-ready dict (surfaces, faces, openings, installations, errors)."""
    tree = build_semantic_tree(root)
    children = {str(c.get("gml_id") or ""): c for c in root.children}
    surfaces = []
    for node in tree.boundary_surfaces:
        obj = children.get(node.gml_id)
        if obj is None or obj.type != 'MESH':
            continue
        openings = [c for c in obj.children if is_opening(c)]
        surfaces.append({"gml_id": node.gml_id, "type": node.semantic_type, "object": obj.name,
                         "faces": _faces(obj, node.semantic_type, openings, merged=False)})
    merged = not surfaces and root.type == 'MESH' and len(root.data.polygons) > 0
    if merged:  # imported "merged": one mesh, the surface type sits on each face's material
        openings = [o for o in descendants_of(root) if is_opening(o)]
        surfaces.append({"gml_id": str(root.get("gml_id") or ""), "type": "merged", "object": root.name,
                         "faces": _faces(root, "", openings, merged=True)})
    installations = []
    for node in tree.installations:
        obj = children.get(node.gml_id)
        installations.append({"gml_id": node.gml_id, "type": node.semantic_type,
                              "object": obj.name if obj else "",
                              "function": str(obj.get("bldg:function") or "") if obj else ""})
    members = [root, *descendants_of(root)]
    parts = [c for c in root.children if str(c.get("cgml3_feature") or "") == "BuildingPart"]
    return {
        "gml_id": str(root.get("gml_id") or ""), "name": root.name,
        "type": str(root.get("cgml3_feature") or ""), "lod": object_lod(root),
        "hierarchy": "merged" if merged else "surfaces",
        "attributes": _attributes(root),
        "bbox": _bbox(members),
        "surfaces": surfaces,
        "installations": installations,
        "parts": [inspect_building(p, tolerance) for p in parts],
        "errors": _planarity_errors([o for o in members if o.get("cgml3_feature")], tolerance),
    }


def _inspect_other(obj) -> dict:
    members = [obj, *descendants_of(obj)]
    counts: dict[str, int] = {}
    for o in descendants_of(obj):
        t = str(o.get("cgml3_feature") or "")
        if t:
            counts[t] = counts.get(t, 0) + 1
    return {"gml_id": str(obj.get("gml_id") or ""), "name": obj.name, "type": str(obj.get("cgml3_feature") or ""),
            "lod": object_lod(obj), "attributes": _attributes(obj), "bbox": _bbox(members), "parts": counts}


def inspect(building_gml_id: str | None = None, *, tolerance: float = DEFAULT_TOLERANCE_M, scene=None) -> dict:
    """The scene (or one building) as JSON-ready dict: buildings with surfaces, faces (frame,
    ``can_host`` + reason, openings with ``u/v/width/height``), installations and errors;
    Transportation and CityFurniture features; CRS and offset."""
    from . import georef as gr

    scene = scene or bpy.context.scene
    w = gr.world()
    crs = str(w.get(gr.CRS) or "") if w is not None else ""
    offset = list(getattr(scene, "cgml3_offset", (0.0, 0.0, 0.0)))
    tops = top_level_features(scene)
    by_id = _objects_by_id(scene)
    out = {"schema": SCHEMA, "crs": crs, "offset": _vec(offset, 3), "units": "m",
           "buildings": [], "transportation": [], "city_furniture": [], "other": []}
    if building_gml_id:
        obj = by_id.get(building_gml_id)
        if obj is None or str(obj.get("cgml3_feature") or "") not in BUILDING_TYPES:
            out["error"] = {"code": "NOT_FOUND", "message": f"no Building with gml_id {building_gml_id!r}"}
            return out
        out["buildings"].append(inspect_building(obj, tolerance))
        return out
    for gid, ftype in tops.items():
        obj = by_id.get(gid)
        if obj is None:
            continue
        if ftype in BUILDING_TYPES:
            out["buildings"].append(inspect_building(obj, tolerance))
        elif ftype in TRANSPORTATION_TYPES:
            out["transportation"].append(_inspect_other(obj))
        elif ftype in FURNITURE_TYPES:
            out["city_furniture"].append(_inspect_other(obj))
        else:
            out["other"].append({"gml_id": gid, "type": ftype, "name": obj.name})
    return out


# =========================================================================== commands (A4, B59)
# Every command takes gml_ids and world coordinates, never reads the selection / active object /
# mode, and returns the same dict. A command that changed the scene is one undo step.
ERRORS = {
    "NOT_FOUND": "no object with that gml_id in the scene",
    "BAD_ARGUMENT": "an argument is missing, of the wrong kind or out of range",
    "NOT_A_WALL": "openings go on WallSurface faces only",
    "BAD_FACE": "face index out of range, an opening's hole, or a face without a facade frame",
    "PLACEMENT_REFUSED": "the element does not fit there (outside the face, overlaps an opening, ...)",
    "NOT_A_BUILDING": "the gml_id is not a Building / BuildingPart",
    "ROOF_REFUSED": "the roof does not fit this building (footprint, windows or installations)",
    "NOT_DELETABLE": "this kind of object is not deleted by the agent API",
    "RECORD_BACKED": "the object is managed by the experimental authoring core (flag); use the UI",
    "SCOPE_ERROR": "the export scope selects nothing (empty selection, unknown ids)",
    "EXPORT_FAILED": "the export did not write a file",
    "CLOSE_REFUSED": "the shell cannot be closed here (scene and file coordinates differ by more than the origin)",
    "INTERNAL": "unexpected error in the add-on (see message and the console)",
    "BUSY": "a longer operation the user started is still running; wait for it and call again",
    "REPAIR_NEEDS_REVIEW": "the knowledge base does not allow this repair or review as asked (unsafe, not unattended, no person)",
    "REPAIR_REJECTED": "the repair changed something protected or made a check worse; the building was restored",
    "HOLE_NOT_CLOSED": "deleting the Window / Door would leave its wall open (no hole or notch found); nothing deleted",
    "NO_MATERIAL": "the Window / Door has no material to carry its generic attributes",
}

OPENING_KINDS = ("Window", "Door")
DOOR_TOPOLOGIES = ("AUTO", "FLOATING", "GROUND")


class CommandError(Exception):
    def __init__(self, code, message):
        assert code in ERRORS, code
        super().__init__(message)
        self.code = code


def result(ok=True, error_code="", message="", created=(), changed=(), warnings=(), **extra) -> dict:
    out = {"ok": ok, "error_code": error_code, "message": message, "created": list(created),
           "changed": list(changed), "warnings": list(warnings)}
    out.update(extra)
    return out


def _undo_push(message):
    if background_job.in_step():   # the job pushes one step for all it did
        return
    try:
        bpy.ops.ed.undo_push(message=f"CityGML agent: {message}")
    except Exception:  # background mode / no window: no undo stack to push to
        pass


_commands = 0   # how many commands run inside each other


def _command(fn):
    """Error codes instead of exceptions; one undo step when the command (with those it calls) changed something."""
    import functools

    @functools.wraps(fn)
    def run(*args, **kwargs):
        global _commands
        why = "" if fn.__name__.startswith(("get_", "list_", "find_", "errors", "report_")) else background_job.refusal()
        if why:
            return result(False, "BUSY", why, advice=_error_advice("BUSY"))
        _commands += 1
        try:
            res = fn(*args, **kwargs)
        except Exception as e:  # never raise into the agent
            return _failed(fn.__name__, e, args, kwargs)
        finally:
            _commands -= 1
        if not _commands and res["ok"] and (res["created"] or res["changed"] or res.get("deleted")):
            _undo_push(fn.__name__)
        return res
    return run


def _failed(command, e, args, kwargs) -> dict:
    """The result of a command that raised ``e`` (call it in the ``except``)."""
    import traceback
    code, msg = (e.code, str(e)) if isinstance(e, CommandError) else ("INTERNAL", f"{type(e).__name__}: {e}")
    if code == "INTERNAL":
        traceback.print_exc()
    return result(False, code, msg, advice=_error_advice(code),
                  journal=_journal(command, code, msg, traceback.format_exc(), args, kwargs))


def _journal(command, code, message, tb_text, args, kwargs):
    """Write the failure to the error journal (``error_journal``); what to do next comes back in the result."""
    try:
        from . import error_journal
        return error_journal.record(command, code, message, tb_text, {"args": list(args), **kwargs})
    except Exception:  # noqa: BLE001 - the journal must never hide the real error
        return None


def _error_advice(code):
    """What a refused command means and what to do (``finding_catalog.json``), or None."""
    from . import finding_catalog
    return finding_catalog.error(code)


def _gid(obj) -> str:
    return str(obj.get("gml_id") or "").strip()


def _need(gml_id):
    obj = find_object(str(gml_id or "").strip())
    if obj is None:
        raise CommandError("NOT_FOUND", f"no object with gml_id {gml_id!r}")
    return obj


def _guard_records(objs, what):
    from .authoring_core.blender.guards import refuse_if_record_backed
    msg = refuse_if_record_backed([o for o in objs if o is not None], what)
    if msg:
        raise CommandError("RECORD_BACKED", msg)


def _building(gml_id, parts=False):
    """A top-level Building; ``parts`` also takes a BuildingPart (the geometry check and repair commands)."""
    from ..ops.installation_authoring import building_root
    obj = _need(gml_id)
    root = building_root(obj)
    if root is obj or (parts and root is not None and obj.get("cgml3_feature") == "BuildingPart"):
        return obj
    raise CommandError("NOT_A_BUILDING", f"{gml_id!r} is not a Building{' / BuildingPart' if parts else ''}")


def _wall_surface(wall_id, face):
    """``(SurfaceContext, changed ids)`` for face ``face`` of the WallSurface (or merged building)."""
    from .facade_surface_resolver import (resolve_surface_context, resolve_surface_context_for_face,
                                          surface_needs_split)
    from .lod_helpers import lod_promotion_root
    obj = _need(wall_id)
    if not isinstance(face, int) or obj.type != 'MESH' or not 0 <= face < len(obj.data.polygons):
        raise CommandError("BAD_FACE", f"face {face!r} is not a face of {wall_id!r}")
    merged = not is_boundary_surface(obj)
    if merged and not surface_needs_split(obj, face):
        raise CommandError("NOT_A_WALL", f"{wall_id!r} face {face} is not a CityGML boundary surface")
    if merged:
        mat = face_material(obj.data, obj.data.polygons[face])
        stype = str(mat.get("SurfaceTyp") or mat.get("surface_type") or "") if mat else ""
    else:
        stype = str(obj.get("cgml3_feature") or "")
    if stype not in HOST_TYPES:
        raise CommandError("NOT_A_WALL", f"{wall_id!r} face {face} is a {stype or 'untyped face'}")
    if not merged and face in {fi for fi, _p, _l in wall_interior_ring_faces(obj)}:
        raise CommandError("BAD_FACE", f"{wall_id!r} face {face} is the hole of an opening")
    _guard_records([obj, lod_promotion_root(obj)], "agent placement")
    try:
        surface = resolve_surface_context_for_face(obj, face) if merged else resolve_surface_context(obj, face)
    except ValueError as e:
        raise CommandError("BAD_FACE", str(e))
    return surface, ([wall_id] if merged else [])


def _number(name, val, low=None, high=None, positive=False):
    if isinstance(val, bool) or not isinstance(val, (int, float)) or (positive and val <= 0) \
            or (low is not None and val < low) or (high is not None and val > high):
        rng = "a positive number" if positive else f"a number in [{low}, {high}]"
        raise CommandError("BAD_ARGUMENT", f"{name} must be {rng} (got {val!r})")
    return float(val)


def _placement_kw(source, model_name, model_version, confidence, extras):
    return {"source": source or "agent", "model_name": model_name, "model_version": model_version,
            "confidence": confidence, "extras": dict(extras or {})}


def _kind(kind):
    kind = str(kind or "").strip().capitalize()
    if kind not in OPENING_KINDS:
        raise CommandError("BAD_ARGUMENT", f"kind must be one of {OPENING_KINDS} (got {kind!r})")
    return kind


@_command
def add_opening(wall_id, face, u, v, width=1.2, height=1.4, kind="Window", topology="AUTO",
                depth=None, source="agent", model_name=None, model_version=None, confidence=None,
                extras=None, role=None) -> dict:
    """Put a Window / Door with its centre at ``(u, v)`` (fractions of the face frame) on face
    ``face`` of the WallSurface ``wall_id`` (a merged building is split into surfaces first).
    Door ``topology``: AUTO (bottom within 1 cm of the face bottom = ground notch), FLOATING, GROUND.
    ``role="entrance"`` (Door only, B81): the door stands on the ground as a notch and the export writes
    the building's address on it; ``topology`` must then be AUTO or GROUND. Source, model, version,
    confidence and ``extras`` are written to the file as generic attributes of the opening (X4)."""
    from .facade_placement import (DEFAULT_WINDOW_DEPTH, FacadeElementDefinition, PlacementRequest,
                                   place_semantic_element, provenance_generics, store_opening_generics)
    kind = _kind(kind)
    topology = str(topology or "AUTO").upper()
    if topology not in DOOR_TOPOLOGIES:
        raise CommandError("BAD_ARGUMENT", f"topology must be one of {DOOR_TOPOLOGIES}")
    entrance = _entrance_role(role, kind, topology)
    width, height = _number("width", width, positive=True), _number("height", height, positive=True)
    u, v = _number("u", u, 0.0, 1.0), _number("v", v, 0.0, 1.0)
    depth = DEFAULT_WINDOW_DEPTH if depth is None else _number("depth", depth, 0.0, 2.0)
    surface, changed = _wall_surface(wall_id, face)
    definition = FacadeElementDefinition(
        semantic_type=kind, width=width, height=height, depth=depth, generator_name="agent_api",
        door_touches_ground=None if kind == "Window" or topology == "AUTO" else topology == "GROUND",
        entrance=entrance)
    placement = PlacementRequest(position_uv=(u, v),
                                 **_placement_kw(source, model_name, model_version, confidence, extras))
    try:
        fill = place_semantic_element(definition, surface, placement)
    except (ValueError, RuntimeError, NotImplementedError) as e:
        raise CommandError("PLACEMENT_REFUSED", str(e))
    store_opening_generics(fill, provenance_generics(placement))  # X4
    return result(True, message=f"{kind} {_gid(fill)} on {surface.semantic_id} face {surface.face_indices[0]}",
                  created=[_gid(fill)], changed=changed + [surface.semantic_id], object=fill.name,
                  surface={"gml_id": surface.semantic_id, "face": surface.face_indices[0]},
                  topology=str(fill.get("cgml_authoring_topology") or "ring"),
                  role="entrance" if fill.get("cgml_entrance_door") else None)


# a requested centre further off a face plane than this is not on that face
CORNERS_PLANE_TOL_M = 0.25


def _corner_points(corners):
    """Four points of three numbers each (file coordinates), as Python floats."""
    try:
        pts = [tuple(float(c) for c in p) for p in corners]
    except (TypeError, ValueError):
        raise CommandError("BAD_ARGUMENT", "corners must be four points of three numbers")
    if len(pts) != 4 or any(len(p) != 3 for p in pts):
        raise CommandError("BAD_ARGUMENT", "corners must be four points of three numbers")
    return pts


def _locate_face(centre, wall_id=None, face=None):
    """``(wall_id, face)`` holding the scene point ``centre``: the given face, else the host face whose plane holds it
    within ``CORNERS_PLANE_TOL_M`` and whose frame contains it; the nearest plane wins."""
    best = None
    for b in inspect()["buildings"]:
        for s in b["surfaces"]:
            if wall_id and s["gml_id"] != wall_id:
                continue
            for f in s["faces"]:
                fr = f.get("frame")
                if not f.get("can_host") or not fr or (face is not None and f["index"] != face):
                    continue
                o, u, v = Vector(fr["origin"]), Vector(fr["u_axis"]), Vector(fr["v_axis"])
                rel = Vector(centre) - o
                x, y, d = rel.dot(u), rel.dot(v), rel.dot(u.cross(v).normalized())
                if abs(d) <= CORNERS_PLANE_TOL_M and -1e-6 <= x <= fr["width"] + 1e-6 \
                        and -1e-6 <= y <= fr["height"] + 1e-6 and (best is None or abs(d) < best[0]):
                    best = (abs(d), s["gml_id"], f["index"])
    if best is None:
        raise CommandError("BAD_FACE", f"no wall face holds the point {tuple(round(c, 3) for c in centre)}"
                                       + (f" on {wall_id} face {face}" if wall_id else ""))
    return best[1], best[2]


@_command
def add_opening_from_corners(corners, kind="Window", role=None, wall_id=None, face=None, depth=0.0, source="agent",
                             model_name=None, model_version=None, confidence=None, extras=None) -> dict:
    """Place a Window / Door from its four corners in file coordinates (the CRS of the imported file), for callers
    that measure in the world: headless callers and an agent through ``cgml.agent_call`` use this one function.

    The scene origin is subtracted in Python floats before any ``Vector`` exists (a float32 Vector is half a metre
    per step at a UTM northing). The host face is ``wall_id`` / ``face`` when given, else the face whose plane holds
    the corners' centre within 0.25 m and whose frame contains it. Width, height and centre are measured in that
    face's own frame; a Window or an entrance (``role="entrance"``) is placed with topology AUTO, any other Door
    floats. The result adds ``corner_error_m``: the largest distance from a requested corner to the placed filling."""
    from .facade_placement import surface_uv_from_world_point
    from .shell_closure import _file_offset
    kind = _kind(kind)
    pts = _corner_points(corners)
    off = _file_offset()
    local = [tuple(p[k] - off[k] for k in range(3)) for p in pts]   # doubles, then small numbers
    centre = tuple(sum(q[k] for q in local) / 4.0 for k in range(3))
    wid, fidx = _locate_face(centre, wall_id, face)
    surface, _changed = _wall_surface(wid, fidx)
    o, h, v = Vector(surface.origin_world), Vector(surface.horizontal_axis_world), Vector(surface.vertical_axis_world)
    xs = [(Vector(q) - o).dot(h) for q in local]
    ys = [(Vector(q) - o).dot(v) for q in local]
    width, height = max(xs) - min(xs), max(ys) - min(ys)
    cu, cv = surface_uv_from_world_point(surface, Vector(centre))
    topology = "AUTO" if kind == "Window" or role == "entrance" else "FLOATING"   # only an entrance stands on the ground
    res = add_opening.__wrapped__(wid, fidx, cu, cv, width, height, kind=kind, topology=topology, depth=depth,
                                  source=source, model_name=model_name, model_version=model_version,
                                  confidence=confidence, extras=extras, role=role)
    fill = find_object(res["created"][0])
    placed = [tuple(float(c) + off[k] for k, c in enumerate(fill.matrix_world @ vv.co)) for vv in fill.data.vertices]
    err = max(min(sum((a - b) ** 2 for a, b in zip(p, q)) ** 0.5 for q in placed) for p in pts)
    res.update(wall_id=wid, face=fidx, building_id=surface.building_id, corner_error_m=err,
               requested_size_m=[round(width, 6), round(height, 6)], frame_uv=[cu, cv])
    return res


OPENING_ROLES = ("entrance",)


def _entrance_role(role, kind, topology) -> bool:
    """X7: ``role`` of an opening; True for an entrance door. Refuses a role a Window cannot have and an
    entrance that is asked to float."""
    if role is None or role == "":
        return False
    if role not in OPENING_ROLES:
        raise CommandError("BAD_ARGUMENT", f"role must be None or one of {OPENING_ROLES} (got {role!r})")
    if kind != "Door":
        raise CommandError("BAD_ARGUMENT", "role 'entrance' is for a Door only")
    if str(topology or "AUTO").upper() == "FLOATING":
        raise CommandError("BAD_ARGUMENT", "an entrance door stands on the ground: topology FLOATING is refused")
    return True


@_command
def set_attributes(gml_id, attributes) -> dict:
    """X4: merge ``attributes`` (name -> str / int / float / bool) into the generic attributes a Window /
    Door writes to the file. Other objects are refused (their attributes have their own editors)."""
    from .facade_placement import store_opening_generics
    obj = _need(gml_id)
    if not is_opening(obj):
        raise CommandError("BAD_ARGUMENT", f"{gml_id!r} is not a Window / Door")
    if not isinstance(attributes, dict) or not attributes:
        raise CommandError("BAD_ARGUMENT", "attributes must be a non-empty dict")
    bad = [k for k, v in attributes.items()
           if not str(k).strip() or str(k).startswith("cgml") or not isinstance(v, (str, int, float, bool))]
    if bad:
        raise CommandError("BAD_ARGUMENT", f"attribute names must be non-empty, not cgml*, values scalar: {bad}")
    _guard_records([obj], "agent attributes")
    mats = store_opening_generics(obj, {str(k): v for k, v in attributes.items()})
    if not mats:
        raise CommandError("NO_MATERIAL", f"{gml_id!r} has no material to carry generic attributes")
    return result(True, message=f"{len(attributes)} attribute(s) on {gml_id}", changed=[gml_id], materials=mats)


@_command
def add_openings_grid(wall_id, face, columns, rows, width=1.2, height=1.4, step_x=2.5, step_z=3.0,
                      origin_uv=(0.2, 0.3), kind="Window", source="agent", model_name=None,
                      model_version=None, confidence=None, extras=None) -> dict:
    """``columns`` x ``rows`` openings; the first centre at ``origin_uv`` of the face frame, then
    ``step_x`` metres along the wall and ``step_z`` metres up. Those that do not fit are skipped."""
    from ..ops.opening_authoring import array_openings
    from .facade_placement import surface_world_point_from_uv
    kind = _kind(kind)
    columns, rows = int(_number("columns", columns, 1, 50)), int(_number("rows", rows, 1, 50))
    width, height = _number("width", width, positive=True), _number("height", height, positive=True)
    step_x, step_z = _number("step_x", step_x, positive=True), _number("step_z", step_z, positive=True)
    try:
        origin_uv = (_number("origin_uv", origin_uv[0], 0.0, 1.0), _number("origin_uv", origin_uv[1], 0.0, 1.0))
    except (TypeError, IndexError):
        raise CommandError("BAD_ARGUMENT", "origin_uv is two fractions in [0, 1]")
    surface, changed = _wall_surface(wall_id, face)
    wall = bpy.data.objects[surface.object_name]
    centre = surface_world_point_from_uv(surface, origin_uv)
    kw = _placement_kw(source, model_name, model_version, confidence, extras)
    created, failed = array_openings(
        wall, centre, Vector(surface.horizontal_axis_world), Vector(surface.vertical_axis_world), kind,
        width, height, columns, rows, step_x, step_z, placement_kw=kw)
    from .facade_placement import PlacementRequest, provenance_generics, store_opening_generics
    for obj in created:  # X4
        store_opening_generics(obj, provenance_generics(PlacementRequest(**kw)))
    skipped = [{"column": c, "row": r, "reason": why} for c, r, why in failed]
    if not created:
        return result(False, "PLACEMENT_REFUSED", f"none of the {columns * rows} {kind.lower()}s fit",
                      skipped=skipped)
    return result(True, message=f"{len(created)} {kind.lower()}(s) placed, {len(skipped)} skipped",
                  created=[_gid(o) for o in created], changed=changed + [surface.semantic_id],
                  warnings=[f"{len(skipped)} did not fit"] if skipped else [], skipped=skipped)


def _vector3(name, value):
    try:
        vec = Vector([float(c) for c in value])
    except (TypeError, ValueError):
        vec = None
    if vec is None or len(vec) != 3:
        raise CommandError("BAD_ARGUMENT", f"{name} is three numbers (world x, y, z)")
    return vec


def _choice(name, value, items):
    ids = [i[0] for i in items]
    if value not in ids:
        raise CommandError("BAD_ARGUMENT", f"{name} must be one of {ids} (got {value!r})")
    return value


@_command
def add_balcony(building_id, point, normal, kind="PROJECTING", width=3.0, depth=1.4, railing=1.0,
                corner_side="END", offset=0.0) -> dict:
    """A balcony on the wall at world ``point`` (floor level; for CORNER the building corner),
    ``normal`` = the wall's outward horizontal normal (``inspect`` face ``normal``)."""
    from ..ops.installation_authoring import BALCONY_TYPES, CORNER_SIDES, make_balcony
    root = _building(building_id)
    _choice("kind", kind, BALCONY_TYPES)
    _choice("corner_side", corner_side, CORNER_SIDES)
    width, depth = _number("width", width, positive=True), _number("depth", depth, positive=True)
    railing, offset = _number("railing", railing, 0.0, 5.0), _number("offset", offset, -100.0, 100.0)
    p, n = _vector3("point", point), _vector3("normal", normal)
    flat = Vector((n.x, n.y, 0.0))
    if n.length == 0 or flat.length < 0.7 * n.length:
        raise CommandError("BAD_ARGUMENT", "normal must be horizontal (a wall's outward normal)")
    _guard_records([root], "agent balcony")
    obj = make_balcony(bpy.context, root, p, flat.normalized(), kind, width, depth, railing, corner_side, offset)
    return result(True, message=f"Balcony {_gid(obj)} on {building_id}", created=[_gid(obj)],
                  changed=[building_id], object=obj.name)


@_command
def add_chimney(building_id, point, normal=(0.0, 0.0, 1.0), kind="SQUARE", size=0.6, above_ridge=0.8) -> dict:
    """A chimney through the roof at world ``point``; ``normal`` = the roof face normal."""
    from ..ops.installation_authoring import CHIMNEY_TYPES, make_chimney
    root = _building(building_id)
    _choice("kind", kind, CHIMNEY_TYPES)
    size, above_ridge = _number("size", size, positive=True), _number("above_ridge", above_ridge, 0.0, 20.0)
    p, n = _vector3("point", point), _vector3("normal", normal)
    if n.length == 0 or n.normalized().z < 0.2:
        raise CommandError("BAD_ARGUMENT", "normal must point up (a roof face's normal)")
    _guard_records([root], "agent chimney")
    obj = make_chimney(bpy.context, root, p, n.normalized(), kind, size, above_ridge)
    return result(True, message=f"Chimney {_gid(obj)} on {building_id}", created=[_gid(obj)],
                  changed=[building_id], object=obj.name)


@_command
def add_roof(building_id, roof_type="3100", pitch=35.0, ridge_along_long=True, flip=False) -> dict:
    """A parametric LoD2 roof (AdV roofType code) on an authored building without openings or
    installations. The surfaces are rebuilt: their gml_ids change."""
    from ..ops.roof_authoring import ROOF_ITEMS, put_roof, roof_target_for
    root = _building(building_id)
    roof_type = _choice("roof_type", str(roof_type), ROOF_ITEMS)
    pitch = _number("pitch", pitch, 0.0, 75.0)
    target, reason = roof_target_for(root)
    if target is None:
        raise CommandError("ROOF_REFUSED", reason)
    _guard_records([target, *descendants_of(target)], "agent roof")
    try:
        parts = put_roof(bpy.context, target, roof_type, pitch, bool(ridge_along_long), bool(flip))
    except ValueError as e:
        raise CommandError("ROOF_REFUSED", str(e))
    return result(True, message=f"roof {roof_type} on {len(parts)} part(s)",
                  changed=[_gid(target)] + [_gid(p) for p in parts if p is not target])


@_command
def delete_feature(gml_id) -> dict:
    """Delete a Window / Door (its wall is closed again, B55), an installation, a CityFurniture
    or a whole Building. Boundary surfaces are refused (the shell would open)."""
    from .facade_placement import close_opening
    from .lod_helpers import lod_promotion_root
    obj = _need(gml_id)
    feat = str(obj.get("cgml3_feature") or "")
    _guard_records([obj, lod_promotion_root(obj)], "agent delete")
    changed, msg = [], ""
    if is_opening(obj):
        wall = obj.parent
        msg = close_opening(obj)
        if not msg:  # X2: deleting the filling would leave the hole open; the scene stays as it was
            raise CommandError("HOLE_NOT_CLOSED", f"no hole or door notch of {gml_id!r} was found in its wall; "
                                                  "nothing deleted")
        changed = [_gid(wall)] if wall is not None else []
    elif feat not in BUILDING_TYPES + ("BuildingInstallation",) + FURNITURE_TYPES:
        raise CommandError("NOT_DELETABLE", f"{feat or obj.type} objects are not deleted by the agent API "
                                            "(a boundary surface would open the building's shell)")
    tree = [obj, *descendants_of(obj)]
    deleted = [_gid(o) for o in tree if _gid(o)]
    for o in reversed(tree):
        bpy.data.objects.remove(o)
    return result(True, message=f"deleted {gml_id}" + (f"; {msg}" if msg else ""), changed=changed,
                  deleted=deleted)


def _planarity_scope(building_id):
    background_job.leave_edit_mode()
    if building_id:
        root = _need(building_id)
        objs = [root, *descendants_of(root)]
    else:
        objs = list(bpy.context.scene.objects)
    return sorted((o for o in objs if o.type == 'MESH' and o.get("cgml3_feature") and o.mode != 'EDIT'),
                  key=lambda o: o.name)


@_command
def check_planarity(building_id=None, tolerance=DEFAULT_TOLERANCE_M) -> dict:
    """Polygons off their best-fit plane by more than ``tolerance`` (CityDoctor GE_P_NON_PLANAR)."""
    tolerance = _number("tolerance", tolerance, positive=True)
    faces = _planarity_errors(_planarity_scope(building_id), tolerance)
    return result(True, message=f"{len(faces)} non-planar polygon(s)", faces=faces, count=len(faces))


@_command
def fix_planarity(building_id=None, tolerance=DEFAULT_TOLERANCE_M) -> dict:
    """Flatten the non-planar polygons (B55); returns the count before and after."""
    from .planarity import flatten
    tolerance = _number("tolerance", tolerance, positive=True)
    objs = _planarity_scope(building_id)
    bad = [o for o in objs if non_planar_faces(o, tolerance)]
    before = sum(len(non_planar_faces(o, tolerance)) for o in bad)
    after = flatten(objs, tolerance) if bad else 0
    return result(True, message=f"non-planar polygons {before} -> {after}", changed=[_gid(o) for o in bad],
                  warnings=[f"{after} polygon(s) still off-plane"] if after else [], before=before, after=after)


@_command
def export(path, version="3.0", scope="SCENE", gml_ids=None, xsd=True, format="citygml", seq=False,
           precision=3, textures=None, keep_solid_refs=True) -> dict:
    """Write a CityGML file, or with ``format="cityjson"`` a CityJSON 2.0 file (``seq``: CityJSONSeq,
    ``precision``: decimals; Building, CityFurniture and Transportation in the CityJSON core profile, where
    Section / Intersection / TrafficSpace are flattened into their road and a Track is not written: the
    counts are in ``export["reduced"]`` / ``export["not_written"]`` and in the warnings). ``scope``: SCENE (default), SELECTION or IDS
    (``gml_ids``). ``textures``: write texture images + coordinates (None: the Save tab's "Export textures",
    off by default). ``keep_solid_refs`` (CityGML): write each building's lodNSolid as XLinks to its boundary
    polygons (B48; authored buildings always get one). The result has the written / skipped top-level ids and the
    XSD result (CityGML) or the self-check result (CityJSON); geometry is not checked."""
    return _export(path, version, scope, gml_ids, xsd, format, seq, precision, textures, keep_solid_refs)


def _export(path, version, scope, gml_ids, xsd, format, seq, precision, textures, keep_solid_refs) -> dict:
    import os
    from . import export_scope
    from ..ops import export_gml
    if format not in ("citygml", "cityjson"):
        raise CommandError("BAD_ARGUMENT", "format is 'citygml' or 'cityjson'")
    if format == "citygml" and str(version) not in ("2.0", "3.0"):
        raise CommandError("BAD_ARGUMENT", "version is '2.0' or '3.0'")
    ctx = bpy.context
    ids = export_scope.parse_ids(gml_ids or [])
    textures = ctx.scene.cgml3.export_textures if textures is None else bool(textures)
    try:
        export_scope.validate_scope(ctx.view_layer, ctx.scene, scope, ids)
    except ValueError as e:
        raise CommandError("SCOPE_ERROR", str(e))
    path = os.path.abspath(str(path))
    if format == "cityjson":
        return _export_cityjson(ctx, path, scope, ids, bool(seq), int(precision), textures)
    if not path.lower().endswith(".gml"):
        raise CommandError("BAD_ARGUMENT", "path must end with .gml")
    opt = export_gml.options(citygml_version=str(version), scope=scope, scope_gml_ids=",".join(ids), xsd=bool(xsd),
                             textures=textures, write_lod_solid_refs=bool(keep_solid_refs))
    try:
        rec = export_gml.run_now(f"Exporting {os.path.basename(path)}",
                                 lambda job: export_gml.file_steps(job, path, opt))
    except Exception as e:  # noqa: BLE001 - the reason is the answer
        raise CommandError("EXPORT_FAILED", f"CityGML Export failed: {e}") from e
    return result(True, message=export_scope.summary(rec) + f"; XSD {rec.get('xsd')}; geometry not checked",
                  warnings=_export_warnings(rec), export=rec)


def _export_warnings(rec) -> list:
    from . import export_scope
    warnings = []
    if rec["skipped"]:
        warnings.append(f"{rec['skipped_count']} top-level feature(s) not written")
    if rec.get("geometry_skipped"):
        warnings.append(export_scope.skipped_text(rec["geometry_skipped"]))
    if rec.get("xsd") == "invalid":
        warnings.append("XSD validation failed (see the citygml_xsd_check text block)")
    return warnings


def _export_cityjson(ctx, path, scope, ids, seq, precision, textures) -> dict:
    """CJ-03: the operator's path (``ops/export_cityjson.export_file``); an old file at ``path`` is
    only replaced once the new one passed the self-check."""
    from . import export_scope
    from . import cjval
    from .cityjson_reader import CityJSONError
    from ..ops import export_gml
    from ..ops.export_cityjson import export_steps
    if not path.lower().endswith(".jsonl" if seq else ".json"):
        raise CommandError("BAD_ARGUMENT", "path must end with .jsonl (seq=True)" if seq else "path must end with .json")
    try:
        rec = export_gml.run_now("Exporting CityJSON", lambda job: export_steps(
            job, path, scope, ids, seq, precision, textures))
    except ValueError as e:
        raise CommandError("EXPORT_FAILED", str(e))
    except CityJSONError as e:
        raise CommandError("EXPORT_FAILED", str(e))
    warnings = [export_scope.no_function_text(rec)] if rec["no_function"] else []
    if rec["skipped"]:
        warnings.append(f"{rec['skipped_count']} top-level feature(s) not written")
    if rec.get("geometry_skipped"):
        warnings.append(export_scope.skipped_text(rec["geometry_skipped"]))
    warnings += rec["notes"]
    return result(True, message=export_scope.summary(rec) + "; self-check passed; " + cjval.text(rec) + "; "
                  "geometry not checked", warnings=warnings, export=rec)


@_command
def save_cityjson_source(path=None, dry_run=False) -> dict:
    """CJ-06: write the changed, new and deleted buildings back into the CityJSON file the scene was
    opened from (``path``: needed when the scene has several sources). ``dry_run``: only the change
    summary (``export``: changed / new / deleted ids, kept and lost counts), nothing written."""
    from . import cityjson_open as co
    from . import cjval
    from . import export_scope
    from . import georef as gr
    from .cityjson_reader import CityJSONError
    from ..ops.export_cityjson import save_source
    srcs = list(co.sources(gr.world()))
    if not srcs:
        raise CommandError("BAD_ARGUMENT", "the scene was not opened from a CityJSON file")
    if path is None:
        if len(srcs) > 1:
            raise CommandError("BAD_ARGUMENT", "several CityJSON sources, pass path: " + ", ".join(srcs))
        path = srcs[0]
    warnings = []
    try:
        rec = save_source(bpy.context, str(path), dry_run=bool(dry_run),
                          report=lambda level, text: warnings.append(text))
    except (ValueError, CityJSONError) as e:
        raise CommandError("EXPORT_FAILED", str(e))
    what = "would be written (dry run, nothing written)" if dry_run else "written"
    return result(True, message=f"{export_scope.summary(rec)}; {what}; self-check {rec['self_check']}; "
                  + cjval.text(rec), warnings=warnings + rec["notes"][1:], export=rec)


# =========================================================================== error journal
@_command
def errors() -> dict:
    """What failed so far on this machine, one row per error ``signature``, most frequent first (``error_journal``):
    ``{signature, command, code, message, count, first, last, known}``. ``developer``: the add-on runs from a git
    checkout (fix errors yourself) or not (report them with ``report_issue``)."""
    from . import error_journal
    rows = error_journal.summary()
    return result(True, message=f"{len(rows)} different error(s), {sum(r['count'] for r in rows)} failure(s) recorded",
                  errors=rows, developer=error_journal.developer_mode(), journal=error_journal.journal_path())


@_command
def report_issue(signature) -> dict:
    """The GitHub issue for one recorded error: ``title``, ``body`` (paths removed), ``url`` (pre-filled 'new issue'
    page), ``search_url`` (check it was not reported already) and a ``gh`` command. Sends nothing: open the url or run
    the command only after the user agreed; it is posted under their GitHub account."""
    from . import error_journal
    draft = error_journal.issue_draft(str(signature or "").strip())
    if draft is None:
        raise CommandError("NOT_FOUND", f"no error with signature {signature!r} in the journal (see errors())")
    return result(True, message=f"issue draft for {draft['signature']}; nothing sent", **draft)


@_command
def findings_file(building_id, path, citydoctor=False, version="3.0") -> dict:
    """Check one building and write its error file (``city-modeler-findings/1`` JSON at ``path``): every finding with
    what it means, where it is, and whether a repair button fixes it (``auto``) or it waits for a person or an agent
    (``operator``). ``citydoctor``: see ``validate``. Changes nothing in the scene."""
    import json
    import os
    from . import finding_catalog
    gid = str(building_id or "").strip()
    _building(gid, parts=True)
    res = validate.__wrapped__([gid], version, citydoctor)
    source = os.path.basename(str(path))
    rep = finding_catalog.building_findings(gid, res["buildings"].get(gid, {}), source=source)
    for part, checked in res["buildings"].items():  # a Building's parts carry their own findings
        if part != gid:
            sub = finding_catalog.building_findings(part, checked)
            for item in sub["findings"]:
                item.setdefault("ids", {})["building"] = part
            rep["findings"] += sub["findings"]
            rep["open"] += sub["open"]
            rep["operator"] += sub["operator"]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    return result(True, message=f"{rep['open']} finding(s), {rep['operator']} waiting for an operator; written to "
                                f"{os.path.basename(str(path))}", report=rep)


# =========================================================================== validation (A5, B60)
LAST_VALIDATION_KEY = "cgml_last_validation"
FIXED_KEY = "cgml_fixed"   # attempt ids of the repairs a person started: Ctrl+Z takes them out again


def _now() -> str:
    """When a check ran, as stored with its result (compared as text, shown in Copy Agent Prompt)."""
    import time
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _ids(building_ids):
    if building_ids is None:
        return []
    if isinstance(building_ids, str):
        return [building_ids]
    return [str(i) for i in building_ids]


def citydoctor_validator():
    """The CityDoctor validator command (Preferences, else CITYDOCTOR_VALIDATE_SH), or None."""
    from ..ops.browse_gml import pref
    from .citydoctor import validator_path
    return validator_path(pref("citydoctor_validator", ""))


def merge_validation(checks: dict, cd: dict | None) -> dict:
    """Per building ``{"checks", "details", "closed", "citydoctor"}`` from both sources."""
    out = {}
    for gid in sorted(set(checks) | set((cd or {}).get("buildings", {}))):
        c = checks.get(gid, {})
        out[gid] = {"checks": c.get("codes", {}), "details": c.get("details", {}), "closed": c.get("closed"),
                    "citydoctor": (cd or {}).get("buildings", {}).get(gid) if cd else None}
    return out


CITYDOCTOR_WAIT_S = 60  # Blender's window does not react meanwhile; the CityDoctor button runs in the background

_written_files = None  # what ``_written`` exported, while ``reusing_exports`` is open


@contextmanager
def reusing_exports(files=None):
    """Inside this block a check or repair reads the last temporary export of a building again as long as nothing on
    the building changed (``commit_citydb.fingerprint``). One operator's run at most: visibility, export settings and
    scene origin are not compared. The files are deleted at the end; with ``files`` (a list, shared with the job that
    follows) the caller does that with ``drop_files``."""
    global _written_files
    outer = _written_files
    if outer is None:
        _written_files = [] if files is None else files
    written = _written_files
    try:
        yield
    finally:
        _written_files = outer
        if outer is None and files is None:
            drop_files(written)


STALE = "The scene changed while checking. These results are for the earlier state: run Check Geometry again."


def outdated(job, checks, cd=None) -> bool:
    """The scene changed since the job wrote the file: then what is no longer in it leaves the results, and the stored
    check says ``stale``."""
    if not job.scene_changed():
        return False
    here = _objects_by_id(job.scene())
    for found in (checks, (cd or {}).get("buildings") or {}):
        for gid in [g for g in found if g not in here]:
            del found[gid]
    return True


def _stored_paths() -> set:
    """The files the stored checks of this .blend name: a finding is looked up in them."""
    import json
    return {json.loads(s.get(LAST_VALIDATION_KEY) or "{}").get("path") for s in bpy.data.scenes}


def drop_files(files) -> None:
    import shutil
    keep = _stored_paths()
    for f in files:
        if f["path"] not in keep:
            shutil.rmtree(os.path.dirname(f["path"]), ignore_errors=True)


def store_check(scene, doc, ids=(), replace=False) -> None:
    """Keep ``doc`` as the last check of ``scene``; ``replace``: the file of the one before goes. A check of some
    buildings (``ids``) replaces only their results. ``doc["prints"]``: the state each building was checked in. The list
    is up to date while the scene is all of them together (``scene``)."""
    import json
    old = json.loads(scene.get(LAST_VALIDATION_KEY) or "{}")
    before, was = old.get("buildings") or {}, old.get("prints") or {}
    again = {*ids, *doc["buildings"], *(was.keys() - doc["prints"].keys() & before.keys())}   # the last: deleted since
    if ids and not old.get("left_out_only") and before.keys() - again:
        new = dict(doc["buildings"])
        prints = {g: p for g, p in was.items() if g not in again} | {
            g: p for g, p in doc["prints"].items() if g in again}
        for g, b in new.items():
            said = before.get(g, {}).get("citydoctor")
            if said and b["citydoctor"] is None:   # not asked now: its word stays, about the state it saw
                new[g] = {**b, "citydoctor": said}
                prints[g] = was.get(g, 0)
        doc = {"path": doc["path"], "time": old.get("time"), "stale": bool(old.get("stale") or doc["stale"]),
               "buildings": {g: b for g, b in before.items() if g not in again} | new, "prints": prints}
    scene[LAST_VALIDATION_KEY] = json.dumps({**doc, "scene": background_job.add_prints(doc["prints"].values())})
    REGISTRY.mark_dirty()  # a custom property sends no depsgraph update: the panels ask again
    if replace and old.get("path") and temp_folders.ours(os.path.dirname(old["path"])):
        drop_files([{"path": old["path"]}])


def _written(gml_ids, version, **how) -> dict:
    from ..ops import export_gml
    return export_gml.run_now("Checking geometry", lambda job: _written_steps(job, gml_ids, version, **how))


def _written_steps(job, gml_ids, version, only=True, xsd=True, back=None, record=True):
    """A temporary CityGML file of these buildings (none: the scene): ``{"path", "res": the export's result, "state":
    geometry_checks.read_buildings once asked for}``. ``only=False``: the file may hold other buildings too.
    ``back``: what ``background_job.leave_edit_mode`` gave; that mode comes back once the scene is read (B85).
    ``record=False`` (inside ``reusing_exports``): the geometry alone is wanted, so ``res`` may be None and only these
    buildings are read, not the whole scene."""
    import os
    import shutil
    import tempfile
    from ..ops import export_gml
    from ..ops.commit_citydb import fingerprint
    from .export_scope import identity_conflicts, top_level_feature_objects, validate_scope
    from .object_helpers import children_map
    # the export's IDS scope takes top-level features only: a BuildingPart goes out with its whole Building
    with scene_maps():
        ids, now, selected = set(scope_ids([_need(g) for g in gml_ids])), {}, None
    if ids and _written_files is not None:
        bpy.context.view_layer.update()  # a new object's world matrix is part of the fingerprint
        roots, kids = scene_map("tops", lambda: top_level_feature_objects(bpy.context.scene)), children_map()
        for i, g in enumerate(ids, 1):
            if g in roots:
                now[g] = fingerprint(roots[g], kids=kids)
            yield background_job.progress(i, len(ids), "buildings read")
        for f in reversed(_written_files):
            if f["version"] == version and (ids == set(f["prints"]) if only else ids <= set(f["prints"])) \
                    and all(now.get(g) == f["prints"][g] for g in ids):
                background_job.edit_mode_again(back)
                if not record:
                    return f
                if f["res"] is None:
                    rec = yield from export_gml.record_steps(bpy.context.scene, f["path"], f["opt"], f["skipped"])
                    f["res"] = {"export": rec, "warnings": _export_warnings(rec)}
                rec = f["res"]["export"]
                if xsd and rec["xsd"] == "not run":
                    yield from export_gml.xsd_steps(job, f["path"], SimpleNamespace(citygml_version=version), rec)
                    f["res"]["warnings"] = _export_warnings(rec)
                return f
        if not record and ids <= set(roots) and not scene_map("conflicts", lambda: identity_conflicts(bpy.context.scene)):
            selected = [roots[g] for g in ids if roots[g].visible_get()] or None   # else ``validate_scope`` says what is wrong
    ctx, scope = bpy.context, "IDS" if gml_ids else "SCENE"
    try:
        if selected is None:
            validate_scope(ctx.view_layer, ctx.scene, scope, sorted(ids))
    except ValueError as e:
        raise CommandError("SCOPE_ERROR", str(e))
    opt = export_gml.options(citygml_version=str(version), scope=scope, scope_gml_ids=",".join(sorted(ids)), xsd=xsd)
    # kept: its path is in the answer, a finding is looked up in it
    path = os.path.join(tempfile.mkdtemp(prefix=temp_folders.CHECK_PREFIX), "validate.gml")
    try:
        with export_gml.new_ids() as made:
            try:
                export_gml.preflight()
                rec = yield from export_gml.write_gml_steps(job, opt, path, made, selected=selected,
                                                            record=selected is None)
            finally:   # before the user may go on working
                background_job.edit_mode_again(back)
            if xsd and selected is None:
                yield from export_gml.xsd_steps(job, path, opt, rec)
    except BaseException as e:
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)
        if not isinstance(e, Exception) or isinstance(e, background_job.JobCancelled):
            raise
        raise CommandError("EXPORT_FAILED", f"the buildings could not be written to the file to check: {e}") from e
    f = {"path": path, "res": None, "opt": opt, "skipped": rec, "version": version, "prints": now} if selected else \
        {"path": path, "res": {"export": rec, "warnings": _export_warnings(rec)}, "version": version, "prints": now}
    if now:
        _written_files.append(f)
    return f


@_command
def validate(building_ids=None, version="3.0", citydoctor=False, tolerance=NON_PLANAR_TOL) -> dict:
    """Export the buildings (all when ``building_ids`` is empty) to a temporary file and check what
    was written: closed shell (open edges, T-junctions), ring self-intersection, non-planar polygons,
    fillings without a hole; with ``citydoctor`` also run CityDoctor when it is set up (Blender does not react
    meanwhile, at most ``CITYDOCTOR_WAIT_S``: ask for it only when its answer is needed). Changes
    nothing in the scene. ``buildings``: ``{gml_id: {"checks": {code: n}, "details", "closed",
    "citydoctor": {code: n} | None}}``; ``advice``: ``{code: what it means, the repair code / button, what to do by
    hand}`` for every code found (``finding_catalog.json``)."""
    from ..ops import export_gml
    return export_gml.run_now("Checking geometry", lambda job: check_steps(job, building_ids, version, citydoctor,
                                                                           tolerance))


def check_steps(job, building_ids, version, citydoctor=False, tolerance=NON_PLANAR_TOL, back=None):
    """``validate`` as the steps of a job; the user can go on working once the file is written."""
    import json
    from . import citydoctor as cdr
    from . import geometry_checks
    job.watched = True
    ids = _ids(building_ids)
    with scene_maps():
        asked = [_building(gid, parts=True) for gid in ids]
    keep = None
    if any(o.get("cgml3_feature") == "BuildingPart" for o in asked):  # the file holds the whole Building
        keep = {_gid(m) for o in asked for m in [o, *descendants_of(o)]
                if m.get("cgml3_feature") in BUILDING_TYPES}
    tolerance = _number("tolerance", tolerance, positive=True)
    written = yield from _written_steps(job, ids, version, back=back)
    path, res = written["path"], written["res"]
    job.set_progress(0, 0, "checking the geometry in the file")
    checks = geometry_checks.add_left_out(
        (yield background_job.in_thread(geometry_checks.check_file, path, tolerance, free=True)),
        res["export"].get("geometry_skipped"))
    warnings, cd = [], None
    if citydoctor:
        validator = citydoctor_validator()
        if validator is None:
            warnings.append("CityDoctor is not set up (Preferences > CityDoctor validator); only the "
                            "add-on's own checks ran")
        else:
            try:
                job.set_progress(0, 0, f"running CityDoctor (up to {CITYDOCTOR_WAIT_S} s)")
                cd = yield background_job.in_thread(lambda: cdr.parse_report(
                    cdr.run(validator, path, timeout=CITYDOCTOR_WAIT_S, cancelled=job.cancelled)), free=True)
            except background_job.JobCancelled:
                raise
            except Exception as e:  # noqa: BLE001 - Java / report problems are a warning, the checks stand
                warnings.append(f"CityDoctor failed: {e}")
    if keep is not None:
        checks = {k: v for k, v in checks.items() if k in keep}
        if cd:
            cd["buildings"] = {k: v for k, v in cd.get("buildings", {}).items() if k in keep}
    stale = outdated(job, checks, cd)
    buildings = merge_validation(checks, cd)
    from . import finding_catalog
    found = set(geometry_checks.summary(checks)) | set((cd or {}).get("global") or {})
    out = {"path": path, "xsd": res["export"].get("xsd"), "buildings": buildings,
           "summary": geometry_checks.summary(checks), "citydoctor": cd["global"] if cd else None,
           "advice": finding_catalog.advice(sorted(found)), "time": _now(), "stale": stale}
    store_check(job.scene(), {**out, "prints": job.prints()}, ids)
    bad = sum(1 for b in buildings.values() if b["checks"] or b["citydoctor"])
    return result(True, message=f"{len(buildings)} building(s) checked, {bad} with findings; XSD {out['xsd']}",
                  warnings=[STALE] * stale + warnings + res["warnings"], **out)


# =========================================================================== repair (A6, B61)
REPAIR_CODES = ("GE_P_NON_PLANAR", "SE_BS_UNFRAGMENTED", "GE_S_NOT_CLOSED", "GE_S_NOT_CLOSED_FILL", "GE_REDRAW",
                "CGML_FILLING_RELINK", "GE_S_SELF_INTERSECTION", "GE_P_NON_PLANAR_SPLIT", "GE_P_NEEDLE_HOLE",
                "GE_DEGENERATE_POLYGON")


def _shells(root):
    """``[(Building or BuildingPart, its boundary surface objects)]`` under ``root``."""
    from .ring_opening_sync import building_ancestor
    owners = {}
    for o in [root, *descendants_of(root)]:
        if o.type == 'MESH' and is_boundary_surface(o):
            owners.setdefault(building_ancestor(o), []).append(o)
    return [(b, objs) for b, objs in owners.items() if b is not None]


def _installations(root):
    return [o for o in descendants_of(root)
            if o.type == 'MESH' and str(o.get("cgml3_feature") or "") == "BuildingInstallation"]


def _count(code, shells, tolerance, angle_deg, installations=()):
    from . import geometry_repair as gr
    if code in ("GE_P_NON_PLANAR", "GE_P_NON_PLANAR_SPLIT"):
        return sum(len(non_planar_faces(o, tolerance)) for _b, objs in shells for o in objs)
    if code == "SE_BS_UNFRAGMENTED":  # building surfaces are objects, installation surfaces materials (B40)
        return sum(len(gr.unfragmented(objs, angle_deg)) for _b, objs in shells) +             sum(len(gr.unfragmented_material_surfaces(i, angle_deg)) for i in installations)
    if code == "GE_S_NOT_CLOSED":
        return sum(len(gr.t_junctions(objs)) for _b, objs in shells)
    return sum(len(gr.self_intersections(objs)) for _b, objs in shells)


def _closure_state(gid_by_owner, version):
    """Export the given buildings to a temp file and read them back: ``{gml_id: building dict}``."""
    from . import geometry_checks
    f = _written(gid_by_owner, version, only=False, xsd=False, record=False)
    if "state" not in f:
        f["state"] = geometry_checks.read_buildings(f["path"])
    return f["state"]


def shell_steps(job, gml_ids, version):
    """Before the repairs of many buildings (inside ``reusing_exports``): one file with all of them, read once. Those that
    close a shell export only the buildings that changed since."""
    from . import geometry_checks
    try:
        f = yield from _written_steps(job, gml_ids, version, only=False, xsd=False)
    except CommandError:   # each repair says what is wrong with its building
        return
    f["state"] = yield background_job.in_thread(geometry_checks.read_buildings, f["path"])


def _close_shell(root, shells, version):
    """GE_S_NOT_CLOSED_FILL: weld T-junctions, then close what is still open (see ``shell_closure``)."""
    from . import geometry_repair as gr
    from . import shell_closure as sc
    top = _gid(root)
    touched = set()
    removed = sum(gr.remove_duplicate_faces(os_) for _b, os_ in shells)
    welded = sum(gr.weld_t_junctions(os_, touched=touched) for _b, os_ in shells)
    owners = {_gid(b): b for b, _os in shells}
    state = _closure_state([top], version)
    created, before, notes = [], 0, []
    for gid, owner in owners.items():
        bldg = state.get(gid)
        if not bldg:
            continue
        plan = sc.plan_closure(bldg)
        before += plan["open_edges"]
        if plan["doubled"] or plan["stuck"]:
            notes.append(f"{gid}: {plan['doubled']} edge(s) used twice in one direction, "
                         f"{plan['stuck']} edge(s) in chains that do not close: not closed here")
        if not plan["polygons"]:
            continue
        if not sc.check_offset(owner, bldg):
            raise CommandError("CLOSE_REFUSED", "scene and file coordinates differ by more than the scene origin "
                               "(CRS change or per-object origin); close the shell after exporting in the scene CRS")
        created += [_gid(o) for o in sc.add_closure_objects(owner, plan["polygons"])]
    after = before
    if created:
        state = _closure_state([top], version)
        after = sum(sc.plan_closure(b)["open_edges"] for g, b in state.items() if g in owners)
    if after:  # what is left are loops narrower than 3 mm that the weld could not take: close them as thin polygons
        state = _closure_state([top], version)
        extra = 0
        for gid, owner in owners.items():
            bldg = state.get(gid)
            plan = sc.plan_closure(bldg, min_width=0.0) if bldg else None
            if plan and plan["polygons"]:
                created += [_gid(o) for o in sc.add_closure_objects(owner, plan["polygons"])]
                extra += len(plan["polygons"])
        if extra:
            notes.append(f"{extra} thin polygon(s) (under 3 mm wide) added to close what was left; CityDoctor may call "
                         "them self-intersecting rings")
            state = _closure_state([top], version)
            after = sum(sc.plan_closure(b)["open_edges"] for g, b in state.items() if g in owners)
    warnings = notes + ([f"{after} open edge(s) still found"] if after else [])
    return result(True, message=f"GE_S_NOT_CLOSED_FILL: {before} -> {after} open edge(s), {len(created)} closure "
                                f"object(s), {welded} T-junction corner(s) welded, {removed} duplicate face(s) removed", created=created,
                  changed=sorted(_gid(o) for o in touched) or ([top] if removed else []), warnings=warnings,
                  before=before, after=after, inserted=welded)


def _redraw(root, shells, version):
    """GE_REDRAW: what an operator does with a broken building in Blender (see ``shell_redraw``): delete the
    automatic closures and the broken polygons (needles, self-touching rings, polygons bent beyond flattening),
    redraw the bent ones as planar pieces, turn flipped polygons, then close the shell with planar polygons."""
    from . import shell_closure as sc
    from collections import Counter
    from . import shell_redraw as sr
    dropped = sr.remove_auto_closures(root)
    shells = _shells(root)
    flipped = sum(sr.fix_flipped(os_) for _b, os_ in shells)
    reasons, redrawn = Counter(), 0
    off = sc._file_offset()
    for owner, os_ in shells:
        why, n = sr.redraw_broken(owner, os_, off)
        reasons += why
        redrawn += n
    closed = _close_shell(root, _shells(root), version)
    if not closed["ok"]:
        return closed
    what = ", ".join(f"{n} {k}" for k, n in sorted(reasons.items())) or "none"
    return result(True, message=f"GE_REDRAW: {dropped} automatic closure object(s) removed, broken polygons deleted: "
                                f"{what}; {redrawn} planar polygon(s) redrawn, {flipped} flipped polygon(s) turned. "
                                + closed["message"],
                  created=closed.get("created", []),
                  changed=closed["changed"] or ([_gid(root)] if dropped or reasons or flipped else []),
                  warnings=closed.get("warnings", []), before=closed["before"],
                  after=closed["after"], removed_closures=dropped, broken=dict(reasons), redrawn=redrawn,
                  flipped=flipped)



@_command
@busy("Repairing")
@reusing_exports()
@held_build()
def repair(building_id, code, tolerance=DEFAULT_TOLERANCE_M, angle_deg=1.0, version="3.0") -> dict:
    """Repair one CityDoctor error class on a building, only when asked. ``code``:
    GE_P_NON_PLANAR (flatten polygons), SE_BS_UNFRAGMENTED (split a surface whose polygons point
    in different directions into one surface per direction), GE_S_NOT_CLOSED (weld T-junctions),
    GE_S_NOT_CLOSED_FILL (weld T-junctions, then fill every remaining hole of the shell with a ClosureSurface,
    or a GroundSurface for a face-down loop at the lowest level; see ``shell_closure``),
    GE_REDRAW (delete broken polygons and earlier automatic closures, redraw them planar, close the shell; see
    ``shell_redraw``), CGML_FILLING_RELINK (a window/door whose object or material still names another surface than
    the wall it is parented to is written into that other wall: name its parent again),
    GE_S_SELF_INTERSECTION (diagnosis only: which polygons, nothing changes).
    ``before`` / ``after``: count of the finding on the Blender meshes."""
    from . import geometry_repair as gr
    from .planarity import flatten
    code = str(code or "").upper()
    if code.startswith("GE_P_NON_PLANAR") and code != "GE_P_NON_PLANAR_SPLIT":
        code = "GE_P_NON_PLANAR"
    if code not in REPAIR_CODES:
        raise CommandError("BAD_ARGUMENT", f"code must be one of {REPAIR_CODES} (got {code!r})")
    background_job.leave_edit_mode()
    root = _building(building_id, parts=True)
    tolerance = _number("tolerance", tolerance, positive=True)
    angle_deg = _number("angle_deg", angle_deg, 0.01, 45.0)
    shells = _shells(root)
    objs = [o for _b, os_ in shells for o in os_]
    _guard_records([root, *objs], "agent repair")
    inst = _installations(root)
    if code == "GE_S_NOT_CLOSED_FILL":
        return _close_shell(root, shells, version)
    if code == "GE_REDRAW":
        return _redraw(root, shells, version)
    if code == "GE_P_NON_PLANAR_SPLIT":
        from . import shell_redraw as sr
        before = _count(code, shells, tolerance, angle_deg, inst)
        n, pieces, skipped = sr.split_non_planar(objs, tolerance)
        after = _count(code, _shells(root), tolerance, angle_deg, inst)
        return result(True, message=f"GE_P_NON_PLANAR_SPLIT: {before} -> {after}; {n} polygon(s) split into {pieces} "
                                    f"planar piece(s) on their own corners, {skipped} left alone (hole hosts, or pieces that "
                                    "would be needles / self-touching rings)",
                      changed=[_gid(o) for o in objs], before=before, after=after, split=n, pieces=pieces,
                      skipped_hole_hosts=skipped, warnings=[f"{after} still found"] if after else [])
    if code == "GE_DEGENERATE_POLYGON":
        from .geometry_repair import _delete_faces
        from .writer_geometry import validate_ring
        targets = [*objs, *loose_installations(root)]
        gone = {}
        for o in targets:
            mw = o.matrix_world
            bad = [p.index for p in o.data.polygons
                   if not validate_ring([tuple(mw @ o.data.vertices[i].co) for i in p.vertices]).valid]
            if bad:
                _delete_faces(o, bad)
                gone[_gid(o)] = len(bad)
        n = sum(gone.values())
        return result(True, message=f"GE_DEGENERATE_POLYGON: {n} polygon(s) the writer refuses (fewer than 3 distinct "
                                    f"corners or area <= 1e-6 m2) removed from {sorted(gone)}",
                      changed=sorted(gone), before=n, after=0, removed=gone)
    if code == "GE_P_NEEDLE_HOLE":
        from . import shell_redraw as sr
        rings, covers, welded = sr.remove_needle_holes(objs)
        return result(True, message=f"GE_P_NEEDLE_HOLE: {rings} hole ring(s) narrower than {sr.NEEDLE_HOLE_M * 100:.0f} cm "
                                    f"and {covers} needle(s) drawn on them removed, {welded} T-junction corner(s) welded",
                      changed=[_gid(o) for o in objs], before=rings + covers, after=0, rings=rings, covers=covers,
                      inserted=welded)
    if code == "CGML_FILLING_RELINK":
        stale = gr.stale_openings(root)
        changed = [_gid(o) for o in stale if gr.relink_opening(o, parent_now(o))]
        moved = gr.rehost_openings(root)
        return result(True, message=f"CGML_FILLING_RELINK: {len(changed)} window/door(s) relinked to their wall, "
                                    f"{moved} moved to the wall that has their hole", changed=changed,
                      before=len(stale) + moved, after=len(gr.stale_openings(root)), moved=moved)
    before = _count(code, shells, tolerance, angle_deg, inst)
    created, changed, extra = [], [], {}
    if code == "GE_S_SELF_INTERSECTION":
        pairs = [p for _b, os_ in shells for p in gr.self_intersections(os_)]
        return result(True, message=f"{len(pairs)} pair(s) of polygons touch or cross; not repaired "
                                    "automatically: move or rebuild one of each pair", pairs=pairs,
                      before=len(pairs), after=len(pairs))
    if before:
        if code == "GE_P_NON_PLANAR":
            bad = [o for o in objs if non_planar_faces(o, tolerance)]
            # the openings go with their wall: a hole corner that moves must move its window/door corner too
            fillings = [o for o in descendants_of(root) if o.type == 'MESH'
                        and str(o.get("cgml3_feature") or "") in ("Window", "Door")]
            flatten([*objs, *fillings], tolerance)
            changed = [_gid(o) for o in bad]
        elif code == "SE_BS_UNFRAGMENTED":
            for orig, new in gr.fragment_surfaces(objs, angle_deg):
                changed.append(_gid(orig))
                created += [_gid(n) for n in new]
            for i in inst:
                new_ids = gr.fragment_material_surfaces(i, angle_deg)
                if new_ids:
                    changed.append(_gid(i))
                    created += new_ids
        else:
            extra["inserted"] = sum(gr.weld_t_junctions(os_) for _b, os_ in shells)
            changed = [_gid(o) for o in objs]
        shells = _shells(root)
    after = _count(code, shells, tolerance, angle_deg, inst)
    warnings = [f"{after} still found"] if after else []
    return result(True, message=f"{code}: {before} -> {after}", created=created, changed=changed,
                  warnings=warnings, before=before, after=after, **extra)


# =========================================================================== facade layout (A8, B62)
LAYOUT_SCHEMA = "cgml-facade-layout/1"
SAME_PLACE_M = 0.05   # an existing opening this close (centre and size) is the same one: skipped


def validate_layout(layout) -> list:
    """Problems of a ``cgml-facade-layout/1`` document (empty list = valid)."""
    from ..ops.installation_authoring import BALCONY_TYPES
    p = []
    if not isinstance(layout, dict):
        return ["the layout must be a JSON object"]
    if layout.get("schema") != LAYOUT_SCHEMA:
        p.append(f"schema must be {LAYOUT_SCHEMA!r}")
    if layout.get("units", "m") != "m":
        p.append("units must be 'm'")
    for key in ("building_gml_id", "wall_gml_id"):
        if not isinstance(layout.get(key), str) or not layout.get(key):
            p.append(f"{key} is required")
    if not isinstance(layout.get("face_index"), int) or isinstance(layout.get("face_index"), bool):
        p.append("face_index must be an integer")

    def num(where, val, low=None, high=None, positive=False):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or (positive and val <= 0) \
                or (low is not None and val < low) or (high is not None and val > high):
            p.append(f"{where} out of range ({val!r})")

    openings = layout.get("openings", [])
    if not isinstance(openings, list):
        p.append("openings must be a list")
        openings = []
    for i, o in enumerate(openings):
        w = f"openings[{i}]"
        if not isinstance(o, dict):
            p.append(f"{w} must be an object")
            continue
        if o.get("kind") not in OPENING_KINDS:
            p.append(f"{w}.kind must be one of {OPENING_KINDS}")
        for k in ("u", "v"):
            num(f"{w}.{k}", o.get(k), 0.0, 1.0)
        for k in ("width", "height"):
            num(f"{w}.{k}", o.get(k), positive=True)
        if o.get("topology", "AUTO") not in DOOR_TOPOLOGIES:
            p.append(f"{w}.topology must be one of {DOOR_TOPOLOGIES}")
        if o.get("role") is not None:  # X7
            try:
                _entrance_role(o.get("role"), o.get("kind"), o.get("topology", "AUTO"))
            except CommandError as e:
                p.append(f"{w}.role: {e}")
    grid = layout.get("grid")
    if grid is not None:
        if not isinstance(grid, dict):
            p.append("grid must be an object")
        else:
            if grid.get("kind", "Window") not in OPENING_KINDS:
                p.append(f"grid.kind must be one of {OPENING_KINDS}")
            for k in ("columns", "rows"):
                if not isinstance(grid.get(k), int) or not 1 <= grid.get(k) <= 50:
                    p.append(f"grid.{k} must be an integer 1..50")
            for k in ("width", "height", "step_x", "step_z"):
                num(f"grid.{k}", grid.get(k), positive=True)
            ouv = grid.get("origin_uv")
            if not isinstance(ouv, (list, tuple)) or len(ouv) != 2:
                p.append("grid.origin_uv must be [u, v]")
            else:
                for k, val in zip("uv", ouv):
                    num(f"grid.origin_uv.{k}", val, 0.0, 1.0)
    for i, inst in enumerate(layout.get("installations", []) or []):
        w = f"installations[{i}]"
        if not isinstance(inst, dict) or inst.get("kind") != "Balcony":
            p.append(f"{w}.kind must be 'Balcony'")
            continue
        if inst.get("type", "PROJECTING") not in [t[0] for t in BALCONY_TYPES]:
            p.append(f"{w}.type must be one of {[t[0] for t in BALCONY_TYPES]}")
        at = inst.get("at_opening")
        if not isinstance(at, int) or isinstance(at, bool) or not 0 <= at < len(openings):
            p.append(f"{w}.at_opening must index openings (0-based)")
    src = layout.get("source", {})
    if src is not None and not isinstance(src, dict):
        p.append("source must be an object")
    return p


def _layout_items(layout, surface):
    """``[(label, kind, world centre, width, height, topology, role)]`` of openings and the grid."""
    from .facade_placement import surface_world_point_from_uv
    items = []
    for i, o in enumerate(layout.get("openings", [])):
        items.append((f"openings[{i}]", o["kind"], surface_world_point_from_uv(surface, (o["u"], o["v"])),
                      float(o["width"]), float(o["height"]), o.get("topology", "AUTO"), o.get("role")))
    g = layout.get("grid")
    if g:
        h, v = Vector(surface.horizontal_axis_world), Vector(surface.vertical_axis_world)
        start = surface_world_point_from_uv(surface, tuple(g["origin_uv"]))
        for r in range(g["rows"]):
            for c in range(g["columns"]):
                items.append((f"grid[{c},{r}]", g.get("kind", "Window"), start + h * (c * g["step_x"]) + v * (r * g["step_z"]),
                              float(g["width"]), float(g["height"]), "AUTO", None))
    return items


def _existing_same(wall, surface, kind, centre, width, height):
    """An opening of ``wall`` of the same kind at the same place and size, or None."""
    from .facade_placement import surface_uv_from_world_point
    from .facade_surface_resolver import compute_facade_frame
    frame = compute_facade_frame([tuple(wall.matrix_world @ wall.data.vertices[i].co)
                                  for i in wall.data.polygons[surface.face_indices[0]].vertices])
    cu, cv = surface_uv_from_world_point(surface, centre)
    for op in wall.children:
        if not is_opening(op) or _opening_kind(op) != kind or op.type != 'MESH':
            continue
        rect = _opening_rect(op, frame)
        if rect is None:
            continue
        u, v, w, h, _d = rect
        if abs(u - cu) * frame.width <= SAME_PLACE_M and abs(w - width) <= SAME_PLACE_M \
                and abs(h - height) <= SAME_PLACE_M and (
                    abs(v - cv) * frame.height <= SAME_PLACE_M
                    or kind == "Door" and abs(v * frame.height - h / 2) <= SAME_PLACE_M):  # notch: cut at the bottom
            return op
    return None


@_command
def apply_facade_layout(layout) -> dict:
    """Apply a ``cgml-facade-layout/1`` document (``docs/agent-api.md``) to one wall face in one undo
    step. Openings already there (same kind, centre and size within 5 cm) and those that do not fit
    are listed in ``skipped``; applying the same layout twice adds nothing."""
    from ..ops.installation_authoring import make_balcony
    from ..ops.opening_authoring import _surface_at
    if isinstance(layout, str):
        import json
        try:
            layout = json.loads(layout)
        except ValueError as e:
            raise CommandError("BAD_ARGUMENT", f"layout is not JSON: {e}")
    problems = validate_layout(layout)
    if problems:
        raise CommandError("BAD_ARGUMENT", "; ".join(problems[:10]))
    root = _building(layout["building_gml_id"])
    surface, changed = _wall_surface(layout["wall_gml_id"], layout["face_index"])
    wall = bpy.data.objects[surface.object_name]
    if building_ancestor_of(wall) is not root:
        raise CommandError("BAD_ARGUMENT", f"wall {layout['wall_gml_id']!r} is not part of {layout['building_gml_id']!r}")
    src = dict(layout.get("source") or {})
    prov = _placement_kw(src.pop("kind", "deep_learning"), src.pop("model_name", None), src.pop("model_version", None),
                         src.pop("confidence", None), {**src, "layout_schema": LAYOUT_SCHEMA})
    created, skipped, placed_at = [], [], {}
    for label, kind, centre, width, height, topology, role in _layout_items(layout, surface):
        surf = _surface_at(wall, centre)
        if surf is None:
            skipped.append({"item": label, "reason": "outside the wall face"})
            continue
        same = _existing_same(wall, surf, kind, centre, width, height)
        if same is not None:
            skipped.append({"item": label, "reason": f"already there ({_gid(same)})"})
            placed_at[label] = same
            continue
        from .facade_placement import (FacadeElementDefinition, PlacementRequest, place_semantic_element,
                                       provenance_generics, store_opening_generics, surface_uv_from_world_point)
        u, v = surface_uv_from_world_point(surf, centre)
        definition = FacadeElementDefinition(
            semantic_type=kind, width=width, height=height, generator_name="facade_layout",
            door_touches_ground=None if kind == "Window" or topology == "AUTO" else topology == "GROUND",
            entrance=role == "entrance")
        request = PlacementRequest(position_uv=(u, v), **prov)
        try:
            fill = place_semantic_element(definition, surf, request)
        except (ValueError, RuntimeError, NotImplementedError) as e:
            skipped.append({"item": label, "reason": str(e)})
            continue
        store_opening_generics(fill, provenance_generics(request))  # X4
        created.append(_gid(fill))
        placed_at[label] = fill
    for i, inst in enumerate(layout.get("installations", []) or []):
        label = f"installations[{i}]"
        target = placed_at.get(f"openings[{inst['at_opening']}]")
        if target is None:
            skipped.append({"item": label, "reason": f"openings[{inst['at_opening']}] was not placed"})
            continue
        pts = [target.matrix_world @ v.co for v in target.data.vertices]
        n = Vector(surface.normal_world)
        n = Vector((n.x, n.y, 0.0)).normalized()
        h = Vector((-n.y, n.x, 0.0))
        along = [q.dot(h) for q in pts]
        base = Vector(surface.origin_world)
        point = base + h * ((min(along) + max(along)) / 2 - base.dot(h))
        point.z = min(q.z for q in pts)
        point -= n * (point - base).dot(n)  # on the wall plane, under the opening's middle
        kind = inst.get("type", "PROJECTING")
        if any(str(c.get("cgml_semantic_type") or "") == "Balcony" and _near(c, point) for c in root.children):
            skipped.append({"item": label, "reason": "a balcony is already there"})
            continue
        width = (max(along) - min(along)) + (0.2 if kind == "FRENCH" else 0.8)
        obj = make_balcony(bpy.context, root, point, n, kind, width)
        created.append(_gid(obj))
    if created:
        changed = changed + [surface.semantic_id]
    return result(True, message=f"{len(created)} placed, {len(skipped)} skipped", created=created,
                  changed=changed, warnings=[f"{len(skipped)} item(s) skipped"] if skipped else [],
                  placed=len(created), skipped=skipped)


def building_ancestor_of(obj):
    from ..ops.installation_authoring import building_root
    return building_root(obj)


def _near(obj, point, tol=0.3):
    if obj.type != 'MESH' or not obj.data.vertices:
        return False
    pts = [obj.matrix_world @ v.co for v in obj.data.vertices]
    lo = Vector([min(q[i] for q in pts) - tol for i in range(3)])
    hi = Vector([max(q[i] for q in pts) + tol for i in range(3)])
    return all(lo[i] <= point[i] <= hi[i] for i in range(3))


# =========================================================================== CityFurniture (B63)
_IMPLICIT_KEYS = ("cgml3_transformationMatrix", "cgml3_implicit_lod", "cgml3_implicit_template_id",
                  "cgml3_implicit_reference_point", "cgml3_implicit_mime_type", "cgml3_implicit_library_object")


@_command
def place_city_furniture(source_gml_id, point, rotation_deg=0.0, function=None) -> dict:
    """Put a copy of a ready-made CityFurniture of the scene (imported or prepared by the user) at
    world ``point``: the copy's base (bottom centre of its bounding box) lands there, turned by
    ``rotation_deg`` around the vertical. The copy gets new gml_ids for itself, its polygons, rings
    and multi-surface, keeps the attributes (``function`` overrides frn:function). An implicit
    (template) source becomes explicit geometry."""
    import math
    from mathutils import Matrix
    from .authoring_core.domain.ids import mint_gml_id, ring_id
    src = _need(source_gml_id)
    if str(src.get("cgml3_feature") or "") not in FURNITURE_TYPES or src.type != 'MESH':
        raise CommandError("BAD_ARGUMENT", f"{source_gml_id!r} is not a CityFurniture mesh")
    p = _vector3("point", point)
    rot = _number("rotation_deg", rotation_deg, -360.0, 360.0)
    if src.children:
        raise CommandError("BAD_ARGUMENT", f"{source_gml_id!r} has child objects; only single-mesh "
                                           "CityFurniture can be copied")
    corners = [src.matrix_world @ Vector(c) for c in src.bound_box]
    anchor = Vector(((min(c.x for c in corners) + max(c.x for c in corners)) / 2,
                     (min(c.y for c in corners) + max(c.y for c in corners)) / 2, min(c.z for c in corners)))
    mesh = src.data.copy()
    gid = f"UUID_{__import__('uuid').uuid4()}"
    ms_id = mint_gml_id()
    for i, m in enumerate(mesh.materials):
        if m is None:
            continue
        c = m.copy()
        old_poly = str(c.get("gml_polygon_id") or "")
        poly = mint_gml_id()
        c["gml_polygon_id"] = poly
        c["gml_ring_id"] = ring_id(poly, 0)
        if "gml_multisurface_id" in c:
            c["gml_multisurface_id"] = ms_id
        if old_poly and str(c.get("app_target_or_uri") or "") == old_poly:
            c["app_target_or_uri"] = poly  # appearance follows the polygon
        mesh.materials[i] = c
    obj = bpy.data.objects.new(f"CityFurniture_{gid}", mesh)
    for k in src.keys():
        if k not in ("gml_id",) + _IMPLICIT_KEYS:
            obj[k] = src[k]
    obj["gml_id"] = gid
    if function is not None:
        obj["frn:function"] = str(function)
    obj.matrix_world = Matrix.Translation(p) @ Matrix.Rotation(math.radians(rot), 4, 'Z') \
        @ Matrix.Translation(-anchor) @ src.matrix_world
    for coll in (src.users_collection or [bpy.context.scene.collection]):
        coll.objects.link(obj)
    warnings = ["the source was an implicit (template) geometry; the copy is explicit"] \
        if any(k in src for k in _IMPLICIT_KEYS) else []
    return result(True, message=f"CityFurniture {gid} at {tuple(round(c, 2) for c in p)}", created=[gid],
                  warnings=warnings, object=obj.name)


# ------------------------------------------------------------------ geometry error knowledge base (finding_catalog v2)
# The knowledge base explains and remembers; Blender/City Modeler measures and changes. Agents (MCP
# execute_blender_code or a headless script) call these; the Check tab calls the same ones.
GUARD_ROUND = 6  # metres to 1 micrometre: any corner move of a protected roof counts
APPROVAL_TTL_S = 900
_APPROVALS: dict = {}  # one-time tokens; only the confirm dialogs (ops/validation.py) put one here


def _grant_approval(building_id, repair_code, via) -> str:
    """A person pressed OK in a confirm dialog (cgml.approve_repair / cgml.fix_finding): a one-time token for this
    building and repair, valid APPROVAL_TTL_S seconds. Not an agent command: agents open the dialog instead.
    Tests call it to stand in for the click."""
    import datetime
    import secrets
    import time
    tok = "APPROVAL-" + secrets.token_hex(16)
    _APPROVALS[tok] = {"building": str(building_id), "repair": str(repair_code).upper(), "via": str(via),
                       "expires": time.time() + APPROVAL_TTL_S,
                       "granted": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
    return tok


def _take_approval(token, gid, code):
    """The grant behind ``token`` if it is a dialog token for exactly this building and repair and not expired
    (used up either way), else None."""
    import time
    g = _APPROVALS.pop(token, None) if isinstance(token, str) else None
    return g if g and g["building"] == gid and g["repair"] == code and g["expires"] >= time.time() else None


def loose_installations(root, margin=0.5):
    """Top-level BuildingInstallations that the importer left without a parent link (LGV LoD3: id-less
    ``bldg:outerBuildingInstallation`` children of the Building) and that lie inside ``root``'s bounding box
    (+``margin`` m). shortcut: membership by bounding box; a multi-building scene with touching buildings could
    claim a neighbour's installation - the importer should keep the parent link instead (logged gap)."""
    from mathutils import Vector
    objs = [o for o in [root, *descendants_of(root)] if o.type == 'MESH']
    if not objs:
        return []
    pts = [o.matrix_world @ Vector(c) for o in objs for c in o.bound_box]
    lo = [min(p[i] for p in pts) - margin for i in range(3)]
    hi = [max(p[i] for p in pts) + margin for i in range(3)]
    out = []
    for o in bpy.data.objects:
        if (o.parent is None and o.type == 'MESH' and str(o.get("cgml3_feature") or "") == "BuildingInstallation"
                and str(o.get("cgml_source_role") or "") == "outer"):
            bb = [o.matrix_world @ Vector(c) for c in o.bound_box]
            if all(lo[i] <= p[i] <= hi[i] for p in bb for i in range(3)):
                out.append(o)
    return out


def _hierarchy(root):
    """the building's objects for snapshot / restore / diff: its hierarchy and its loose source installations"""
    return [root, *descendants_of(root), *loose_installations(root)]


def _props(idb) -> dict:
    return {k: (v.to_dict() if hasattr(v, "to_dict") else v.to_list() if hasattr(v, "to_list") else v)
            for k, v in idb.items()}


def _roof_state(root) -> dict:
    """``{roof surface key: sorted polygon corner tuples}`` of every RoofSurface under ``root`` (world, 1 um)."""
    out = {}

    def walk(info):
        for s in info["surfaces"]:
            obj = bpy.data.objects.get(s["object"])
            if obj is None or obj.type != 'MESH':
                continue
            mw = obj.matrix_world
            for f in s["faces"]:
                if f["type"] != "RoofSurface":
                    continue
                key = s["gml_id"] if s["type"] != "merged" else f"{s['gml_id']}#face{f['index']}"
                poly = obj.data.polygons[f["index"]]
                ring = tuple(sorted(tuple(round(c, GUARD_ROUND) for c in mw @ obj.data.vertices[i].co)
                                    for i in poly.vertices))
                out.setdefault(key, []).append(ring)
        for p in info["parts"]:
            walk(p)
    walk(inspect_building(root))
    return {k: sorted(v) for k, v in out.items()}


def _surface_polygons(root, types=("RoofSurface", "WallSurface", "GroundSurface", "OuterCeilingSurface",
                                     "OuterFloorSurface", "ClosureSurface")) -> list:
    """Every polygon of the building's boundary surfaces as ``{"surface_id", "type", "face", "ring"}`` (ordered
    corners, world metres): the input of ``finding_catalog.classify_surface_changes`` (roof policy "justified")."""
    out = []
    for _b, objs in _shells(root):
        for o in objs:
            stype = str(o.get("cgml3_feature") or "")
            if o.type != 'MESH' or stype not in types:
                continue
            mw = o.matrix_world
            vs = [tuple(mw @ v.co) for v in o.data.vertices]
            gid, mats = _gid(o), o.data.materials
            for p in o.data.polygons:
                m = mats[p.material_index] if 0 <= p.material_index < len(mats) else None
                out.append({"surface_id": gid, "type": stype, "face": p.index, "ring": [vs[i] for i in p.vertices],
                            "polygon_id": str(m.get("gml_polygon_id") or "") if m else ""})
    for o in loose_installations(root):  # installation surfaces are materials (B40): type from the material
        mw, mats, gid = o.matrix_world, o.data.materials, _gid(o)
        vs = [tuple(mw @ v.co) for v in o.data.vertices]
        for p in o.data.polygons:
            m = mats[p.material_index] if 0 <= p.material_index < len(mats) else None
            st = str((m.get("SurfaceTyp") or m.get("surface_type") or "") if m else "")
            out.append({"surface_id": gid, "type": f"BuildingInstallation:{st}", "face": p.index,
                        "ring": [vs[i] for i in p.vertices],
                        "polygon_id": str(m.get("gml_polygon_id") or "") if m else ""})
    return out


def _associations(root) -> dict:
    """``{window/door id: (wall it is parented to, every wall its object/material names)}``."""
    from .geometry_repair import OPENING_HOST_KEYS
    out = {}
    for o in descendants_of(root):
        if not is_opening(o):
            continue
        names = {str(o[k]) for k in OPENING_HOST_KEYS if k in o}
        if o.type == 'MESH':
            names |= {str(m[k]) for m in o.data.materials if m for k in OPENING_HOST_KEYS[:2] if k in m}
        out[str(o.get("gml_id") or o.name)] = f"{_gid(o.parent) if o.parent else None} {sorted(names)}"
    return out


def _snapshot(root) -> dict:
    """The pre-repair state of the building's objects (mesh copies, parents, transforms, properties)."""
    objs, mats = {}, {}
    for o in _hierarchy(root):
        objs[o.name] = {"data": o.data.copy() if o.type == 'MESH' else None, "mesh_name": o.data.name if o.data else None,
                        "parent": o.parent.name if o.parent else None, "mpi": o.matrix_parent_inverse.copy(),
                        "mw": o.matrix_world.copy(), "mb": o.matrix_basis.copy(), "props": _props(o),
                        "collections": [c.name for c in o.users_collection]}
        if o.type == 'MESH':
            mats.update({m.name: _props(m) for m in o.data.materials if m})
    return {"root": root.name, "objects": objs, "materials": mats}


def _drop_snapshot(snap):
    bpy.data.batch_remove([s["data"] for s in snap["objects"].values() if s["data"] is not None and not s["data"].users])


def _collection(name):
    for sc in bpy.data.scenes:
        if sc.collection.name == name:
            return sc.collection
    return bpy.data.collections.get(name)


def _remove_objects(objs):
    """With their meshes when nothing else uses them: at once, because Blender searches the file for each call."""
    meshes = list(dict.fromkeys(o.data for o in objs if o.type == 'MESH'))
    bpy.data.batch_remove(objs)
    bpy.data.batch_remove([m for m in meshes if not m.users])


def _restore(snap):
    """Put the building back as it was in ``snap``: objects the repair created go, deleted ones come back."""
    keep = snap["objects"]
    root = bpy.data.objects.get(snap["root"])
    _remove_objects([o for o in _hierarchy(root) if o.name not in keep] if root else [])
    replaced = []
    for name, s in keep.items():
        o = bpy.data.objects.get(name)
        if o is None:
            o = bpy.data.objects.new(name, s["data"])
            for cname in s["collections"] or [bpy.context.scene.collection.name]:
                coll = _collection(cname)
                if coll is not None:
                    coll.objects.link(o)
        elif s["data"] is not None:
            replaced.append(o.data)
            o.data = s["data"]
        for k in list(o.keys()):
            if k not in s["props"]:
                del o[k]
        for k, v in s["props"].items():
            o[k] = v
    bpy.data.batch_remove([m for m in dict.fromkeys(replaced) if m is not None and not m.users])
    # their names are free now
    for s in keep.values():
        if s["data"] is not None:
            s["data"].name = s["mesh_name"]
    for name, s in keep.items():  # parents after every object exists again
        o = bpy.data.objects[name]
        o.parent = bpy.data.objects.get(s["parent"]) if s["parent"] else None
        o.matrix_parent_inverse = s["mpi"]
        o.matrix_basis = s["mb"]
    hierarchy_changed()
    for name, props in snap["materials"].items():
        m = bpy.data.materials.get(name)
        if m is not None:
            for k in list(m.keys()):
                if k not in props:
                    del m[k]
            for k, v in props.items():
                m[k] = v


def _geometry_diff(snap, root) -> dict:
    """What a repair changed: objects created/deleted, and per changed object vertices/faces and the largest move."""
    now = {o.name: o for o in _hierarchy(root)}
    out = {"created": sorted(set(now) - set(snap["objects"])), "deleted": sorted(set(snap["objects"]) - set(now)),
           "changed": []}
    for name, s in snap["objects"].items():
        o = now.get(name)
        if o is None:
            continue
        rec = {"object": name, "gml_id": s["props"].get("gml_id"), "feature": s["props"].get("cgml3_feature")}
        moved = biggest = None
        if s["data"] is not None and o.type == 'MESH':
            a, b = s["data"], o.data
            rec.update(vertices=[len(a.vertices), len(b.vertices)], faces=[len(a.polygons), len(b.polygons)])
            if len(a.vertices) == len(b.vertices):
                d = [((s["mw"] @ va.co) - (o.matrix_world @ vb.co)).length for va, vb in zip(a.vertices, b.vertices)]
                moved, biggest = sum(1 for x in d if x > 1e-6), max(d, default=0.0)
                rec.update(moved=moved, max_move_m=round(biggest, 6))
        other = (s["parent"] != (o.parent.name if o.parent else None) or s["props"] != _props(o)
                 or rec.get("vertices", [0, 0])[0] != rec.get("vertices", [0, 0])[1]
                 or rec.get("faces", [0, 0])[0] != rec.get("faces", [0, 0])[1])
        if moved or other:
            out["changed"].append(rec)
    return out


def _check_counts(gid, citydoctor, version):
    res = validate.__wrapped__([gid], version, citydoctor)
    counts = {}
    for b in res["buildings"].values():
        for code, n in (b.get("checks") or {}).items():
            counts[f"CityModeler:{code}"] = counts.get(f"CityModeler:{code}", 0) + int(n)
        for code, n in (b.get("citydoctor") or {}).items():
            counts[f"CityDoctor:{code}"] = counts.get(f"CityDoctor:{code}", 0) + int(n)
    return counts, res


def _worse(before: dict, after: dict) -> dict:
    return {k: [before.get(k, 0), n] for k, n in after.items() if n > before.get(k, 0)}


@_command
def list_geometry_findings(building_id=None) -> dict:
    """The findings of the last check (``validate`` / Check Geometry), each with its knowledge-base match
    (``known`` / ``similar`` / ``unknown``), case id (``kb_id``) and the class of its repairs. A repair does not renew
    that check: then ``warnings`` says so. Changes nothing."""
    import json
    from . import finding_catalog as fc
    from . import validation_findings as vf
    raw = bpy.context.scene.get(LAST_VALIDATION_KEY)
    if not raw:
        raise CommandError("NOT_FOUND", "no check yet: run validate([building_id]) or Check Geometry first")
    rows, doc = [], json.loads(raw)
    stale = doc.get("stale") or doc.get("scene") not in (None, background_job.scene_print(bpy.context.scene))
    for i, r in enumerate(vf.rows(doc)):
        if building_id and r["building"] != str(building_id):
            continue
        m = fc.match(r["code"])
        reps = (fc.finding(m["code"]) or {}).get("repairs", []) if m["code"] else []
        rows.append({"index": i, "building": r["building"], "code": r["code"], "label": r["label"], "value": r["value"],
                     "rings": len(r["rings"]), "edges": len(r["edges"]), "kb_match": m["match"], "kb_id": m["kb_id"],
                     "kb_code": m["code"], "kb_status": m["status"],
                     "repairs": {rc: fc.repair_class(rc) for rc in reps}})
    return result(True, message=f"{len(rows)} finding(s)", findings=rows,
                  warnings=["The scene changed since this check, for example by a repair: run validate again"] * stale)


@_command
def get_geometry_finding(code) -> dict:
    """The knowledge-base record of a finding code (all fields) and how the code matched."""
    from . import finding_catalog as fc
    m = fc.match(code)
    return result(True, message=f"{code}: {m['match']}", match=m, finding=fc.finding(m["code"]) if m["code"] else None)


@_command
def find_known_error(code) -> dict:
    """Is ``code`` known? ``match``: known / similar / unknown, the matching conditions and related codes."""
    from . import finding_catalog as fc
    m = fc.match(code)
    return result(True, message=f"{code}: {m['match']}" + (f" ({m['kb_id']})" if m["kb_id"] else ""), **m)


@_command
def get_repair_guidance(code) -> dict:
    """Repairs for finding ``code`` with their class (verified = approved method; unverified; unsafe; diagnosis),
    what to do by hand, approaches that failed before, confirmed/suspected causes and the recommended next step."""
    from . import finding_catalog as fc
    g = fc.guidance(code)
    return result(True, message=g["next_step"], **g)


@_command
def get_repair_history(code) -> dict:
    """Earlier incidents of a finding or repair code: historical (catalog, with evidence) and recorded (log)."""
    from . import finding_catalog as fc
    h = fc.history(code)
    return result(True, message=f"{len(h['historical'])} historical, {len(h['recorded'])} recorded, "
                                f"{len(h['failed'])} failed or open", **h)


@_command
def preview_geometry_repair(building_id, repair_code, tolerance=DEFAULT_TOLERANCE_M, angle_deg=1.0) -> dict:
    """What ``request_targeted_repair`` would touch, without changing anything: the procedure's status and
    permission, the surfaces it may modify, how many it currently finds, and whether official roofs or window/door
    walls are in reach (then the guard will reject a change to them)."""
    from . import finding_catalog as fc
    from . import geometry_repair as gr
    background_job.leave_edit_mode()
    root = _building(building_id, parts=True)
    code = str(repair_code or "").upper()
    entry = fc.repair_entry(code)
    if entry is None:
        raise CommandError("BAD_ARGUMENT", f"{code!r} is not a repair procedure of the knowledge base")
    info = inspect_building(root)
    may = set(entry["may_modify"])
    targets = [{"gml_id": s["gml_id"], "type": s["type"]} for s in info["surfaces"] if s["type"] in may]
    roofs = _roof_state(root)
    shells = _shells(root)
    found, roof_hits = None, []
    if code in ("GE_P_NON_PLANAR", "GE_P_NON_PLANAR_SPLIT", "SE_BS_UNFRAGMENTED", "GE_S_NOT_CLOSED",
                "GE_S_SELF_INTERSECTION"):
        found = _count(code, shells, tolerance, angle_deg, _installations(root))
    if code == "GE_P_NON_PLANAR":
        roof_hits = [_gid(o) for _b, os_ in shells for o in os_ if _gid(o) in roofs and non_planar_faces(o, tolerance)]
    if code == "CGML_FILLING_RELINK":
        found = len(gr.stale_openings(root))
    perm = fc.permission(code)
    warn = []
    if roof_hits:
        warn.append(f"would move official roof polygons of {roof_hits}: the roof guard will reject the result")
    links = _associations(root)
    if links and ("Window" in may or "Door" in may):
        warn.append("may change which wall a window/door belongs to: the association guard rejects that")
    return result(True, message=f"{code} ({entry['status']}, {perm['class']}): {found if found is not None else '?'} "
                                f"found; {len(targets)} surface(s) in reach; {perm['decision']} without approval",
                  warnings=warn, repair=code, status=entry["status"], permission=perm, found=found,
                  targets=targets, protected_roofs=sorted(roofs), roof_polygons_in_reach=roof_hits,
                  openings=len(links), expected_changes=entry["expected_changes"],
                  preconditions=entry["preconditions"], failed_approaches=entry["failed_approaches"])


def _identity(root) -> dict:
    """``{id: type}`` of the building's surfaces, installations and parts (what a repair must not remove or retype)."""
    out = {}

    def walk(info):
        out[info["gml_id"]] = info["type"] or "Building"
        for s in info["surfaces"]:
            if s["type"] != "merged":
                out[s["gml_id"]] = s["type"]
        for i in info["installations"]:
            out[i["gml_id"]] = i["type"] or "BuildingInstallation"
        for p in info["parts"]:
            walk(p)
    walk(inspect_building(root))
    return out


def _sha256(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@_command
@busy("Repairing")
@reusing_exports()
@scene_maps()
def request_targeted_repair(building_id, repair_code, approval=None, finding_code=None, citydoctor=False,
                            version="3.0", evidence_dir=None, protect_roofs=True, note="", mode="manual",
                            workdir=None, source_path=None, roof_policy=None) -> dict:
    """Run one repair procedure on one building under the knowledge base's rules; record the attempt as an incident
    and in the review queue (``geometry_review.jsonl``).

    ``mode="autonomous"`` (unattended agent, no dialog): only procedures the catalog allows unattended
    (``autonomous: true``), only on a working copy: ``workdir`` is required and receives
    ``<building>/<attempt>/before.gml`` (the snapshot, written first) and ``after.gml``. ``source_path`` (the original
    file) must lie outside ``workdir``; its hash is checked before and after. A kept result is a draft:
    ``NEEDS_HUMAN_REVIEW`` until a person accepts or rejects it later (``review_repair``).
    ``mode="manual"``: a repair that is not verified needs ``approval`` = the one-time token of a confirm dialog a
    person pressed OK in (``cgml.approve_repair``, ``cgml.fix_finding``). Agent text is never an approval.

    Both modes: City Modeler check before -> in-memory snapshot -> ``repair`` (City Modeler's own operation) ->
    measure official roofs (``protect_roofs``), building identity, window/door walls and the checks -> any violation
    restores the building exactly (``AUTO_REJECTED``). Returns ``decision`` (APPLIED, REJECTED, NEEDS_REVIEW, FAILED),
    ``review_state`` and ``incident_id`` (= the attempt id).

    ``roof_policy`` (default ``"justified"`` in autonomous mode, ``"strict"`` in manual mode): ``strict`` rejects any
    roof change; ``justified`` classifies every changed Roof/Wall/Ground polygon
    (``finding_catalog.classify_surface_changes``): corrections of defective polygons within the limits
    (JUSTIFIED_GEOMETRY_REPAIR) may stay, UNSUPPORTED_ARCHITECTURAL_CHANGE / UNEXPECTED_GEOMETRY_CHANGE roll back.
    The full per-polygon record (original and corrected corners, moves, areas, normals) is in
    ``evidence["surface_changes"]``."""
    steps = _targeted_repair(building_id, repair_code, approval, finding_code, citydoctor, version, evidence_dir,
                             protect_roofs, note, mode, workdir, source_path, roof_policy)
    while True:
        try:
            next(steps)
        except StopIteration as end:
            return end.value


def targeted_repair_steps(building_id, repair_code, text, files=None, **how):
    """``request_targeted_repair`` for a job: the same result, but the window redraws (``text``) between the check
    before, the repair and the check after. Cannot be cancelled; closed in between, the building is put back."""
    try:
        with reusing_exports(files), scene_maps():
            return (yield from _targeted_repair(building_id, repair_code, text=text, **how))
    except Exception as e:  # as ``_command``
        return _failed("request_targeted_repair", e, (building_id, repair_code), how)


def _targeted_repair(building_id, repair_code, approval=None, finding_code=None, citydoctor=False, version="3.0",
                     evidence_dir=None, protect_roofs=True, note="", mode="manual", workdir=None, source_path=None,
                     roof_policy=None, text=""):
    """The steps of ``request_targeted_repair``; returns its result."""
    import json
    import os
    from . import finding_catalog as fc
    background_job.leave_edit_mode()
    root = _building(building_id, parts=True)
    gid, code = _gid(root), str(repair_code or "").upper()
    if code.startswith("GE_P_NON_PLANAR") and code != "GE_P_NON_PLANAR_SPLIT":
        code = "GE_P_NON_PLANAR"
    attempt = fc.new_id()
    grant = _take_approval(approval, gid, code) if approval and mode == "manual" else None
    perm = fc.permission(code, approved=grant is not None, mode=mode)
    if approval and grant is None and perm["decision"] == "NEEDS_REVIEW":
        perm["reasons"].append("the approval given is not a valid one-time token of the Approve Repair dialog for "
                               "this building and repair (text, reused, expired or for another repair)")
    workdir = os.path.abspath(workdir) if workdir else None
    src = os.path.abspath(source_path) if source_path else None
    roof_policy = roof_policy or ("justified" if mode == "autonomous" else "strict")
    if roof_policy not in ("strict", "justified"):
        raise CommandError("BAD_ARGUMENT", f"roof_policy must be 'strict' or 'justified' (got {roof_policy!r})")
    if mode == "autonomous" and perm["allowed"]:
        if not workdir:
            perm["reasons"].append("autonomous repairs run on a working copy only: give workdir=<folder for versions>")
        elif src and os.path.commonpath([src, workdir]) == workdir:
            perm["reasons"].append("the source file lies inside workdir: keep working copies apart from sources")
        elif src and not os.path.isfile(src):
            perm["reasons"].append(f"source_path does not exist: {src}")
        perm["allowed"] = not perm["reasons"]
        perm["decision"] = "ALLOWED" if perm["allowed"] else "NEEDS_REVIEW"
    claimed = None if approval is None else str(approval)[:80]
    approval = f"{grant['via']} at {grant['granted']}" if grant else None
    kb = fc.match(finding_code) if finding_code else {"kb_id": None}
    base = {"building_id": gid, "repair": code, "repair_kb_id": (fc.repair_entry(code) or {}).get("kb_id"),
            "finding_code": finding_code, "kb_id": kb["kb_id"], "mode": mode, "incident_id": attempt,
            "roof_policy": roof_policy}
    who = "agent (autonomous)" if mode == "autonomous" else (approval or "manual call")
    shown = bpy.context.scene.get(LAST_VALIDATION_KEY)  # the findings list; the checks here see one building only

    def done(ok, decision, message, err="", evidence=None, review=None, idle=False, **extra):
        # a repair that stays has renewed the rows of its building in the list of a check, also for its undo step
        if shown is None:
            bpy.context.scene.pop(LAST_VALIDATION_KEY, None)
        elif not ok or json.loads(shown).get("left_out_only"):
            bpy.context.scene[LAST_VALIDATION_KEY] = shown
        fc.record_incident(kind="repair", building_id=gid, finding_code=finding_code, repair=code,
                           decision=decision, approval=approval, raw={"permission": perm, "approval_given": claimed},
                           evidence=evidence or {}, note=note or message, incident_id=attempt)
        # a repair a person started in the window (``grant``) is no draft that waits for one; Ctrl+Z takes it back
        # ``idle``: it changed nothing, so there is nothing to review
        applied = "HUMAN_APPROVED" if grant else "AUTO_VALIDATED" if idle else "NEEDS_HUMAN_REVIEW"
        state = review or {"APPLIED": applied, "NEEDS_REVIEW": "NOT_ATTEMPTED"}.get(decision, "AUTO_REJECTED")
        if ok and grant:
            base["undoable"] = True
            bpy.context.scene[FIXED_KEY] = " ".join((bpy.context.scene.get(FIXED_KEY, ""), attempt))
        if state == applied and not idle:
            fc.review_event(attempt, "AUTO_VALIDATED", who, **base)
        fc.review_event(attempt, state, who, note=message[:300], **base, **_review_fields(evidence or {}))
        return result(ok, err, message, advice=None if ok else fc.error(err), decision=decision, review_state=state,
                      incident_id=attempt, permission=perm, evidence=evidence or {}, **extra)

    if not perm["allowed"]:
        return done(False, "NEEDS_REVIEW", "; ".join(perm["reasons"]), "REPAIR_NEEDS_REVIEW")
    try:
        before, _res = _check_counts(gid, citydoctor, version)
    except CommandError as e:
        return done(False, "NEEDS_REVIEW", f"no baseline check: {e.code} {e}", "REPAIR_NEEDS_REVIEW")
    yield background_job.last_step(text)
    ev = {"before": before, "source_path": src, "source_sha256": _sha256(src) if src else None}
    folder = os.path.join(workdir, gid, attempt) if workdir else evidence_dir
    if folder:
        os.makedirs(folder, exist_ok=True)
        ev["before_gml"] = os.path.join(folder, "before.gml" if workdir else f"{gid}_before.gml")
        export.__wrapped__(ev["before_gml"], version, scope="IDS", gml_ids=scope_ids([root]), xsd=False)
    fc.review_event(attempt, "REPAIR_RUNNING", who, pid=os.getpid(), before_gml=ev.get("before_gml"),
                    source_path=src, **base)
    roofs, links, ident, snap = _roof_state(root), _associations(root), _identity(root), _snapshot(root)
    polys = _surface_polygons(root) if roof_policy == "justified" else None
    try:
        rep = repair(gid, code, version=version)
        root = _building(gid, parts=True)
        problems = []
        if not rep["ok"]:
            problems.append(f"repair refused: {rep['error_code']} {rep['message']}")
        else:
            if not protect_roofs:
                ev["roof_check"] = ["not checked"]
            elif roof_policy == "justified":
                # a needle hole is narrower than 1 cm (KB-F-011); every other repair keeps the 5 mm needle width
                cls = fc.classify_surface_changes(polys, _surface_polygons(root),
                                                  {"sliver_m": 0.01} if code == "GE_P_NEEDLE_HOLE" else None)
                ev["surface_changes"] = cls
                ev["roof_check"] = [p for p in fc.surface_change_problems(cls)]
            else:
                ev["roof_check"] = fc.roof_changes(roofs, _roof_state(root))
            ev["association_check"] = fc.association_changes(links, _associations(root))
            ev["identity_check"] = fc.identity_changes(ident, _identity(root))
            problems += [p for p in ev["roof_check"] if p != "not checked"] + ev["association_check"] \
                + ev["identity_check"]
        ev["geometry_diff"] = _geometry_diff(snap, root)
        if not problems:
            bpy.context.view_layer.update()   # Blender's own work after the repair, before the window draws
            yield background_job.last_step(text)
            try:
                after, _res = _check_counts(gid, citydoctor, version)
                ev["after"] = after
                worse = _worse(before, after)
                problems += [f"{k}: {a} -> {b}" for k, (a, b) in worse.items()]
            except CommandError as e:
                problems.append(f"check after the repair failed: {e.code} {e}")
        if src and _sha256(src) != ev["source_sha256"]:
            problems.append(f"the source file changed: {src}")
        ev["repair_result"] = {k: rep.get(k) for k in ("ok", "error_code", "message", "before", "after")}
        if problems:
            _restore(snap)
            ev["restored"] = True
            decision = "FAILED" if not rep["ok"] else "REJECTED"
            return done(False, decision, f"{code} on {gid} {decision.lower()}, building restored: "
                        + "; ".join(problems[:6]), "REPAIR_REJECTED" if rep["ok"] else rep["error_code"],
                        evidence=ev, problems=problems)
        if folder:
            ev["after_gml"] = os.path.join(folder, "after.gml" if workdir else f"{gid}_after.gml")
            export.__wrapped__(ev["after_gml"], version, scope="IDS", gml_ids=scope_ids([root]), xsd=False)
        changed = [c["gml_id"] or c["object"] for c in ev["geometry_diff"]["changed"]]
        idle = not grant and not any(ev["geometry_diff"].values()) and before == after \
            and rep.get("before") == rep.get("after")
        return done(True, "APPLIED", f"{code} on {gid}: {rep['message']}; roofs, identity and window/door walls "
                    "unchanged, no check got worse"
                    + ("" if grant else "; nothing changed" if idle else "; draft waits for a person's review"),
                    evidence=ev, changed=changed, idle=idle,
                    created=ev["geometry_diff"]["created"])
    except GeneratorExit:   # closed before the check after it: nobody knows whether the repair may stay
        _restore(snap)
        raise
    finally:
        _drop_snapshot(snap)


def _review_fields(ev) -> dict:
    """What the review dashboard shows of an attempt (the incident keeps the rest)."""
    d = ev.get("geometry_diff") or {}
    return {"findings_before": ev.get("before"), "findings_after": ev.get("after"),
            "roof_check": ev.get("roof_check"), "association_check": ev.get("association_check"),
            "identity_check": ev.get("identity_check"), "before_gml": ev.get("before_gml"),
            "after_gml": ev.get("after_gml"), "restored": bool(ev.get("restored")),
            "geometry_changes": {"created": d.get("created", []), "deleted": d.get("deleted", []),
                                 "changed": [{k: c.get(k) for k in ("gml_id", "feature", "moved", "max_move_m",
                                                                    "vertices", "faces")}
                                             for c in d.get("changed", [])]},
            "previews": None}  # shortcut: no before/after images; headless runs have no viewport


def _findings_codes(res) -> list:
    return sorted({c for b in res["buildings"].values() for c in list(b.get("checks") or {})
                   + list(b.get("citydoctor") or {})})


@_command
@busy("Repairing")
@reusing_exports()
def autonomous_repair_building(building_id, workdir, citydoctor=False, version="3.0", source_path=None) -> dict:
    """The unattended loop for one building, without any dialog: check -> for each finding the knowledge base's
    first repair that is allowed unattended (each procedure at most once) -> ``request_targeted_repair(mode=
    "autonomous")`` -> check again. Findings without such a repair (unknown, unsafe only, manual only) are recorded
    ``NOT_ATTEMPTED`` in the review queue. ``outcome``: ``CLEAN`` (nothing found), ``NEEDS_HUMAN_REVIEW`` (repaired
    drafts, nothing left), ``BLOCKED_GEOMETRY`` (findings left that could not be repaired safely, or the building
    cannot be checked). Always returns; a summary is written to ``workdir/<building>/autonomous_summary.json``."""
    import json
    import os
    from . import finding_catalog as fc
    root = _building(building_id, parts=True)
    gid = _gid(root)
    os.makedirs(os.path.join(workdir, gid), exist_ok=True)
    summary = {"building_id": gid, "attempts": [], "not_attempted": [], "found": [], "left": []}

    def finish(outcome, message):
        summary.update(outcome=outcome, reason=message)
        with open(os.path.join(workdir, gid, "autonomous_summary.json"), "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=1, default=str)
        kept = any(a["review_state"] == "NEEDS_HUMAN_REVIEW" for a in summary["attempts"])
        return result(True, message=f"{gid}: {outcome} - {message}", changed=[gid] if kept else [], **summary)

    try:
        summary["found"] = _findings_codes(validate.__wrapped__([gid], version, citydoctor))
    except CommandError as e:
        return finish("BLOCKED_GEOMETRY", f"cannot be checked: {e.code} {e}")
    if not summary["found"]:
        return finish("CLEAN", "no findings")
    plan = {}
    for code in summary["found"]:
        g = fc.guidance(code)
        pick = next((r["repair"] for r in g["repairs"] if r["class"] != "diagnosis"
                     and fc.permission(r["repair"], mode="autonomous")["allowed"]), None)
        if pick:
            plan.setdefault(pick, []).append(code)
            continue
        why = g["next_step"] if g["match"]["match"] == "known" else f"{g['match']['match']} finding: {g['next_step']}"
        attempt = fc.new_id()
        fc.record_incident(kind="finding", building_id=gid, finding_code=code, decision="RECORDED",
                           note=f"not attempted unattended: {why}", incident_id=attempt)
        fc.review_event(attempt, "NOT_ATTEMPTED", "agent (autonomous)", building_id=gid, finding_code=code,
                        kb_id=g["match"]["kb_id"], repair=None, mode="autonomous", incident_id=attempt,
                        note=why[:300])
        summary["not_attempted"].append({"finding_code": code, "attempt_id": attempt, "reason": why})
    for rep_code, codes in plan.items():
        r = request_targeted_repair.__wrapped__(gid, rep_code, finding_code=codes[0], citydoctor=citydoctor,
                                                version=version, mode="autonomous", workdir=workdir,
                                                source_path=source_path)
        summary["attempts"].append({"repair": rep_code, "finding_codes": codes, "attempt_id": r["incident_id"],
                                    "review_state": r["review_state"], "message": r["message"][:300]})
    try:
        summary["left"] = _findings_codes(validate.__wrapped__([gid], version, citydoctor))
    except CommandError as e:
        return finish("BLOCKED_GEOMETRY", f"cannot be checked after the repairs: {e.code} {e}")
    if summary["left"]:
        return finish("BLOCKED_GEOMETRY", f"left after the safe repairs: {summary['left']} (evidence kept, "
                                          "see review queue)")
    return finish("NEEDS_HUMAN_REVIEW", f"{len(summary['attempts'])} repair(s) kept as drafts for review")


@_command
def list_repair_reviews(building_id=None, state=None) -> dict:
    """The review queue: one item per repair attempt with its state (``finding_catalog.REVIEW_STATES``), building,
    finding, repair, knowledge-base case, geometry changes, before/after findings, roof / window-door / identity
    checks, snapshot files and the full history. Reading it needs no conversation and no running repair."""
    from . import finding_catalog as fc
    items = fc.review_queue(building_id, state)
    return result(True, message=f"{len(items)} attempt(s); "
                                f"{sum(1 for i in items if i['state'] == 'NEEDS_HUMAN_REVIEW')} waiting for review",
                  reviews=items)


def _review_item(attempt_id):
    from . import finding_catalog as fc
    it = next((i for i in fc.review_queue() if i["attempt_id"] == attempt_id), None)
    if it is None:
        raise CommandError("NOT_FOUND", f"no repair attempt {attempt_id!r} in the review queue")
    return it


@_command
@busy("Reviewing the repair")
def review_repair(attempt_id, decision, approval=None, note="", restore=True) -> dict:
    """A person's decision on a finished attempt (``NEEDS_HUMAN_REVIEW``): ``accept`` -> ``HUMAN_APPROVED``,
    ``reject`` -> ``HUMAN_REJECTED`` (with ``restore`` the building in the scene goes back to ``before.gml``).
    ``approval`` must be the one-time token of the review dialog (``cgml.review_repair``); an agent cannot review
    its own repairs. Accepting never changes a procedure's status in the catalog."""
    from . import finding_catalog as fc
    it = _review_item(str(attempt_id))
    decision = str(decision or "").lower()
    if decision not in ("accept", "reject"):
        raise CommandError("BAD_ARGUMENT", "decision must be 'accept' or 'reject'")
    grant = _take_approval(approval, it["attempt_id"], "REVIEW")
    if grant is None:
        raise CommandError("REPAIR_NEEDS_REVIEW", "only a person can review a repair: use the review dialog "
                                                  "(bpy.ops.cgml.review_repair('INVOKE_DEFAULT', attempt_id=...))")
    if it["state"] != "NEEDS_HUMAN_REVIEW":
        raise CommandError("BAD_ARGUMENT", f"{attempt_id} is {it['state']}, not waiting for review")
    restored = None
    if decision == "reject" and restore:
        restored = _restore_version(it)
    state = "HUMAN_APPROVED" if decision == "accept" else "HUMAN_REJECTED"
    fc.review_event(it["attempt_id"], state, f"{grant['via']} at {grant['granted']}", note=str(note or "")[:500],
                    retained=decision == "accept" or not restored, restored_from=restored)
    return result(True, message=f"{attempt_id}: {state}" + (f", building restored from {restored}" if restored else ""),
                  state=state, changed=[it["building_id"]] if restored else [])


@_command
@busy("Restoring the earlier version")
def restore_repair_version(attempt_id, approval=None) -> dict:
    """Put the building of an attempt back to its ``before.gml`` (the snapshot written before the repair): the
    building's objects in the scene are replaced by City Modeler's import of that file. Needs the review dialog's
    token (a person)."""
    from . import finding_catalog as fc
    it = _review_item(str(attempt_id))
    grant = _take_approval(approval, it["attempt_id"], "REVIEW")
    if grant is None:
        raise CommandError("REPAIR_NEEDS_REVIEW", "only a person can restore a version: use the review dialog")
    path = _restore_version(it)
    fc.review_event(it["attempt_id"], it["state"], f"{grant['via']} at {grant['granted']}", restored_from=path,
                    retained=False, note=f"restored from {path}")
    return result(True, message=f"{it['building_id']} restored from {path}", changed=[it["building_id"]])


def _restore_version(it):
    import os
    path = it.get("before_gml")
    if not path or not os.path.isfile(path):
        raise CommandError("NOT_FOUND", f"no snapshot file for {it['attempt_id']} (before_gml {path!r})")
    root = find_object(it["building_id"])
    if root is not None:
        _remove_objects([root, *descendants_of(root)])
    from .. import open_job
    background_job.run(open_job(path, undo=False))   # the command (or its caller) pushes the undo step
    if find_object(it["building_id"]) is None:
        raise CommandError("INTERNAL", f"import of {path} did not bring back {it['building_id']}")
    return path


@_command
def recover_interrupted_repairs() -> dict:
    """After a crash: every attempt still ``REPAIR_RUNNING`` from another process becomes ``AUTO_REJECTED``
    (interrupted). The source was never written; the snapshot ``before.gml`` and the record stay; the half-repaired
    scene of the dead process is gone. Call it when a session starts, while no other Blender is repairing."""
    import os
    from . import finding_catalog as fc
    done_ = []
    for it in fc.review_queue(state="REPAIR_RUNNING"):
        if it.get("pid") == os.getpid():
            continue
        fc.record_incident(kind="repair", building_id=it.get("building_id"), finding_code=it.get("finding_code"),
                           repair=it.get("repair"), decision="FAILED", note="interrupted: the process ended during "
                           "the repair; recovered in a later session", incident_id=f"{it['attempt_id']}")
        fc.review_event(it["attempt_id"], "AUTO_REJECTED", "recover_interrupted_repairs", interrupted=True,
                        retained=False, note="interrupted; previous version: before.gml; source untouched")
        done_.append(it["attempt_id"])
    return result(True, message=f"{len(done_)} interrupted repair(s) marked AUTO_REJECTED", recovered=done_)


@_command
def validate_repair_result(building_id, baseline, citydoctor=False, version="3.0") -> dict:
    """Check the building again and compare with ``baseline`` (``evidence["before"]`` of a repair, ``{"validator:code":
    n}``): ``worse`` (codes that rose), ``better``, ``same``. ``ok`` is False when anything got worse."""
    gid = _gid(_building(building_id, parts=True))
    now, res = _check_counts(gid, citydoctor, version)
    worse = _worse(dict(baseline or {}), now)
    better = {k: [n, now.get(k, 0)] for k, n in dict(baseline or {}).items() if now.get(k, 0) < n}
    return result(not worse, "" if not worse else "REPAIR_REJECTED",
                  f"{len(worse)} code(s) worse, {len(better)} better", counts=now, worse=worse, better=better,
                  xsd=res.get("xsd"))


@_command
def record_error_incident(finding_code, building_id=None, raw=None, note="") -> dict:
    """Record a finding as a ``candidate`` incident (an unknown error, a case worth remembering). Writes the
    raw diagnostic output as given; never creates a repair rule or a status. Returns the incident and the match."""
    from . import finding_catalog as fc
    inc = fc.record_incident(kind="finding", building_id=str(building_id) if building_id else None,
                             finding_code=str(finding_code), raw=raw, note=note)
    return result(True, message=f"{inc['incident_id']}: {finding_code} recorded as candidate ({inc['kb_match']})",
                  incident=inc)
