"""What the panels keep between redraws (registry.scene_fact, the review file) follows the scene at once.

Usage: bash scripts/headless/run_regression.sh <out> test_panel_facts.py
"""
import os
import sys
import tempfile
import time
from importlib import import_module
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "tests"), os.path.join(HERE, "pydeps")]

import bpy  # noqa: E402

import ui_dump  # noqa: E402

FAILURES = []


def check(label, cond, detail=""):
    print(f"  [{'OK' if cond else 'FAIL'}] {label}" + (f" - {detail}" if detail else ""))
    if not cond:
        FAILURES.append(label)


def mod(name):
    return import_module(f"{ui_dump.ADDON}.{name}")


def add(name, parent=None, **props):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
    obj = bpy.data.objects.new(name, mesh)
    for k, v in props.items():
        obj[k] = v
    bpy.context.scene.collection.objects.link(obj)
    obj.parent = parent
    return obj


def building(gid):
    root = add(gid, cgml3_feature="Building", gml_id=gid)
    for kind in ("WallSurface", "RoofSurface"):
        add(f"{gid} {kind}", root, cgml3_feature=kind, gml_id=f"{gid}_{kind}", lod=2)
    return root


def naive(obj, should_descend=None):
    """The walk as it was: Object.children per node."""
    queue, out = list(obj.children), []
    while queue:
        child = queue.pop(0)
        out.append(child)
        if should_descend is None or should_descend(child):
            queue.extend(child.children)
    return out


def many_selected(wm, registry):
    """The Attributes panel says the same of a big selection as before, without walking it on every redraw."""
    card = mod("ui.attribute_card")
    roots = [building(f"M{i:03}") for i in range(200)]
    for root in roots:
        root["cgml_source"], root["bldg:storeysAboveGround"] = "authored", 2
    walls = [o for root in roots for o in root.children if o["cgml3_feature"] == "WallSurface"]
    for wall in walls:
        wall.data.materials.append(bpy.data.materials.new(wall.name))
    wm.cgml_panel_tab = "EDIT"

    def select(objs, active):
        for o in bpy.context.selected_objects:
            o.select_set(False)
        for o in objs:
            o.select_set(True)
        bpy.context.view_layer.objects.active = active
        bpy.context.view_layer.update()

    def panel():
        return "\n".join(ui_dump.panel_lines(card.CGML3_PT_Attributes, ui_dump.ours(bpy.types.Panel)))

    def redraw_ms():
        panel()  # the first one after a change looks at the selection
        times = []
        for _ in range(9):
            t = time.perf_counter()
            panel()
            times.append(time.perf_counter() - t)
        return min(times) * 1000

    family = [o for root in roots for o in (root, *root.children)]
    for what, active in (("building", roots[0]), ("wall", walls[0])):
        select([active], active)
        one = redraw_ms()
        check(f"one {what}: no count", "selected" not in panel())
        select(family, active)
        many = redraw_ms()
        check(f"Attributes redraw, active {what}: 200 buildings selected cost what one costs", many < 3 * one + 2,
              f"{one:.2f} -> {many:.2f} ms")
        check("they are counted", "200 selected: changes go to all" in panel())
    check("walls are counted", "(+199 selected)" in panel())
    check("same values", "differs" not in panel())
    card.element_write(walls[7], card.codelists.element_fields("WallSurface")[0], "x")
    registry.REGISTRY.mark_dirty()
    check("another wall has another material", "— differs —" in panel())
    select([roots[0], roots[1]], roots[0])
    check("smaller selection", "2 selected" in panel())
    wm.cgml_attr_storeys = 5
    check("the card writes to all selected, nothing differs", [r["bldg:storeysAboveGround"] for r in roots[:3]] == [5, 5, 2]
          and "[label] —" not in panel())
    select(roots[:3], roots[0])
    check("one more selected has other storeys", "[label] —" in panel())


