# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
"""What a job says when the user, or a script, gets in its way: edits and Ctrl+Z while a check runs, Esc between a repair
and its check, swallowed keys, a target that cannot be written, an undo in the middle of Open, another scene shown."""
import glob
import os
import stat
import sys
import tempfile
import time

import bmesh
import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import addon, check, event, key, main, view, windows  # noqa: E402

bj, val, api = addon("common.background_job"), addon("ops.validation"), addon("shared.agent_api")
gc_ = addon("shared.geometry_checks")
S_GML = os.path.join(os.environ["CITY_MODELER_PERF_DATA"], "S.gml")
OUT = tempfile.mkdtemp(prefix="cgml_fb_")
BASE = os.path.join(OUT, "base.blend")
NOTES = []


def press(idname, **kw):
    """The button as if its dialog had just been confirmed."""
    cat, name = idname.split(".")
    op = getattr(getattr(bpy.ops, cat), name)
    rna = getattr(bpy.types, op.idname())
    own = rna.__dict__.get("invoke")
    if own:
        rna.invoke = lambda self, context, event: self.execute(context)
    try:
        with view():
            op('INVOKE_DEFAULT', **kw)
    finally:
        if own:
            rna.invoke = own
    return bj.running()


def until(cond):
    end = time.perf_counter() + 180
    while bj.running() is not None and not cond(bj.running()):
        assert time.perf_counter() < end, f"stuck: {bj.status_text()}"
        yield 0.01


def wait():
    yield from until(lambda job: False)
    yield 0.2


def reset():
    with view():
        bpy.ops.wm.open_mainfile(filepath=BASE)
    yield 0.3
    with view():
        bpy.ops.ed.undo_push(message="base")
    NOTES.clear()
    yield 0.3


def folders():
    return [p for name in ("cgml_validate_*", "cgml_job_*") for p in glob.glob(os.path.join(tempfile.gettempdir(), name))]


def roofs():
    return [o for o in bpy.data.objects if o.get("cgml3_feature") == "RoofSurface"]


def in_the_wait(label, edit, stale):
    """Check Geometry, ``edit()`` (a function or the steps of one) while the user may work: a verdict only when nothing
    changed."""
    yield from reset()
    press("cgml.check_geometry")
    yield from until(lambda job: job.free)
    yield 0.3
    yield from edit() or ()
    check(f"{label}: made in the wait", bj.running() is not None and bj.running().free)
    yield from wait()
    text, icon = val.verdict(bpy.context.scene)
    said = len(NOTES) == 1 and (NOTES[0] == ('WARNING', api.STALE)) == stale
    check(f"{label}: {'an outdated result is called that' if stale else 'the result stands'}",
          said and ("run Check Geometry again" in text and icon == 'INFO') == stale, (NOTES, text, icon))


