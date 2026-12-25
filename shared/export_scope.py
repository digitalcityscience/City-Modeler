"""Explicit export scope and the written/skipped record (B56, agent plan A1).

The writers export the selected features (plus their hierarchy) when something is selected, else the
whole scene. A forgotten selection used to export one building silently. Now the export operators take
``scope`` (SCENE / SELECTION / IDS): the writer gets the objects as a list, the selection stays as it is, and
the written top-level features are read back from the file, so the report and
``scene["cgml_last_export"]`` say what was written and what was skipped.
"""
from __future__ import annotations

import json
import time

SCOPES = ("SCENE", "SELECTION", "IDS")
LAST_EXPORT_KEY = "cgml_last_export"


_CITYGML_OBJECT_KEYS = ("cgml3_feature", "gml_id", "ModelType", "structure_type", "structure_part",
                        "cgml_semantic_type", "feature_type")
_CITYGML_MATERIAL_KEYS = ("SurfaceType", "surface_type", "gml_polygon_id", "con_surface_id")


def is_plain_blender_object(obj, feature_type_prop="ModelType") -> bool:
    """B79: an object without any CityGML marking (the startup Cube, a helper plane). The writers used
    to export it as a Building named after the object; now they skip it and the report names it."""
    keys = _CITYGML_OBJECT_KEYS + ((feature_type_prop,) if feature_type_prop else ())
    try:
        if any(str(obj.get(k) or "").strip() for k in keys):
            return False
        for mat in getattr(getattr(obj, "data", None), "materials", None) or ():
            if mat is not None and any(str(mat.get(k) or "").strip() for k in _CITYGML_MATERIAL_KEYS):
                return False
    except Exception:
        return False  # unreadable: keep the old behaviour
    return True


def plain_objects(scene) -> list[str]:
    """Names of the visible meshes / curves / empties the writers skip as not CityGML (B79)."""
    from .export_helpers import is_export_helper
    out = []
    for obj in scene.objects:
        try:
            if obj.type in ("MESH", "CURVE", "EMPTY") and obj.visible_get() and not is_export_helper(obj)                     and is_plain_blender_object(obj):
                out.append(obj.name)
        except Exception:
            pass
    return out


def _feature_name(obj) -> str:
    try:
        return str(obj.get("cgml3_feature") or obj.get("feature_type") or "").strip()
    except Exception:
        return ""


def _gml_id(obj) -> str:
    try:
        return str(obj.get("gml_id") or "").strip()
    except Exception:
        return ""


def top_level_feature_objects(scene) -> dict:
    """``{gml_id: object}`` of the scene's top-level features (no feature ancestor)."""
    from .export_helpers import is_export_helper

    out: dict = {}
    for obj in scene.objects:
        parent = obj.parent  # first: it rules out most objects (panels ask this for the whole scene)
        while parent is not None and not _feature_name(parent):
            parent = parent.parent
        if parent is not None or not _feature_name(obj):
            continue
        gid = _gml_id(obj)
        if gid and not gid.endswith(("_outer", "_geom")) and not is_export_helper(obj):
            out.setdefault(gid, obj)
    return out


def same_ids(scene) -> dict[str, list]:
    """``{gml_id: [objects]}`` of top-level features sharing a gml:id (Shift+D makes one)."""
    from .export_helpers import is_export_helper

    groups: dict = {}
    for obj in scene.objects:
        feat, gid = _feature_name(obj), _gml_id(obj)
        if not feat or not gid or gid.endswith(("_outer", "_geom")) or is_export_helper(obj):
            continue
        parent = obj.parent
        while parent is not None and not _feature_name(parent):
            parent = parent.parent
        if parent is None:
            groups.setdefault(gid, []).append(obj)
    return {gid: objs for gid, objs in groups.items() if len(objs) > 1}


def identity_conflicts(scene) -> dict[str, list[str]]:
    """3DT-1: ``{gml_id: [object names]}`` of ``same_ids`` where one of them was adopted from 3D Tiles. Such a file
    would hold two features with one id; nothing is written.
    (Older duplicate cases without a 3D Tiles object are left to the writers as before.)"""
    return {gid: [o.name for o in objs] for gid, objs in same_ids(scene).items()
            if any(o.get("tiles3d_source_id") for o in objs)}