def unload_all():
    """Unload All takes objects, meshes and materials with it, and nothing another object still uses."""
    bg, bm = mod("ops.browse_gml"), mod("common.background_job")

    def counts():
        return [len(d) for d in (bpy.data.objects, bpy.data.meshes, bpy.data.materials)]
    repo = os.path.join(HERE, "..", "..", "test_files", "CityJSON", "3dbag_delft_5.city.json")
    bpy.ops.cgml3.browse_gml_file(filepath=os.path.abspath(repo))
    while bm.is_running():
        time.sleep(0.02)
    session, before = bg.active_session(bpy.context), counts()
    bpy.ops.cgml3.browse_select(action='SET', indices="0,1,2")
    bpy.ops.cgml3.browse_load()
    loaded = counts()
    check("Load", len(session.loaded) == 3 and all(n > b for n, b in zip(loaded, before)), f"{before} -> {loaded}")
    shared = next(m for o in bg._feature_objects(session)[0].children_recursive if o.type == 'MESH'
                  for m in o.data.materials if m is not None)
    name = shared.name
    add("user's own").data.materials.append(shared)
    bpy.ops.cgml3.browse_unload(all=True)
    check("Unload All removes objects, meshes and materials", counts() == [before[0] + 1, before[1] + 1, before[2] + 1]
          and not session.loaded, f"{before} -> {counts()}")
    check("a material another object uses stays", bpy.data.materials.get(name) is not None)