def outdated():
    def delete_roof():
        with bpy.context.temp_override(window=windows()[0]):
            bpy.data.objects.remove(roofs()[5])

    def move():
        roofs()[5].location.x += 3

    def delete_broken():
        root = next(o for o in bpy.data.objects if o.get("gml_id") == broken)
        bpy.data.batch_remove([root, *root.children_recursive])

    def select():
        roofs()[5].select_set(True)
        bpy.context.view_layer.objects.active = roofs()[5]
    yield from reset()
    with view():
        bpy.ops.cgml.check_geometry()
    broken = val.last_rows(bpy.context.scene)[0]["building"]
    yield from in_the_wait("a deleted roof", delete_roof, True)
    yield from in_the_wait("a moved roof", move, True)
    yield from in_the_wait("a deleted building", delete_broken, True)
    check("... is not listed", broken not in {r["building"] for r in val.last_rows(bpy.context.scene)})
    yield from in_the_wait("a selection", select, False)

    def grab(*keys):
        select()
        yield 0.1
        for k in ("G", *keys):
            yield from key(k)

    def tab(move=False, out=True):
        select()
        yield 0.1
        yield from key('TAB')
        check("... in Edit Mode", bpy.context.mode == 'EDIT_MESH')
        if move:
            mesh = bmesh.from_edit_mesh(roofs()[5].data)
            mesh.verts.ensure_lookup_table()
            mesh.verts[0].co.z += 1
            bmesh.update_edit_mesh(roofs()[5].data)
            yield 0.1
        if out:
            yield from key('TAB')
    yield from in_the_wait("G, Esc", lambda: grab('ESC'), False)
    yield from in_the_wait("G, X, Enter without a movement", lambda: grab('X', 'RET'), False)

    def drag():
        select()
        yield 0.1
        x = roofs()[5].location.x
        yield from key('G')
        for i in range(1, 5):
            event('MOUSEMOVE', 'NOTHING', dx=40 * i)
            yield 0.05
        event('LEFTMOUSE', 'PRESS', dx=160)
        event('LEFTMOUSE', 'RELEASE', dx=160)
        yield 0.1
        check("... moved", roofs()[5].location.x != x)
    yield from in_the_wait("G and a click elsewhere", drag, True)
    yield from in_the_wait("Tab in and out", tab, False)
    yield from in_the_wait("Tab in", lambda: tab(out=False), False)
    yield from in_the_wait("a moved corner, still in Edit Mode", lambda: tab(move=True, out=False), True)
    yield from in_the_wait("a moved corner", lambda: tab(move=True), True)

    # from Edit Mode, which comes back when the wait begins
    yield from reset()
    with view():
        bpy.context.view_layer.objects.active = roofs()[5]
        roofs()[5].select_set(True)
        bpy.ops.object.mode_set(mode='EDIT')
    yield 0.3
    press("cgml.check_geometry")
    yield from wait()
    check("from Edit Mode: the result stands", bpy.context.mode == 'EDIT_MESH' and NOTES[0][1] != api.STALE, NOTES)


def after_a_repair():
    yield from reset()
    n = len(bpy.data.objects)
    press("cgml.repair_all")
    yield from until(lambda job: job.title == "Checking geometry" and job.free)
    repaired = len(bpy.data.objects)
    yield from key('Z', ctrl=True)
    yield from wait()
    text, icon = val.verdict(bpy.context.scene)
    check("Ctrl+Z on the repair while it is checked again", repaired > n == len(bpy.data.objects)
          and NOTES == [('WARNING', api.STALE)] and icon == 'INFO', (n, repaired, len(bpy.data.objects), NOTES, text))

    yield from reset()
    before = set(folders())
    press("cgml.repair_all")
    yield from until(lambda job: job.title == "Checking geometry")
    bj.cancel_current()
    yield from wait()
    check("Esc between the repair and its check: no folder left", NOTES[-1][1].endswith("not checked again")
          and set(folders()) <= before, (NOTES, set(folders()) - before))


def after_a_check():
    """The verdict lasts as long as the scene is what was checked; a redraw does not read the scene."""
    def states():
        with bpy.context.temp_override(window=windows()[0]):
            return val.verdict(bpy.context.scene), val.save_verdict(bpy.context)

    def says(label, valid):
        (text, icon), (save, save_icon) = states()
        check(label, valid == (icon != 'INFO') == (save_icon != 'INFO') and valid != ("run Check Geometry again" in text)
              and valid != (save == "changed since the check"), (text, save))
    yield from reset()
    bpy.context.window_manager.cgml_panel_tab = 'CHECK'
    press("cgml.repair_all")
    yield from wait()
    says("repaired and checked again: a verdict", True)
    with view():
        bpy.ops.ed.undo_push(message="checked")
    calls, real = [], bj._object_print
    bj._object_print = lambda o: calls.append(o.name) or real(o)
    try:
        for _ in range(5):
            bj.tag_redraw_all()
            yield 0.2
        check("a redraw reads no object", not calls, len(calls))
        with view():
            roofs()[5].location.x += 3
            bpy.ops.ed.undo_push(message="moved")
        yield 0.7
        says("an edit after the check", False)
        check("... only edited objects are read", 0 < len(calls) < 20, len(calls))
    finally:
        bj._object_print = real
    yield from key('Z', ctrl=True)
    yield 0.7
    says("Ctrl+Z: checked again", True)
    with bpy.context.temp_override(window=windows()[0]):
        bpy.data.objects.remove(roofs()[5])
    yield 0.7
    says("a deleted roof after the check", False)
    for label, valid in (("a changed scene, reopened", False), ("the checked scene, reopened", True)):
        if valid:
            press("cgml.check_geometry")
            yield from wait()
        path = os.path.join(OUT, "again.blend")
        with view():
            bpy.ops.wm.save_as_mainfile(filepath=path)
            bpy.ops.wm.open_mainfile(filepath=path)
        yield 0.7
        says(label, valid)
    t = time.perf_counter()
    bj._prints.clear()
    bj.scene_print(bpy.context.scene)
    print(f"GAP reading {len(bpy.data.objects)} objects: {(time.perf_counter() - t) * 1000:.0f} ms", flush=True)
    # what the add-on does without changing the city model
    with view():
        bpy.ops.cgml3.export_gml_file(filepath=os.path.join(OUT, "c.gml"))
        bpy.ops.object.select_all(action='SELECT')
        bpy.ops.object.camera_add()
    yield 0.7
    says("an export, a selection, a camera", True)