def same_id_text(gid: str, objs) -> str:
    names = [o.name for o in objs]
    return (f"{'Two' if len(names) == 2 else len(names)} buildings share the id {gid}: {', '.join(names[:-1])} and "
            f"{names[-1]}. Delete the copy, or give it another gml_id (Object Properties > Custom Properties)")


def top_level_features(scene) -> dict[str, str]:
    """``{gml_id: feature type}`` of the scene's top-level features (no feature ancestor)."""
    return {gid: _feature_name(obj) for gid, obj in top_level_feature_objects(scene).items()}


def scope_ids(objs, kinds=()) -> list[str]:
    """gml:ids of the top-level features ``objs`` belong to (only of the feature types ``kinds``)."""
    out = set()
    for obj in objs:
        top = None
        while obj is not None:
            top, obj = obj if _feature_name(obj) else top, obj.parent
        if top is not None and _gml_id(top) and (not kinds or _feature_name(top) in kinds):
            out.add(_gml_id(top))
    return sorted(out)


def parse_ids(text) -> list[str]:
    """What a person or an agent typed: GML ids from a list or a comma/semicolon/whitespace separated string."""
    if isinstance(text, (list, tuple)):
        return [str(s).strip() for s in text if str(s).strip()]
    return [s for s in str(text or "").replace(";", ",").replace(",", " ").split() if s]


def validate_scope(view_layer, scene, scope: str, gml_ids=()) -> set:
    """The ids IDS selects; ``ValueError`` for an unknown scope, an empty selection with SELECTION, ids that
    are not top-level features of the scene with IDS, and when every feature to write is hidden (the writers
    skip hidden objects). Nothing is written then."""
    if scope not in SCOPES:
        raise ValueError(f"unknown export scope {scope!r} (use one of {', '.join(SCOPES)})")
    conflicts = identity_conflicts(scene)
    if conflicts:
        gid, names = next(iter(conflicts.items()))
        raise ValueError(f"identity conflict: gml:id {gid} is used by {', '.join(names)} (one adopted from "
                         f"3D Tiles as the same building); delete one or adopt it as a new feature"
                         + (f" (+{len(conflicts) - 1} more)" if len(conflicts) > 1 else ""))
    if scope == "SELECTION" and not any(o.select_get(view_layer=view_layer) for o in view_layer.objects):
        raise ValueError("export scope SELECTION but nothing is selected")
    ids = parse_ids(gml_ids) if scope == "IDS" else []
    if scope == "IDS" and not ids:
        raise ValueError("export scope IDS needs at least one GML id")
    known = top_level_feature_objects(scene)
    missing = [i for i in ids if i not in known]
    if missing:
        raise ValueError("not a top-level feature of the scene: " + ", ".join(missing[:10]))
    wanted = [known[i] for i in ids] or list(known.values())
    if scope != "SELECTION" and wanted and not any(o.visible_get(view_layer=view_layer) for o in wanted):
        raise ValueError(f"all {len(wanted)} city object(s) to export are hidden: nothing was written. "
                         "Show them (Alt+H, or the eye icon in the Outliner) and export again")
    return set(ids)


def scope_objects(view_layer, scene, scope: str, gml_ids=()) -> list:
    """The objects the writers start from for ``scope`` ([]: the whole scene); nothing in the scene is touched.
    Raises ``ValueError`` like ``validate_scope``."""
    wanted = validate_scope(view_layer, scene, scope, gml_ids)
    if scope == "SELECTION":
        return [o for o in view_layer.objects if o.select_get(view_layer=view_layer)]
    return [o for o in view_layer.objects
            if _gml_id(o) in wanted and _feature_name(o) and o.visible_get(view_layer=view_layer)] if wanted else []