def main():
    ui_dump.enable()
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj)
    wm = bpy.context.window_manager
    cc, registry, fc = mod("ops.commit_citydb"), mod("shared.authoring_core.blender.registry"), mod("shared.finding_catalog")
    incidents = os.path.join(tempfile.mkdtemp(), "geometry_incidents.jsonl")
    os.environ[fc.INCIDENTS_ENV] = incidents

    def tab(name):
        bpy.context.view_layer.update()  # Blender evaluates the scene before it draws (undo replaces the view layer)
        wm.cgml_panel_tab = name
        with bpy.context.temp_override(**ui_dump.area('PROPERTIES', 'WINDOW')):
            return "\n".join(ui_dump.right_panel())

    def says(label, name, *texts):
        text = tab(name)
        check(label, all(t in text for t in texts), "" if all(t in text for t in texts) else f"{texts} not in\n{text}")

    a, b = building("A"), building("B")
    part = add("A part", a, cgml3_feature="BuildingPart", gml_id="A_part")
    add("A part wall", part, cgml3_feature="WallSurface", gml_id="A_part_wall")
    bfs = mod("shared.object_helpers").breadth_first_descendants
    check("descendants: same objects, same order as Object.children", list(bfs(a)) == naive(a) and len(naive(a)) == 4)
    stop = lambda o: o["cgml3_feature"] != "BuildingPart"  # noqa: E731
    check("descendants: should_descend", list(bfs(a, stop)) == naive(a, stop) and len(naive(a, stop)) == 3)

    bpy.ops.object.select_all(action='DESELECT')
    says("two buildings", "SAVE", "2 city objects", "whole scene: 2 buildings")
    ui_dump.pick(a)
    says("one selected", "SAVE", "Writes the 1 selected building (of 2)")
    says("its card", "EDIT", "Building: A", "1 part", "2 walls · 1 roof", "LoD2")
    ui_dump.pick(b)
    says("select another building", "EDIT", "Building: B", "1 wall · 1 roof")
    add("B part", b, cgml3_feature="BuildingPart", gml_id="B_part")
    says("add a building part", "EDIT", "1 part")
    c = building("C")
    says("add a building", "SAVE", "3 city objects", "(of 3)")
    for o in [*c.children, c]:
        bpy.data.objects.remove(o)
    says("delete it", "SAVE", "2 city objects", "(of 2)")

    bpy.ops.ed.undo_push(message="two buildings")
    building("D")
    bpy.ops.ed.undo_push(message="three buildings")
    says("before undo", "SAVE", "3 city objects")
    bpy.ops.ed.undo()
    says("undo", "SAVE", "2 city objects", "(of 2)")
    bpy.ops.ed.redo()
    says("redo", "SAVE", "3 city objects", "(of 3)")
    registry.REGISTRY.rebuild()
    bpy.ops.ed.undo()
    check("undo leaves the id index stale, not rebuilt", registry.REGISTRY.dirty)
    a = registry.REGISTRY.get("A")
    check("the index is rebuilt on first use", a is not None and a.name == "A" and not registry.REGISTRY.dirty)

    # the comparison with the database: one scan per change
    scans, scan = [], cc.scan
    cc.update_citydb._scene_key = lambda _context: "city model"
    cc.scan = lambda context: (scans.append(1), scan(context))[1]
    cc.track(bpy.context.scene, "city model", add={"A": 1, "gone": 2})
    a[cc.FINGERPRINT_PROP] = cc.fingerprint(a)

    def kinds():
        bpy.context.view_layer.update()
        return {c.objectid: c.kind for c in cc.scan_cached(bpy.context)[1]}
    first = kinds()
    check("scan", first == {"A": "synced", "B": "new", "gone": "deleted"}, str(first))
    n = len(scans)
    check("an idle redraw does not scan again", kinds() == first and len(scans) == n)
    ui_dump.pick(a)
    kinds()
    wm.cgml_attr_storeys = 7  # the attribute card writes a custom property: no depsgraph update
    check("an attribute from the card", kinds()["A"] == "changed", str(kinds()))
    cc.track(bpy.context.scene, "city model", remove=["gone"])
    check("Keep in Database", "gone" not in kinds())
    for o in a.children_recursive:
        if o.type == 'MESH':
            bpy.data.objects.remove(o)
    a.data.clear_geometry()
    check("a building without surfaces is a deleted one", kinds()["A"] == "deleted", str(kinds()))

    # a property written by a script sends nothing: the value ends by itself
    registry.scene_fact(bpy.context, "test", lambda: 1)
    check("kept", registry.scene_fact(bpy.context, "test", lambda: 2) == 1)
    time.sleep(0.6)
    check("ends after 0.5 s", registry.scene_fact(bpy.context, "test", lambda: 3) == 3)
    moving = SimpleNamespace(scene=bpy.context.scene, window_manager=wm, window=SimpleNamespace(
        modal_operators=[SimpleNamespace(bl_idname="TRANSFORM_OT_translate")]))
    registry.REGISTRY.mark_dirty()
    check("kept while Blender's own move runs", registry.scene_fact(moving, "test", lambda: 4) == 3)
    check("computed when it ends", registry.scene_fact(bpy.context, "test", lambda: 5) == 5)

    # the review file: read once per change, and only on the Check tab
    reads, queue = [], fc.review_queue
    fc.review_queue = lambda *args: (reads.append(1), queue(*args))[1]
    review = mod("ui.workflow_panels").CGML3_PT_RepairReview
    tab("CHECK")
    check("no review file, no panel", not review.poll(bpy.context))
    fc.review_event("INC-1", "NEEDS_HUMAN_REVIEW", "agent", building_id="B", repair="GE_S_NOT_CLOSED")
    n = len(reads)
    for other in ("OPEN", "EDIT", "SAVE"):
        tab(other)
    check("not read on another tab", len(reads) == n and not review.poll(bpy.context))
    says("a repair waits", "CHECK", "1 repair(s) wait for your decision")
    tab("CHECK")
    check("one read for the panel, its poll and History", len(reads) == n + 1, str(len(reads) - n))
    fc.review_event("INC-1", "HUMAN_APPROVED", "me")
    says("decided", "CHECK", "Nothing in this scene waits for your review")

    many_selected(wm, registry)
    unload_all()

    print("[ALL PASS]" if not FAILURES else f"[FAIL] {len(FAILURES)}: {FAILURES}")
    sys.exit(bool(FAILURES))


main()
