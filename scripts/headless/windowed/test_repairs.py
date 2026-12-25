# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
"""Repair All, Fix on a finding and Fix Planarity as background jobs: the same scene as a script gets, Esc keeps the
finished buildings whole and one undo removes them, only a person's OK starts a Fix. Prints GAP lines at 300 buildings."""
import collections
import json
import os
import sys
import time

import bpy

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..")]
from harness import addon, check, key, main, view  # noqa: E402
import scene_dump  # noqa: E402

bj = addon("common.background_job")
val = addon("ops.validation")
api = addon("shared.agent_api")
surface_shader = addon("shared.materials_common").surface_shader
S_GML = os.path.join(os.environ["CITY_MODELER_PERF_DATA"], "S.gml")
GAP_LIMIT = float(os.environ.get("CITY_MODELER_GAP_LIMIT", 0.25))
NOTES = []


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
    """Every 30th building without its roof, the next with a wall bent out of the shell."""
    kids = collections.defaultdict(list)
    for o in bpy.data.objects:
        kids[o.parent].append(o)
    roots = sorted((o for o in kids[None] if o.get("cgml3_feature") == "Building"), key=lambda o: o["gml_id"])
    for i, root in enumerate(roots):
        parts = sorted(kids[root], key=lambda o: o["gml_id"])
        if i % 30 == 0:
            bpy.data.objects.remove(next(o for o in parts if o["cgml3_feature"] == "RoofSurface"))
        elif i % 30 == 1:
            wall = next(o for o in parts if o["cgml3_feature"] == "WallSurface" and len(o.data.vertices) >= 4)
            wall.data.vertices[0].co += wall.data.polygons[0].normal * 0.3


def dump():
    d = scene_dump.dump()
    for k in ("cgml_last_validation", "cgml_last_export"):
        d["scene"].pop(k, None)
    return json.dumps(d, sort_keys=True, default=str)


def shapes():
    """``{building id: its surfaces and their corners}``."""
    out = {}
    for o in bpy.data.objects:
        if o.parent is not None and o.type == 'MESH':
            out.setdefault(o.parent["gml_id"], []).append(
                (o.get("cgml3_feature"), [tuple(round(c, 5) for c in v.co) for v in o.data.vertices]))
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
            op('INVOKE_DEFAULT', **kw)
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
    kinds = {surface_shader(m).type for o in bpy.data.objects if o.get("cgml3_feature") == "ClosureSurface"
             for m in o.data.materials}
    check("... its new surfaces share the plain shader", kinds == {'GROUP'}, kinds)
    yield from opened()
    NOTES.clear()
    jobs, seen = [], set()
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
    undo()
    yield 0.2
    check("... one undo takes it back", shapes() == before)
    code = val.FIXES["GE_S_NOT_CLOSED"]
    steps = api.targeted_repair_steps(gid, code, "", approval=api._grant_approval(gid, code, "test"))
    next(steps)
    next(steps)
    check("Fix: closed after the repair, before the check ...", shapes() != before)
    steps.close()
    check("... puts the building back", shapes() == before)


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
    undo()
    yield 0.2
    check("... one undo takes it back", shapes() == before)


def test():
    bj.notify = lambda level, text: NOTES.append((level, text))
    for part in (repair_all, fix_finding, planarity):
        print(f"--- {part.__name__}", flush=True)
        yield from part()


main(test)
