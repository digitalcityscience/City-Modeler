# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Author: Virtual City Systems
# Year: 2026
"""Small duck-typed helpers shared by semantic object code."""

from __future__ import annotations

import sys
from typing import Any, Callable, Iterator, Optional


def safe_get(block: Any, key: str, default: Any = None) -> Any:
    """Read a custom property, returning ``default`` for inaccessible blocks."""
    try:
        return block.get(key, default)
    except Exception:
        return default


def face_material(mesh: Any, poly: Any) -> Any:
    """The material a mesh polygon's ``material_index`` points at, or ``None``
    if the index is out of range (an empty/mismatched material slot list)."""
    materials = mesh.materials
    idx = poly.material_index
    return materials[idx] if 0 <= idx < len(materials) else None


export_child_map = None  # the children_map of the export running now (export_helpers.restoring_semantic_merge)


def children_map() -> dict:
    """``{parent: [children]}`` of every object in the file, in ``Object.children`` order. ``Object.children``
    walks the whole file on each access: build this once per walk (or scan) instead of reading it per node."""
    bpy = sys.modules["bpy"]  # no import: background workers load this file too (test_t08_no_bpy)
    out: dict = {}
    for child in bpy.data.objects:
        parent = child.parent
        if parent is not None:
            out.setdefault(parent, []).append(child)
    return out


def _child_lists(obj: Any) -> Callable[[Any], list]:
    object_type = getattr(getattr(sys.modules.get("bpy"), "types", None), "Object", None)
    if isinstance(object_type, type) and isinstance(obj, object_type):
        kids = children_map() if export_child_map is None else export_child_map
        return lambda node: kids.get(node, ())
    return lambda node: getattr(node, "children", []) or []  # stand-ins of the pure-Python tests


def breadth_first_descendants(
    obj: Any,
    should_descend: Optional[Callable[[Any], bool]] = None,
) -> Iterator[Any]:
    """Yield ``obj`` descendants in child-list breadth-first order.

    ``should_descend`` controls whether a yielded child contributes its own
    children. It lets callers retain domain-specific traversal boundaries
    without reimplementing the FIFO walk.
    """
    children = _child_lists(obj)
    queue = list(children(obj))
    while queue:
        child = queue.pop(0)
        yield child
        if should_descend is None or should_descend(child):
            queue.extend(children(child))
