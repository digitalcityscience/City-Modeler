# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
"""Repair All, Fix on a finding and Fix Planarity as background jobs: the same scene as a script gets, Esc keeps the
finished buildings whole and one undo removes them, only a person's OK starts a Fix. A check of one building keeps
the list of the others. Join in a full scene. Prints GAP
and FELT lines at 300 buildings."""
import collections
import json
import os
import sys
import tempfile
import time

import bpy

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..")]
from harness import addon, check, key, main, view  # noqa: E402
import scene_dump  # noqa: E402

bj = addon("common.background_job")
val = addon("ops.validation")
api = addon("shared.agent_api")
finding_catalog = addon("shared.finding_catalog")
surface_shader = addon("shared.materials_common").surface_shader
get_surface_color = addon("modeltyper.citygml").get_surface_color
S_GML = os.path.join(os.environ["CITY_MODELER_PERF_DATA"], "S.gml")
GAP_LIMIT = float(os.environ.get("CITY_MODELER_GAP_LIMIT", 0.25))
NOTES = []
BEATS = []   # when a timer of its own ran: a gap is a step and the redraw after it, what the user feels


def beat():
    BEATS.append(time.perf_counter())
    return 0.01


def opened():
    with view():
        bpy.ops.wm.read_homefile()   # nothing of the run before: the scenes are compared
    yield 0.3
    with view():
        bpy.ops.object.select_all(action='SELECT')
        bpy.ops.object.delete()
        bpy.ops.cgml3.import_gml_file(filepath=S_GML, load_mode='ALL')
        break_some()
        bpy.ops.object.select_all(action='DESELECT')
        bpy.ops.ed.undo_push(message="broken on purpose")
    yield 0.3


def break_some():
    """Every 15th building: without its roof, without a wall, with a wall inside out, with one bent out of the shell."""
    kids = collections.defaultdict(list)
    for o in bpy.data.objects:
        kids[o.parent].append(o)
    roots = sorted((o for o in kids[None] if o.get("cgml3_feature") == "Building"), key=lambda o: o["gml_id"])
    for n, root in enumerate(roots[::15]):
        parts = sorted(kids[root], key=lambda o: o["gml_id"])
        walls = [o for o in parts if o["cgml3_feature"] == "WallSurface"]
        if n % 4 == 0:
            for o in [o for o in parts if o["cgml3_feature"] == "RoofSurface"]:
                bpy.data.objects.remove(o)
        elif n % 4 == 1:
            bpy.data.objects.remove(walls[0])
        elif n % 4 == 2:
            walls[0].data.flip_normals()
        else:
            wall = next(o for o in walls if len(o.data.vertices) >= 4)
            wall.data.vertices[0].co += wall.data.polygons[0].normal * 0.3


def dump():
    d = scene_dump.dump()
    for k in ("cgml_last_validation", "cgml_last_export"):
        d["scene"].pop(k, None)
    return json.dumps(d, sort_keys=True, default=str)


def shapes():
    """``{building id: its surfaces and the corners of their faces, in order}``."""
    out = {}
    for o in bpy.data.objects:
        if o.parent is not None and o.type == 'MESH':
            corners = [tuple(round(c, 5) for c in v.co) for v in o.data.vertices]
            out.setdefault(o.parent["gml_id"], []).append(
                (o.get("cgml3_feature"), [[corners[i] for i in p.vertices] for p in o.data.polygons]))
    return {g: sorted(rows, key=repr) for g, rows in out.items()}


def press(idname, confirmed=False, **kw):
    """The button; ``confirmed``: with the OK of its dialog, which only a person can give."""
    cat, name = idname.split(".")
    op = getattr(getattr(bpy.ops, cat), name)
    rna = getattr(bpy.types, op.idname())
    invoke, asked = rna.invoke, val._confirmed_by_person
    rna.invoke = lambda self, context, event: self.execute(context)
    if confirmed:
        val._confirmed_by_person = lambda _op: True
    try:
        with view():
            op('INVOKE_DEFAULT', True, **kw)   # with its undo step, as a click
    finally:
        rna.invoke, val._confirmed_by_person = invoke, asked
    return bj.running()


