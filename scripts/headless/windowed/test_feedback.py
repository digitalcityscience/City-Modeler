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

import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import addon, check, key, main, view, windows  # noqa: E402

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
    """Check Geometry, ``edit()`` while the user may work: a verdict only when nothing changed."""
    yield from reset()
    press("cgml.check_geometry")
    yield from until(lambda job: job.free)
    yield 0.3
    edit()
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
    for part in (outdated, after_a_repair, swallowed, next_key, targets, undo_in_open, other_scene):
        print(f"--- {part.__name__}", flush=True)
        yield from part()


main(test)
