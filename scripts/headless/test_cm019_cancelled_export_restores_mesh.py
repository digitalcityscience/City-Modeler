"""CM-019: a cancelled export must give a Building back its own mesh.

The writers point a semantic-objects Building at a temporary ``<name>__semantic_merge`` mesh and put the own mesh back
only after the object loop. A refused degenerate polygon stopped the loop: the Building kept the merged copy, every
later export wrote that stale copy and dropped the repairs made on the surface objects. Both writers are now wrapped by
``shared.export_helpers.restoring_semantic_merge``.

Usage: blender -b --python-exit-code 1 --python scripts/headless/test_cm019_cancelled_export_restores_mesh.py
"""
import importlib
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))
sys.path.insert(0, HERE)

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402
from test_b24_header_tool_strip import check, FAILURES  # noqa: E402


def main():
    ok, mod = ensure_addon_enabled()
    check("add-on enabled", ok, mod)
    helpers = importlib.import_module(f"{mod}.shared.export_helpers")
    for writer in ("io.writer.exporter", "io_v2.writer.exporter"):
        fn = importlib.import_module(f"{mod}.{writer}").export_blender_to_citygml3
        check(f"{writer} is wrapped", getattr(fn, "__wrapped__", None) is not None)

    own = bpy.data.meshes.new("bldg")
    obj = bpy.data.objects.new("bldg", own)
    bpy.context.scene.collection.objects.link(obj)

    @helpers.restoring_semantic_merge
    def cancelled_export():
        obj.data = bpy.data.meshes.new(f"bldg{helpers.SEMANTIC_MERGE_SUFFIX}")
        raise ValueError("Refusing to export degenerate CityGML geometry")

    try:
        cancelled_export()
    except ValueError:
        pass
    check("own mesh back after a cancelled export", obj.data == own, obj.data.name)
    check("merged mesh removed", not [m for m in bpy.data.meshes if helpers.SEMANTIC_MERGE_SUFFIX in m.name])

    print("ALL PASS" if not FAILURES else f"{len(FAILURES)} FAIL: {FAILURES}")
    if FAILURES:
        sys.exit(1)


if __name__ == "__main__":
    main()
