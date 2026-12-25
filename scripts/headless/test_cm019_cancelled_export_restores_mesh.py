"""CM-019: a cancelled export must leave a Building its own mesh.

The writers pointed a semantic-objects Building at a temporary merged mesh during the export; one that stopped half way
left it there, and every later export wrote the stale copy. Now the scene is only read: an export closed after any step
(Esc) or stopped by an error leaves objects, meshes, ids and selection as they were, and between two steps nothing sees
the writer's parent -> children map.

Usage: blender -b --python-exit-code 1 --python scripts/headless/test_cm019_cancelled_export_restores_mesh.py
"""
import importlib
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))
sys.path.insert(0, HERE)

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled, footprint  # noqa: E402
from test_b24_header_tool_strip import check, FAILURES  # noqa: E402


def state():
    return ({o.name: (o.data.name if o.data else None, o.get("gml_id"), o.select_get()) for o in bpy.data.objects},
            len(bpy.data.meshes), len(bpy.data.materials))


def main():
    ok, mod = ensure_addon_enabled()
    check("add-on enabled", ok, mod)

    def m(name):
        return importlib.import_module(f"{mod}.{name}")
    bj, eg, helpers = m("common.background_job"), m("ops.export_gml"), m("shared.object_helpers")
    for i in range(3):
        bpy.ops.cgml.building_new(points=footprint(centre=(30.0 * i, 0.0, 0.0)))
    bldg = next(o for o in bpy.data.objects if o.get("cgml3_feature") == "Building")
    del bldg["gml_id"]   # the writer gives it one
    before = state()

    for version in ("3.0", "2.0"):
        for stop in (2, 3, 4, "error"):
            maps = []

            def steps(job):
                out = os.path.join(job.temp_dir(), "o.gml")
                with eg.new_ids() as ids:
                    export, sent = eg.write_gml_steps(job, eg.options(citygml_version=version), out, ids), None
                    for n in range(1, 99):
                        step = export.send(sent)
                        maps.append(helpers.export_child_map)
                        if n == 4 and stop == "error":
                            raise ValueError("Refusing to export")
                        if n == stop:
                            job.cancel()
                        sent = yield step
            job = bj.Job("Export", steps, undo=False)
            try:
                bj.run(job)
            except ValueError:
                pass
            check(f"CityGML {version}, stopped at {stop}: the scene is as before",
                  job.state == ("failed" if stop == "error" else "cancelled") and state() == before, job.state)
            check("... no map between the steps", maps and not any(x is not None for x in maps))

    target = os.path.join(tempfile.mkdtemp(), "o.gml")
    bpy.ops.cgml3.export_gml_file(filepath=target)
    after = state()
    check("a finished export keeps the id it wrote", bldg.get("gml_id") and bldg["gml_id"] in open(target).read())
    before[0][bldg.name] = after[0][bldg.name]
    check("... and changes nothing else", after == before)

    print("ALL PASS" if not FAILURES else f"{len(FAILURES)} FAIL: {FAILURES}")
    if FAILURES:
        sys.exit(1)


if __name__ == "__main__":
    main()
