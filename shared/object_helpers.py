# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Author: Virtual City Systems
# Year: 2026
"""Small duck-typed helpers shared by semantic object code."""

from __future__ import annotations

import sys
from contextlib import contextmanager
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
    materials = slots_now(mesh)
    idx = poly.material_index
    return materials[idx] if 0 <= idx < len(materials) else None


held = None  # the ``HeldBuild`` of the running repairs: links, parents, slots and removals the scene does not have yet


def held_slots(mesh: Any) -> Optional[list]:
    """The materials a repair holds back for ``mesh``, else None."""
    return None if held is None else held.slots.get(mesh)


def slots_now(mesh: Any) -> Any:
    """The materials of ``mesh``, with what a repair holds back."""
    slots = held_slots(mesh)
    return mesh.materials if slots is None else slots


def parent_now(obj: Any) -> Any:
    """``obj.parent``, with what a repair holds back."""
    return obj.parent if held is None else held.parent_of.get(obj, obj.parent)


export_child_map = None  # the children_map of the export running now (export_helpers.with_child_map)


_maps = None  # inside ``scene_maps``: {name: map}


@contextmanager
def scene_maps():
    """Inside this block ``children_map``, ``children_of`` and ``agent_api.find_object`` look things up in maps built once.
    Code in it that adds, removes or reparents objects calls ``hierarchy_changed``."""
    global _maps
    outer = _maps
    _maps = {} if outer is None else outer
    try:
        yield
    finally:
        _maps = outer


def hierarchy_changed() -> None:
    if held is not None and _maps is not None:
        _maps.pop("children", None)   # the scene itself has not changed: the maps of its objects still hold
    elif _maps is not None:
        _maps.clear()


def scene_map(name: str, build: Callable[[], dict]) -> dict:
    """``build()``, kept inside ``scene_maps`` until the hierarchy changes."""
    if _maps is None:
        return build()
    if name not in _maps:
        _maps[name] = build()
    return _maps[name]


def children_map() -> dict:
    """``{parent: [children]}`` of every object in the file, in ``Object.children`` order. ``Object.children``
    walks the whole file on each access: build this once per walk (or scan) instead of reading it per node."""
    return scene_map("children", _children_map)


def children_of(obj: Any):
    """``obj.children`` through the map of the running export or ``scene_maps``: Blender scans every object of the file
    per call."""
    if export_child_map is not None:
        return export_child_map.get(obj, ())
    return obj.children if _maps is None else children_map().get(obj, ())


def descendants_of(obj: Any):
    """``obj.children_recursive`` (same order) through ``children_of``."""
    if export_child_map is None and _maps is None:
        return obj.children_recursive
    out = []
    for child in children_of(obj):
        out.append(child)
        out += descendants_of(child)
    return out


def _children_map() -> dict:
    bpy = sys.modules["bpy"]  # no import: background workers load this file too (test_t08_no_bpy)
    out: dict = {}
    for child in bpy.data.objects:
        parent = parent_now(child)
        if parent is not None and (held is None or child not in held.removed):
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