def swallowed():
    yield from reset()
    title = press("cgml3.export_gml_file", filepath=os.path.join(OUT, "a.gml")).title
    yield from until(lambda job: job.progress.done > 20)
    yield from key('LEFT_SHIFT')
    check("a modifier alone says nothing", "wait for it" not in bj.status_text(), bj.status_text())
    yield from key('DEL')
    check("a swallowed key is answered", bj.status_text() == f"{title} is running: wait for it or press Esc",
          bj.status_text())
    yield 2.1
    check("... for two seconds", bj.running() is None or "wait for it" not in bj.status_text(), bj.status_text())
    yield from wait()


def next_key():
    """The real result line: no popup takes the key after a job."""
    yield from reset()
    notify, bj.notify = bj.notify, REAL_NOTIFY
    try:
        with view():
            roofs()[5].location.x += 3
            bpy.ops.ed.undo_push(message="moved")
        press("cgml3.export_gml_file", filepath=os.path.join(OUT, "b.gml"))
        yield from wait()
        yield from key('Z', ctrl=True)
        yield 0.2
        check("the key after a job arrives", roofs()[5].location.x == 0, tuple(roofs()[5].location))
    finally:
        bj.notify = notify


def targets():
    yield from reset()
    deep = os.path.join(OUT, *["k" * 50] * 3)
    os.makedirs(deep)
    path = os.path.join(deep, "f" * (250 - len(deep) - 5) + ".gml")
    with open(path, "w", encoding="utf-8") as f:   # the user could save there
        f.write("old")
    press("cgml3.export_gml_file", filepath=path)
    yield from wait()
    check(f"a path of {len(path)} characters", os.path.getsize(path) > 1000, NOTES)
    path = os.path.join(OUT, "ro.gml")
    with open(path, "w", encoding="utf-8") as f:
        f.write("old")
    os.chmod(path, stat.S_IREAD)
    NOTES.clear()
    press("cgml3.export_gml_file", filepath=path)
    yield from wait()
    check("a read-only file: a plain sentence, untouched", len(NOTES) == 1 and open(path, encoding="utf-8").read() == "old"
          and "failed: Cannot write ro.gml: the file is read-only or open in another program." in NOTES[0][1], NOTES)
    os.chmod(path, stat.S_IWRITE)
    check("nothing beside the targets", not glob.glob(os.path.join(OUT, "**", "~*"), recursive=True))


