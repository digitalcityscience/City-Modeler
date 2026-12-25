"""B77: deleting a building (X / Delete) removes its surfaces, openings and installations too.

Before, only the building object went; its surfaces stayed visible as loose objects and the
export wrote each of them as a con:OtherConstruction feature (found with user story US24).

Usage (isolated profile, see tickets/README.md):
  bash scripts/headless/run_regression.sh <out> test_b77_delete_takes_surfaces.py
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled, footprint  # noqa: E402

FAILURES = []


def check(label, cond, detail=""):
    print(f"  [{'OK' if cond else 'FAIL'}] {label}" + (f" - {detail}" if detail else ""))
    if not cond:
        FAILURES.append(label)


def many_at_once():
    """Several buildings in one Delete: the parent map is not rebuilt per building, meshes stay in the file, one undo."""
    from city_modeler.ops import authoring_core_ops, browse_gml
    for i in range(3):
        bpy.ops.cgml.building_new(points=footprint(10, 8, centre=(30.0 * (i + 2), 0.0, 0.0)), height=9.0)
    plain = bpy.data.objects.new("plain", None)
    bpy.context.scene.collection.objects.link(plain)
    before = {o.name for o in bpy.data.objects}
    meshes = {m.name for m in bpy.data.meshes}
    for o in bpy.context.scene.objects:
        o.select_set(o.get("cgml3_feature") == "Building")
    calls = []
    real = browse_gml.children_map
    for mod in (authoring_core_ops, browse_gml):
        mod.children_map = lambda: calls.append(1) or real()
    try:
        bpy.ops.ed.undo_push(message="before")
        done = bpy.ops.cgml.guarded_delete()
        bpy.ops.ed.undo_push(message="after")
    finally:
        for mod in (authoring_core_ops, browse_gml):
            mod.children_map = real
    left = {o.name for o in bpy.data.objects}
    check("several buildings deleted, the plain object kept", done == {'FINISHED'} and left == {"plain"}, str(left))
    check("meshes stay in the file", meshes <= {m.name for m in bpy.data.meshes})
    check("parent map built twice for four buildings", len(calls) == 2, str(len(calls)))
    bpy.ops.ed.undo()
    check("one undo brings all back", {o.name for o in bpy.data.objects} == before)


def like_blenders_own():
    """What else uses an object decides what Delete leaves: the same as ``object.delete``, however it is done."""
    def left(delete, op):
        bpy.data.batch_remove(list(bpy.data.objects))
        scene = bpy.context.scene
        other, loose = bpy.data.scenes.new("Other"), bpy.data.collections.new("Loose")
        objs = {n: bpy.data.objects.new(n, bpy.data.meshes.new(n)) for n in
                ("plain", "two scenes", "fake user", "in a loose collection", "pointed at", "child of plain")}
        for o in objs.values():
            scene.collection.objects.link(o)
            o.select_set(o.name in op)
        other.collection.objects.link(objs["two scenes"])
        objs["fake user"].use_fake_user = True
        loose.objects.link(objs["in a loose collection"])
        scene["points"] = objs["pointed at"]
        objs["child of plain"].parent = objs["plain"]
        delete()
        out = sorted((o.name, o.parent and o.parent.name, o.users, sorted(s.name for s in o.users_scene)) for o in bpy.data.objects)
        meshes = sorted((m.name, m.users) for m in bpy.data.meshes if m.name in objs)
        del scene["points"]
        bpy.data.batch_remove([other, loose, *(m for m in bpy.data.meshes if m.name in objs)])
        return out, meshes
    for op in (["plain"], ["plain", "two scenes"], ["fake user"], ["in a loose collection"], ["pointed at", "plain"]):
        ours, native = left(bpy.ops.cgml.guarded_delete, op), left(bpy.ops.object.delete, op)
        check(f"Delete {op} leaves what Blender leaves", ours == native, f"{ours} / {native}" if ours != native else "")


def main():
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    bpy.data.batch_remove(list(bpy.context.scene.objects))  # the factory Cube would be exported as a Building
    bpy.ops.cgml.building_new(points=footprint(10, 8, centre=(0.0, 0.0, 0.0)), height=9.0)
    keep = bpy.context.view_layer.objects.active
    bpy.ops.cgml.building_new(points=footprint(10, 8, centre=(30.0, 0.0, 0.0)), height=9.0)
    gone = bpy.context.view_layer.objects.active
    bpy.ops.cgml.roof_add(roof_type="3100")
    names = [gone.name] + [c.name for c in gone.children_recursive]
    gone_id = gone["gml_id"]
    check("building has surfaces", len(names) > 5, str(len(names)))
    for o in bpy.context.scene.objects:
        o.select_set(False)
    gone.select_set(True)
    bpy.context.view_layer.objects.active = gone
    check("delete finished", bpy.ops.cgml.guarded_delete() == {'FINISHED'})
    check("building and all its surfaces removed", not any(n in bpy.data.objects for n in names))
    check("the other building untouched", keep.name in bpy.data.objects and len(keep.children) >= 6)
    path = os.path.join(tempfile.mkdtemp(), "b77.gml")
    bpy.ops.cgml3.export_gml_file(filepath=path)
    txt = open(path, encoding="utf-8").read()
    check("export has no stray OtherConstruction", "OtherConstruction" not in txt)
    import re
    ids = re.findall(r"<bldg:Building gml:id=\"([^\"]+)\"", txt)
    check("export has only the kept building", ids == [keep["gml_id"]], f"{ids} keep={keep['gml_id']} gone={gone_id}")
    many_at_once()
    like_blenders_own()
    if FAILURES:
        raise SystemExit(f"FAILED: {FAILURES}")
    print("ALL OK")


main()