def wait(jobs, seen=None):
    end = time.perf_counter() + 400
    while bj.running() is not None:
        assert time.perf_counter() < end, bj.status_text()
        job = bj.running()
        if job not in jobs:
            jobs.append(job)
        if seen is not None:
            seen.add(job.progress.done)
        yield 0.02
    yield 0.1


def felt(name, since, rebuilds):
    """``rebuilds``: how often Blender may rebuild its dependency graph, 0.3-0.5 s each at 4,200 objects."""
    ticks = [since, *(t for t in BEATS if t > since)]
    gaps = sorted((b - a for a, b in zip(ticks, ticks[1:])), reverse=True)
    print(f"FELT {name}: longest {gaps[0] * 1000:.0f} ms, then {[round(g * 1000) for g in gaps[1:5]]}, "
          f"{sum(g > 0.15 for g in gaps)} over 150 ms", flush=True)
    check(f"{name}: what the user feels", gaps[0] < 4 * GAP_LIMIT
          and all(g < 1.5 * GAP_LIMIT for g in gaps[rebuilds:]), gaps[:5])


def report(name, script_s, jobs, limit=GAP_LIMIT, last=None):
    """``last``: how long one step that cannot be cancelled may take."""
    for job in jobs:
        st = job.stats
        print(f"GAP {name} [{job.title}]: script {script_s:.2f} s, background {st['seconds']:.2f} s, longest gap "
              f"{st['max_gap_s'] * 1000:.0f} ms, longest step {st['max_tick_s'] * 1000:.0f} ms, last step "
              f"{st['max_last_s'] * 1000:.0f} ms", flush=True)
        check(f"{name}: the window redraws between the steps", st["max_gap_s"] < limit, round(st["max_gap_s"], 3))
        check("... and no step holds it for long", st["max_tick_s"] < 1.5 * GAP_LIMIT
              and st["max_last_s"] < (last or 1e9), (st["max_tick_s"], st["max_last_s"]))


def undo():
    with view():
        bpy.ops.ed.undo()


def repair_all():
    yield from opened()
    before = shapes()
    t = time.perf_counter()
    with view():
        bpy.ops.cgml.repair_all()
    script_s = time.perf_counter() - t
    want, repaired = dump(), shapes()
    left = len(val.last_rows(bpy.context.scene))
    changed = [g for g in before if before[g] != repaired.get(g)]
    check("Repair All as a script repairs", len(changed) == 20, len(changed))
    own = [m.name for o in bpy.data.objects if o.type == 'MESH' for m in o.data.materials
           if surface_shader(m).type != 'GROUP']
    check("... every surface shares the plain shader", not own, (len(own), own[:3]))
    closures = {(m.name.split("_")[0], tuple(round(c, 2) for c in surface_shader(m).inputs["Base Color"].default_value))
                for o in bpy.data.objects if o.get("cgml3_feature") == "ClosureSurface" for m in o.data.materials}
    want_colour = tuple(round(c, 2) for c in get_surface_color("ClosureSurface"))
    check("... closures have the name and colour of their class", closures == {("ClosureSurface", want_colour)}, closures)
    yield from opened()
    NOTES.clear()
    jobs, seen, t = [], set(), time.perf_counter()
    press("cgml.repair_all")
    yield from wait(jobs, seen)
    check("Repair All in the background: done, then checked again", [j.state for j in jobs] == ["done", "done"]
          and jobs[-1].title == "Checking geometry", [(j.title, j.state) for j in jobs])
    check("... the same scene as the script", dump() == want)
    check("... and the same findings", len(val.last_rows(bpy.context.scene)) == left, left)
    check("... progress advances", len(seen) > 50, len(seen))
    check("... said once, with what the check found", len(NOTES) == 1 and "fixed" in NOTES[0][1]
          and "checked again" in NOTES[0][1], NOTES)
    report("Repair All", script_s, jobs, last=4 * GAP_LIMIT)
    felt("Repair All", t, 1)
    undo()
    yield 0.2
    check("... one undo removes all repairs", shapes() == before)

    yield from opened()
    NOTES.clear()
    jobs = []
    press("cgml.repair_all")
    while bj.running() is not None and not (bj.running().progress.text.startswith("checked") and bj.running().changed
                                            and bj.running().progress.done >= 25):
        yield 0.02
    yield from key('ESC')
    yield from wait(jobs)
    now = shapes()
    new = [g for g in before if now.get(g) != before[g]]
    check("Esc: stopped with finished buildings, said how many", 0 < len(new) < 20 and len(NOTES) == 1
          and "of 300 buildings checked" in NOTES[0][1], (len(new), NOTES))
    check("... each of them is repaired to the end", all(now[g] == repaired[g] for g in new))
    undo()
    yield 0.2
    check("... one undo removes them", shapes() == before)