def undo_in_open():
    with view():
        bpy.ops.wm.read_homefile()
    yield 0.3
    with view():
        bpy.ops.object.select_all(action='SELECT')
        bpy.ops.ed.undo_push(message="base")
        bpy.ops.object.location_clear()
        bpy.ops.ed.undo_push(message="more")
    NOTES.clear()
    before = len(bpy.data.objects), len(bpy.data.meshes), len(bpy.data.collections)
    with view():
        bpy.ops.cgml3.import_gml_file('INVOKE_DEFAULT', filepath=S_GML, load_mode='ALL')
    yield from until(lambda job: job.progress.done > 100)
    with view():
        bpy.ops.ed.undo()
    yield from wait()
    check("a script's undo during Open: rolled back, plain words", NOTES == [
        ('WARNING', "Cancelled: Opening S.gml. Nothing was changed.")], NOTES)
    after = len(bpy.data.objects), len(bpy.data.meshes), len(bpy.data.collections)
    check("... nothing of the file is left", before == after, (before, after))
    cut = os.path.join(OUT, "cut.gml")
    with open(S_GML, "rb") as src, open(cut, "wb") as out:
        out.write(src.read(200_000))
    NOTES.clear()
    with view():
        bpy.ops.cgml3.import_gml_file('INVOKE_DEFAULT', filepath=cut, load_mode='ALL')
    yield from wait()
    after = len(bpy.data.objects), len(bpy.data.meshes), len(bpy.data.collections)
    check("a damaged file: a plain sentence, nothing left", before == after and len(NOTES) == 1
          and "Import failed: the file is damaged or incomplete (line " in NOTES[0][1], (NOTES, after))
    damaged = {cut: open(cut, "rb").read(), os.path.join(OUT, "cut.city.json"): b'{"type": "CityJSON",\n "version": "2.0"'}

    def left():
        world = bpy.context.scene.world
        return ([len(getattr(bpy.data, k)) for k in ("objects", "meshes", "collections", "materials", "node_groups", "worlds")],
                sorted(world.keys()) if world else None)
    for path, data in damaged.items():
        with open(path, "wb") as out:
            out.write(data)
        for op in ("cgml3.browse_gml_file", "cgml3.import_gml_file"):
            NOTES.clear()
            before = left()
            press(op, filepath=path)
            yield from wait()
            check(f"{op} {os.path.basename(path)}: the same sentence, nothing left", before == left() and len(NOTES) == 1
                  and " failed: the file is damaged or incomplete (line " in NOTES[0][1], (NOTES, before, left()))
    empty = os.path.join(OUT, "empty.gml")
    with open(empty, "w", encoding="utf-8") as out:
        out.write('<?xml version="1.0"?><CityModel xmlns="http://www.opengis.net/citygml/3.0"/>')
    NOTES.clear()
    press("cgml3.import_gml_file", filepath=empty)
    yield from wait()
    check("a file without buildings", [t for _l, t in NOTES] == ["No buildings, roads or city furniture found in empty.gml."], NOTES)


def other_scene():
    yield from reset()
    mine = bpy.context.scene
    press("cgml.check_geometry")
    yield from until(lambda job: job.free)
    other = bpy.data.scenes.new("Other")
    windows()[0].scene = other
    yield from wait()
    check("another scene shown: the check ends in its own", api.LAST_VALIDATION_KEY in mine
          and api.LAST_VALIDATION_KEY not in other and "failed" not in NOTES[-1][1], NOTES)
    windows()[0].scene = mine
    yield 0.2
    NOTES.clear()
    press("cgml.check_geometry")
    yield from until(lambda job: job.free)
    windows()[0].scene = other
    bpy.data.scenes.remove(mine)
    yield from wait()
    check("its scene removed: said so", "the scene was removed. Open the file again" in NOTES[-1][1], NOTES)


def test():
    global REAL_NOTIFY
    REAL_NOTIFY, bj.notify = bj.notify, lambda level, text: NOTES.append((level, text))
    real = gc_.check_file

    def slow(*args, **kw):
        time.sleep(1.5)
        return real(*args, **kw)
    gc_.check_file = slow
    with view():
        bpy.ops.object.select_all(action='SELECT')
        bpy.ops.object.delete()
        bpy.ops.cgml3.import_gml_file(filepath=S_GML, load_mode='ALL')
        bpy.data.batch_remove(roofs()[::40])
        bpy.ops.object.select_all(action='DESELECT')
        bpy.ops.wm.save_as_mainfile(filepath=BASE)
    for part in (outdated, after_a_repair, after_a_check, swallowed, next_key, targets, undo_in_open, other_scene):
        print(f"--- {part.__name__}", flush=True)
        yield from part()


main(test)