def written_feature_ids(path: str) -> list[str]:
    """gml:id of every top-level feature (child of a cityObjectMember) in the written file."""
    import xml.etree.ElementTree as ET

    gml_id = "{http://www.opengis.net/gml}id"
    gml32_id = "{http://www.opengis.net/gml/3.2}id"
    ids, depth_member = [], None
    depth = 0
    for event, el in ET.iterparse(path, events=("start", "end")):
        if event == "start":
            depth += 1
            if el.tag.endswith("}cityObjectMember"):
                depth_member = depth
            elif depth_member is not None and depth == depth_member + 1:
                gid = el.get(gml32_id) or el.get(gml_id)
                if gid:
                    ids.append(gid)
        else:
            if depth_member is not None and depth == depth_member:
                depth_member = None
            depth -= 1
            if depth_member is None:
                el.clear()
    return ids


def export_record(scene, path: str, version: str, scope: str, target: str, geometry_skipped, written) -> dict:
    """What was written and what was not: ``written`` (``written_feature_ids`` of the file) against the scene.
    ``geometry_skipped``: the faces without area the writer left out."""
    features = top_level_features(scene)
    written_set = set(written)
    skipped = [gid for gid in features if gid not in written_set]
    by_type: dict[str, int] = {}
    for gid in written:
        t = features.get(gid, "?")
        by_type[t] = by_type.get(t, 0) + 1
    return {
        "path": path, "version": version, "scope": scope, "target": target,
        "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "written_count": len(written), "skipped_count": len(skipped), "not_citygml": plain_objects(scene),
        "written": written, "skipped": skipped, "written_by_type": by_type,
        "xsd": "not run", "geometry_checked": False,  # B57: say what was not checked
        "geometry_skipped": list(geometry_skipped or ()),
    }


def store_record(scene, rec: dict) -> None:
    scene[LAST_EXPORT_KEY] = json.dumps(rec)


def no_function_text(rec: dict) -> str:
    missing = rec.get("no_function") or []
    return (f"{len(missing)} building(s) without bldg:function (set it on the Attributes card): "
            + ", ".join(missing[:5]) + (" ..." if len(missing) > 5 else "")) if missing else ""


def skipped_text(skipped) -> str:
    """What the writer left out, in one sentence."""
    n = len({s["feature"] for s in skipped})
    return (f"{len(skipped)} polygon(s) without area in {n} building(s) left out (their corners coincide, "
            "there is no surface to write)")


def upload_summary(rec: dict, done: dict, end: str) -> str:
    """``summary`` of an upload: ``done`` is what the database counted, a filter may have left out some of the file."""
    n, of = done["written"], rec["written_count"]
    text = f"{n} building{'s' if n != 1 else ''} written" if set(rec["written_by_type"]) <= {"Building"} else \
        f"{n} city object{'s' if n != 1 else ''} written"
    if end:
        old = done["ended"]
        text += (f", {old} old version{'s' if old != 1 else ''} "
                 + ("ended (kept as history)" if end == "terminate" else "deleted"))
    if n < of:
        text += f"; the area and other filters left out {of - n} of {of}"
    return summary(rec, text)


def summary(rec: dict, text: str = "") -> str:
    """One line for the operator report. ``text``: how it begins, instead of with the features of the file."""
    text = text or (f"{rec['written_count']} feature(s) written"
                    + (f", {rec['skipped_count']} skipped" if rec["skipped_count"] else "")
                    + f" ({'whole scene' if rec['scope'] == 'SCENE' else 'selected'})")
    if rec["skipped"]:
        text += ": skipped " + ", ".join(rec["skipped"][:5]) + (" ..." if len(rec["skipped"]) > 5 else "")
    plain = rec.get("not_citygml") or []
    if plain:
        text += (f"; {len(plain)} Blender object(s) without a CityGML type not written: "
                 + ", ".join(plain[:5]) + (" ..." if len(plain) > 5 else "") + " (Make CityGML turns one into a building)")
    if rec.get("geometry_skipped"):
        text += "; " + skipped_text(rec["geometry_skipped"])
    for note in rec.get("notes") or ():   # CJ-03: what a CityJSON export left out
        text += f"; {note}"
    return text


def last_export(scene) -> dict | None:
    raw = scene.get(LAST_EXPORT_KEY)
    return json.loads(raw) if raw else None