def fix_finding():
    yield from opened()
    with view():
        bpy.ops.cgml.check_geometry()
    rows = val.last_rows(bpy.context.scene)
    index = next(i for i, r in enumerate(rows) if r["code"] == "GE_S_NOT_CLOSED")
    before, gid = shapes(), rows[index]["building"]
    with view():
        try:
            bpy.ops.cgml.fix_finding(index=index)
        except RuntimeError as exc:
            print("refused:", exc)
    check("Fix: a script is refused", shapes() == before and bj.running() is None)
    NOTES.clear()
    jobs, t = [], time.perf_counter()
    press("cgml.fix_finding", confirmed=True, index=index)
    yield from wait(jobs)
    now = shapes()
    check("Fix: only that building", [g for g in before if now.get(g) != before[g]] == [gid], NOTES)
    check("... and the list no longer has it", [j.state for j in jobs] == ["done", "done"] and not any(
        r["building"] == gid for r in val.last_rows(bpy.context.scene)), [(j.title, j.state) for j in jobs])
    # Blender rebuilds its dependency graph twice (0.4 s each at 4,200 objects): after the repair, after the snapshot
    report("Fix", time.perf_counter() - t, jobs, limit=4 * GAP_LIMIT, last=4 * GAP_LIMIT)
    felt("Fix", t, 2)
    queue = [i for i in finding_catalog.review_queue() if i["building_id"] == gid]
    check("Fix: recorded as approved by a person, not as a draft that waits", [i["state"] for i in queue]
          == ["HUMAN_APPROVED"] and not finding_catalog.review_todo(queue, {gid})[0], queue)
    fixed, attempt = val.last_rows(bpy.context.scene), queue[0]["attempt_id"]
    undo()
    yield 0.2
    check("... one undo takes it back", shapes() == before)
    check("... also its mark, so the history does not call it kept",
          attempt not in bpy.context.scene.get(api.FIXED_KEY, "") and queue[0]["undoable"])
    with view():
        bpy.ops.ed.redo()
    yield 0.2
    text, found = val.verdict(bpy.context.scene)[0], val.last_rows(bpy.context.scene)
    check("Fix, undo, redo: the list of all buildings as after the Fix", shapes() == now and found == fixed
          and text.startswith("300 buildings checked") and attempt in bpy.context.scene.get(api.FIXED_KEY, ""),
          (text, len(found or ()), len(fixed)))
    undo()
    yield 0.2
    code = val.FIXES["GE_S_NOT_CLOSED"]
    steps = api.targeted_repair_steps(gid, code, "", approval=api._grant_approval(gid, code, "test"))
    next(steps)
    next(steps)
    check("Fix: closed after the repair, before the check ...", shapes() != before)
    steps.close()
    check("... puts the building back", shapes() == before)


