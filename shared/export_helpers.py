# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Author: Virtual City Systems
# Year: 2026
"""
Shared export helper functions used by both File-Export and DB-Export operators.
Eliminates duplication between CGML3_OT_ExportGMLFile and CGML3_OT_ExportToDB.
"""
import datetime
import bpy

from . import object_helpers


def log_text_to_blender(name_prefix: str, content: str):
    """Write log content to a Blender text block."""
    name = f"{name_prefix}_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
    tb = bpy.data.texts.get(name) or bpy.data.texts.new(name)
    tb.clear()
    tb.write(content[:2_000_000])


def feature_name(obj, feat_id: str, use_object_name: bool = False) -> str:
    """The gml:name to write for ``obj`` ("" = none): the source's name the importer kept ("gml:name"),
    else, with ``use_object_name`` (installations, ticket 04), the Blender object name unless that is
    only the id or the id with Blender's ".001" duplicate suffix (not a name anybody gave)."""
    import re
    v = obj.get("gml:name")
    if v is not None:
        text = str(v).strip()
        return "" if text == feat_id else text
    if not use_object_name:
        return ""
    name = obj.name or ""
    return "" if re.sub(r"\.\d{3,}$", "", name) in ("", feat_id, str(obj.get("gml_id") or "")) else name


def is_export_helper(obj) -> bool:
    """True for add-on helper objects that are never CityGML features
    (the Browse first index preview, see ops/browse_gml.py)."""
    try:
        return bool(obj.get("cgml3_browse_path"))
    except Exception:
        return False


def object_is_viewport_visible(obj, ctx=None) -> bool:
    """Return False for objects hidden in the Outliner/current viewport."""
    if obj is None:
        return False

    view_layer = None
    try:
        view_layer = getattr(ctx, "view_layer", None)
    except Exception:
        view_layer = None
    if view_layer is None:
        try:
            view_layer = bpy.context.view_layer
        except Exception:
            view_layer = None

    try:
        if bool(getattr(obj, "hide_viewport", False)):
            return False
    except Exception:
        pass

    try:
        if view_layer is not None:
            if obj.hide_get(view_layer=view_layer):
                return False
        elif obj.hide_get():
            return False
    except TypeError:
        try:
            if obj.hide_get():
                return False
        except Exception:
            pass
    except Exception:
        pass

    try:
        if view_layer is not None:
            return bool(obj.visible_get(view_layer=view_layer))
        return bool(obj.visible_get())
    except TypeError:
        try:
            return bool(obj.visible_get())
        except Exception:
            return True
    except Exception:
        return True


def children_of(obj):
    """``obj.children`` for writer code: Blender scans every object of the file per call, a running export looks it
    up in the map ``restoring_semantic_merge`` built once (the writers do not add, remove or reparent objects)."""
    kids = object_helpers.export_child_map
    return obj.children if kids is None else kids.get(obj, ())


def descendants_of(obj):
    """``obj.children_recursive`` (same order) through ``children_of``."""
    if object_helpers.export_child_map is None:
        return obj.children_recursive
    out = []
    for child in children_of(obj):
        out.append(child)
        out += descendants_of(child)
    return out


SEMANTIC_MERGE_SUFFIX = "__semantic_merge"


def restoring_semantic_merge(export_fn):
    """Wrap a writer so a Building/BuildingPart never keeps the temporary merged mesh the writer points it at,
    even when the export is cancelled half-way (CM-019: a refused degenerate polygon left the merged copy on the
    Building; every later export wrote that stale copy and dropped all repairs made on the surface objects)."""
    import functools

    @functools.wraps(export_fn)
    def wrapper(*args, **kwargs):
        own = {o.as_pointer(): o.data for o in bpy.data.objects if o.type == 'MESH'}
        object_helpers.export_child_map = object_helpers.children_map()
        try:
            return export_fn(*args, **kwargs)
        finally:
            object_helpers.export_child_map = None
            for o in bpy.data.objects:
                d = own.get(o.as_pointer())
                if d is not None and o.data is not d and SEMANTIC_MERGE_SUFFIX in o.data.name:
                    o.data = d
            bpy.data.batch_remove([m for m in bpy.data.meshes if SEMANTIC_MERGE_SUFFIX in m.name and m.users == 0])
    return wrapper