def some_buildings():
    """A check of one building renews its rows in the list of all; an attempt that changed nothing asks for no review."""
    yield from opened()
    scene = bpy.context.scene
    with view():
        bpy.ops.cgml.check_geometry()
    rows, said = val.last_rows(scene), val.verdict(scene)[0]
    bad = {r["building"] for r in rows}
    clean, other = sorted(o for o in shapes() if o not in bad)[:2]
    api.validate([clean])
    check("Check of one clean building: the list of all stays", (val.last_rows(scene), val.verdict(scene)[0])
          == (rows, said) and said.startswith("300 buildings checked"), (val.verdict(scene)[0], said))
    api.autonomous_repair_building(clean, tempfile.mkdtemp())
    check("... also after an agent looked at it", (val.last_rows(scene), val.verdict(scene)[0]) == (rows, said),
          val.verdict(scene)[0])
    wall = next(o for o in bpy.data.objects if o.get("cgml3_feature") == "WallSurface" and o.parent["gml_id"] == other)
    wall.data.vertices[0].co += wall.data.polygons[0].normal * 0.3
    wall.data.update()
    yield 0.2
    api.validate([clean])
    check("An edit of another building: the list is out of date, whatever else is checked",
          "changed since the check" in val.verdict(scene)[0], val.verdict(scene)[0])
    api.validate([other])
    now = val.last_rows(scene)
    check("... until that one is checked", val.verdict(scene)[0].startswith("300 buildings checked")
          and [r for r in now if r["building"] != other] == rows and len(now) > len(rows), val.verdict(scene)[0])

    untouched, start = 0, shapes()
    for gid in sorted({r["building"] for r in rows if r["code"] == "GE_R_SELF_INTERSECTION"})[:3]:
        api.autonomous_repair_building(gid, tempfile.mkdtemp())
        untouched += shapes()[gid] == start[gid]
        waits = finding_catalog.review_todo(finding_catalog.review_queue(gid), {gid})[0]
        check("An agent's attempt that changed nothing does not wait for a review", bool(waits)
              == (shapes()[gid] != start[gid]) and finding_catalog.review_queue(gid), [w["item"]["note"] for w in waits])
    check("... (some changed nothing)", untouched)


def planarity():
    yield from opened()
    before = shapes()
    with view():
        bpy.ops.cgml.fix_planarity()
    want = shapes()
    yield from opened()
    jobs, t = [], time.perf_counter()
    press("cgml.fix_planarity")
    yield from wait(jobs)
    check("Fix Planarity: the same corners as a script", shapes() == want != before, [(j.title, j.state) for j in jobs])
    report("Fix Planarity", time.perf_counter() - t, jobs, last=2 * GAP_LIMIT)
    felt("Fix Planarity", t, 0)
    undo()
    yield 0.2
    check("... one undo takes it back", shapes() == before)


def join():
    yield from opened()
    before = shapes()
    wall = max((o for o in bpy.data.objects if o.get("cgml3_feature") == "WallSurface"),
               key=lambda o: o.data.polygons[0].area)
    face = wall.data.polygons[0]
    at, along = wall.matrix_world @ face.center, face.normal.cross((0, 0, 1)).normalized()
    parts = []
    for i in range(3):
        with view():
            bpy.ops.mesh.primitive_cube_add(size=1, location=at + (i - 1) * 1.5 * along)
        parts.append(bpy.context.view_layer.objects.active)
    with view():
        for o in parts:
            o.select_set(True)
        bpy.ops.cgml.check_geometry()   # the selection has no building: all of them
        bpy.ops.ed.undo_push(message="parts")
    rows = val.last_rows(bpy.context.scene)
    yield 0.5
    n, t = len(bpy.data.objects), time.perf_counter()
    jobs = []
    press("cgml3.join_object_parts", join_mode='INSTALLATION')
    yield from wait(jobs)
    now = shapes()
    new, gid = val.last_rows(bpy.context.scene), wall.parent["gml_id"]
    mine = sum(r["building"] == gid for r in new)
    check("Join: says that the building has findings now", mine and NOTES[-1][1]
          == f"Joined 3 objects. The building now has {mine} finding{'s' * (mine != 1)}: see Check."
          and [r for r in new if r["building"] != gid] == [r for r in rows if r["building"] != gid]
          and val.verdict(bpy.context.scene)[0].startswith("300 buildings checked"),
          (NOTES[-1:], val.verdict(bpy.context.scene)[0]))
    check("Join: three parts in one wall, nothing else", len(bpy.data.objects) == n - 3 and len(bpy.data.scenes) == 1
          and [g for g in before if now.get(g) != before[g]] == [wall.parent["gml_id"]]
          and bpy.context.selected_objects == [wall], (n, len(bpy.data.objects)))
    felt("Join", t, 1)   # one rebuild, not five per part
    with view():
        bpy.ops.ed.undo()
    yield 0.2
    check("... one undo takes it back", shapes() == before and len(bpy.data.objects) == n)


def test():
    bpy.app.timers.register(beat, persistent=True)
    bj.notify = lambda level, text: NOTES.append((level, text))
    for part in (repair_all, fix_finding, some_buildings, planarity, join):
        print(f"--- {part.__name__}", flush=True)
        yield from part()


main(test)
