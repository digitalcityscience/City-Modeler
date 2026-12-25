# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Author: Virtual City Systems
# Year: 2026
"""B60 (agent plan A5): Check Geometry and CityDoctor buttons.

Both check what an export writes (a temporary file): the selected objects' Buildings, else every
Building of the scene. Nothing in the scene changes. CityDoctor runs only when the user set up a
validator (Preferences); the button is greyed out otherwise."""
from __future__ import annotations

import json
import threading
import traceback
from contextlib import contextmanager
from functools import partial

import bpy
from bpy.types import Operator

from ..common import background_job, temp_folders
from ..common.builder_support.scene_build import held_build
from ..shared.authoring_core.blender.registry import scene_fact
from ..shared.export_scope import scope_ids, top_level_features
from ..shared.ring_opening_sync import building_ancestor

BUILDINGS = ("Building", "BuildingPart")


def _top_building(obj):
    root = building_ancestor(obj)
    while root is not None and root.parent is not None and building_ancestor(root.parent) is not None:
        root = building_ancestor(root.parent)  # a BuildingPart: its Building
    return root


def picked_ids(context):
    """gml:ids of the selected Buildings."""
    return scope_ids(context.selected_objects, BUILDINGS)


def work_ids(context):
    """gml:ids a check or repair works on: the selected Buildings, else every Building of the scene."""
    return picked_ids(context) or [g for g, t in top_level_features(context.scene).items() if t in BUILDINGS]


def ask_first(op, context, event, n, name, unsafe="", noun="building"):
    """The question before a repair: how many objects it works on. A script (EXEC) is not asked."""
    if not n:
        op.report({'WARNING'}, f"No {noun} to repair")
        return {'CANCELLED'}
    picked = picked_ids(context) if noun == "building" else context.selected_objects
    where = "The selection" if picked else f"Every {noun} in the scene: none is selected"
    return context.window_manager.invoke_confirm(
        op, event, title=f"{name} on {n} {noun}{'s' if n != 1 else ''}?", icon='WARNING' if unsafe else 'QUESTION',
        message=" ".join(filter(None, (unsafe, f"{where}. Undo with Ctrl+Z."))), confirm_text=name)


def last_checked(scene):
    """gml:ids in the last check, or None without one. Read it before a repair: a repair may store its own check."""
    from ..shared import agent_api
    doc = json.loads(scene.get(agent_api.LAST_VALIDATION_KEY) or "{}")
    return None if doc.get("left_out_only") else list(doc.get("buildings") or ()) or None


def check_after(back, ids, version, level, text, files=None, said=None):
    """The check that follows a finished repair (``Job.then``), so the list and the verdict stay true; its result line
    is ``text``, what the repair did, and what is left, or ``said(number of findings)``. ``back``: the repair's
    ``Job.back``. ``files``: what the repair's ``reusing_exports`` wrote."""
    from ..shared import agent_api, validation_findings
    files = [] if files is None else files

    def steps(job):
        try:
            known = agent_api._objects_by_id(job.scene())   # a building of the last check may be gone
            with agent_api.reusing_exports(files):
                again = yield from agent_api.check_steps(job, [g for g in ids if g in known], version, back=back)
        except background_job.JobCancelled:
            raise
        except Exception:  # noqa: BLE001 - the repair stands
            traceback.print_exc()
            job.result('WARNING', f"{text} · the check after it failed. Run Check Geometry.")
            return
        if again["stale"]:   # maybe by Ctrl+Z on the repair: not a word about it
            job.result('WARNING', agent_api.STALE)
            return
        left = len(validation_findings.rows(again))
        job.result('WARNING' if left else level, said(left) if said else
                   f"{text} · checked again: {left} finding{'s' * (left != 1)} left")
    job = background_job.Job("Checking geometry", steps, undo=False, on_panel=True,
                             cleanup=partial(agent_api.drop_files, files))
    job.result('WARNING', f"{text} · not checked again")   # what is said after Esc
    return job


def _version(context):
    from .. import _detect_citygml_version_from_scene
    return _detect_citygml_version_from_scene(context.scene) or "3.0"


def _report_findings(report, buildings, summary_codes, cd_global):
    from ..shared.export_helpers import log_text_to_blender
    from ..shared.validation_findings import name_of
    log = log_text_to_blender("citygml_geometry_check", json.dumps(buildings, indent=1, default=str))
    bad = {gid: b for gid, b in buildings.items() if b["checks"] or b["citydoctor"]}
    if not bad:
        report({'INFO'}, f"{len(buildings)} building{'s' * (len(buildings) != 1)} checked: no geometry findings")
        return
    codes = {name_of(k): v for k, v in summary_codes.items()}
    for k, v in (cd_global or {}).items():
        codes[f"CityDoctor: {name_of(k)}"] = v
    text = ", ".join(f"{k} ({v})" for k, v in sorted(codes.items()))
    report({'WARNING'}, f"{len(bad)} of {len(buildings)} building{'s' * (len(buildings) != 1)} with findings: {text}. "
                        f"Details: Text Editor > {log}")


@contextmanager
def _journaled(job, ids, version):
    """A check that fails goes to the error journal, as ``agent_api.validate`` does."""
    from ..shared import agent_api
    try:
        yield
    except (background_job.JobCancelled, background_job.JobFailed):
        raise
    except Exception as exc:
        code = getattr(exc, "code", "INTERNAL")
        agent_api._journal("validate", code, str(exc), traceback.format_exc(), (ids, version), {})
        why = background_job.unexpected("citygml_geometry_check_error", exc) if code == "INTERNAL" else exc
        job.result('ERROR', f"Check failed: {why}")
        raise background_job.JobFailed(str(exc)) from exc


class CGML_OT_check_geometry(background_job.JobOperator, Operator):
    """Check what an export writes: closed shell, rings crossing themselves, non-planar polygons, windows/doors without a hole (selected Buildings, else the scene)"""
    bl_idname = "cgml.check_geometry"
    bl_label = "Check Geometry"
    bl_options = {'REGISTER'}

    def build_job(self, context):
        ids, version = picked_ids(context) or None, _version(context)

        def steps(job):
            from ..shared import agent_api
            with _journaled(job, ids, version):
                res = yield from agent_api.check_steps(job, ids, version, back=job.back)
            if res["stale"]:
                job.result('WARNING', agent_api.STALE)
            else:
                _report_findings(lambda level, text: job.result(next(iter(level)), text), res["buildings"],
                                 res["summary"], None)
            bpy.context.window_manager.cgml_panel_tab = 'CHECK'  # also pressed in the right-click menu
        return background_job.Job("Checking geometry", steps, undo=False, object_mode=True, on_panel=True)


class CGML_OT_citydoctor_validate(background_job.JobOperator, Operator):
    """Validate what an export writes with CityDoctor (installed separately; set its validator in Preferences)"""
    bl_idname = "cgml.citydoctor_validate"
    bl_label = "CityDoctor"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        from ..shared import agent_api, citydoctor
        if agent_api.citydoctor_validator() is None:
            cls.poll_message_set("CityDoctor is not set up: see Check > More Checks "
                                 f"(path e.g. {citydoctor.path_hint()})")
            return False
        return super().poll(context)

    def build_job(self, context):
        from ..shared import agent_api, citydoctor, geometry_checks
        validator, version = agent_api.citydoctor_validator(), _version(context)
        ids = picked_ids(context)

        def steps(job):
            job.watched = True
            with _journaled(job, ids, version):
                written = yield from agent_api._written_steps(job, ids, version, xsd=False, back=job.back)
            path, rec = written["path"], written["res"]["export"]

            def worker():
                cd = citydoctor.parse_report(citydoctor.run(validator, path, cancelled=job.cancelled))
                return cd, geometry_checks.add_left_out(geometry_checks.check_file(path), rec.get("geometry_skipped"))
            job.set_progress(0, 0, "running CityDoctor")
            try:
                cd, checks = yield background_job.in_thread(worker, free=True)
            except RuntimeError as exc:
                raise background_job.JobFailed(str(exc)) from exc
            stale = agent_api.outdated(job, checks, cd)
            buildings = agent_api.merge_validation(checks, cd)
            agent_api.store_check(job.scene(), {
                "path": path, "buildings": buildings, "summary": geometry_checks.summary(checks),
                "citydoctor": cd["global"], "time": agent_api._now(), "stale": stale,
                "prints": job.prints()}, ids, replace=True)
            if stale:
                job.result('WARNING', agent_api.STALE)
            else:
                _report_findings(lambda level, text: job.result(next(iter(level)), text), buildings,
                                 geometry_checks.summary(checks), cd["global"])

        return background_job.Job("Checking geometry with CityDoctor", steps, name="citydoctor", undo=False,
                                  object_mode=True, on_panel=True)


def draw_citydoctor_setup(layout, prefs):
    """B86: the setup steps for this OS, the download link and the path field (popup and Preferences)."""
    from ..shared import citydoctor
    layout.label(text=f"CityDoctor on {citydoctor.SETUP[citydoctor.os_key()][0]} (optional validator)",
                 icon='CHECKMARK')
    col = layout.column(align=True)
    for line in citydoctor.setup_lines():
        col.label(text=line)
    layout.operator("wm.url_open", text="Open the CityDoctor Download Page",
                    icon='URL').url = citydoctor.DOWNLOAD_URL
    layout.prop(prefs, "citydoctor_validator", text="Path")
    found = citydoctor.validator_path(prefs.citydoctor_validator)
    layout.label(text=f"Found: {found}" if found else "Not found yet: the CityDoctor button stays grey",
                 icon='CHECKMARK' if found else 'ERROR')


class CGML_OT_citydoctor_help(Operator):
    """How to set up CityDoctor on this computer: download, unzip, set the path"""
    bl_idname = "cgml.citydoctor_help"
    bl_label = "CityDoctor Setup"
    bl_options = {'REGISTER'}

    def invoke(self, context, event):
        return context.window_manager.invoke_popup(self, width=480)

    def draw(self, context):
        from .browse_gml import addon_prefs
        draw_citydoctor_setup(self.layout, addon_prefs(context))

    def execute(self, context):
        return {'FINISHED'}


classes = (CGML_OT_check_geometry, CGML_OT_citydoctor_validate, CGML_OT_citydoctor_help)


def _refusal(res, prefix=""):
    """A refused repair with what it means and what to do (finding_catalog.json)."""
    adv = res.get("advice") or {}
    hint = f". {adv['means']} {adv['do']}" if adv else ""
    return f"Repair not done: {prefix}{res['message'].rstrip('.')}{hint}"


def _changed(res):
    return bool(res["created"] or res["changed"])


REPAIR_NAMES = {   # what a repair code works on, in the user's words
    "GE_REDRAW": "Broken faces", "GE_P_NON_PLANAR": "Polygons that are not planar", "SE_BS_UNFRAGMENTED": "Bent surfaces",
    "CGML_FILLING_RELINK": "Openings in the wrong wall", "GE_S_NOT_CLOSED": "T-junctions",
    "GE_S_NOT_CLOSED_FILL": "Open shells"}


def repair_job(ids, codes, version, checked, told, refused=None):
    """Run the repairs ``codes`` on the buildings ``ids``, one repair per step: Esc finishes the building at hand and keeps
    the repaired ones. What they add, move or remove is held back (``held_build``) and done at once in the last step, so
    the window redraws fast until then. ``told(results)`` gives level and text, ``refused(gid, code, result)`` takes a
    refusal (without it the first one ends the job). ``checked``: the buildings to check afterwards."""
    from ..shared import agent_api
    title = "Listing crossing polygons" if codes == ('GE_S_SELF_INTERSECTION',) else \
        f"Repairing building{'s' if len(ids) != 1 else ''}"

    def steps(job):
        results, done, repaired, files = [], 0, set(), []

        def fix(gid, code):
            res = agent_api.repair(gid, code, version=version)
            if res["ok"] and _changed(res):
                job.changed = True
                repaired.add(gid)
            if res["ok"]:
                results.append((code, res))
            elif refused is not None:
                refused(gid, code, res)
            else:
                job.result('ERROR', _refusal(res, f"{gid}: "))
                raise background_job.JobFailed(res["message"])

        def shown():
            return background_job.progress(done, len(ids), f"checked · {len(repaired)} repaired")
        try:
            with agent_api.reusing_exports(files), held_build() as held:
                # A repair that closes a shell reads an export of the building: one file serves all it did not change
                if len(ids) > 1 and "GE_S_NOT_CLOSED_FILL" in codes:
                    yield from agent_api.shell_steps(job, ids, version)
                for gid in ids:
                    left = list(codes)
                    try:
                        while left:
                            fix(gid, left.pop(0))
                            if left:
                                yield shown()
                    except GeneratorExit:
                        for code in left:
                            fix(gid, code)
                        done += 1
                        raise
                    done += 1
                    yield shown()
                if held.waiting:
                    yield background_job.last_step("adding the new surfaces")
        except BaseException as exc:
            agent_api.drop_files(files)
            if isinstance(exc, GeneratorExit) and job.changed:
                job.result('WARNING', f"Cancelled: {done} of {len(ids)} buildings checked, {len(repaired)} repaired "
                                      "(Ctrl+Z undoes). Run Check Geometry.")
            raise
        job.undo = job.changed
        level, text = told(results)
        if checked:
            job.then = check_after(job.back, checked, version, level, text, files)
        else:
            agent_api.drop_files(files)
            background_job.edit_mode_again(job.back)
            job.result(level, text)
    return background_job.Job(title, steps, object_mode=True, on_panel=True)


class CGML_OT_repair_geometry(background_job.JobOperator, Operator):
    """Repair one kind of geometry finding on the selected Buildings (else every Building); only when pressed"""
    bl_idname = "cgml.repair_geometry"
    bl_label = "Repair Geometry"
    bl_options = {'REGISTER'}

    code: bpy.props.EnumProperty(name="Repair", items=(
        ('SE_BS_UNFRAGMENTED', "Split Bent Surfaces",
         "A surface whose polygons point in different directions becomes one surface per direction "
         "(CityDoctor SE_BS_UNFRAGMENTED)"),
        ('GE_S_NOT_CLOSED', "Weld T-Junctions",
         "Insert a neighbour's corner into the edge it lies on, so the shell closes (GE_S_NOT_CLOSED)"),
        ('GE_S_NOT_CLOSED_FILL', "Close Open Shell",
         "Weld T-junctions, then fill every remaining hole of the shell with a ClosureSurface (a GroundSurface for a "
         "face-down loop at the lowest level), so the solid is watertight (GE_S_NOT_CLOSED)"),
        ('GE_REDRAW', "Redraw Broken Faces",
         "What an operator does with a broken building: delete earlier automatic closures, needle polygons whose ring "
         "touches itself and polygons bent more than 5 cm, redraw them as planar polygons on the same outline, turn "
         "flipped polygons, then close the shell: a skew hole gets one polygon on the plane that holds most of its corners "
         "plus small planar polygons for the rest; no corner moves"),
        ('CGML_FILLING_RELINK', "Relink Openings",
         "A window/door whose object or material still names another surface than the wall it is parented to is "
         "written into that other wall (Window/door without hole): name its wall again"),
        ('GE_S_SELF_INTERSECTION', "Find Self-Intersections",
         "List the polygons that cross each other (GE_S_SELF_INTERSECTION); nothing is changed"),
    ))

    def invoke(self, context, event):
        if self.code == 'GE_S_SELF_INTERSECTION':  # lists only
            return self.execute(context)
        unsafe = "This repair is NOT SAFE: it can break surfaces that are correct now." \
            if self.code in ('SE_BS_UNFRAGMENTED', 'CGML_FILLING_RELINK') else ""  # as in finding_catalog.json
        items = bpy.ops.cgml.repair_geometry.get_rna_type().properties["code"].enum_items
        return ask_first(self, context, event, len(work_ids(context)), items[self.code].name, unsafe)

    def build_job(self, context):
        code, ids = self.code, work_ids(context)
        listed = code == 'GE_S_SELF_INTERSECTION'

        def told(results):
            if listed:
                pairs = [f"{p['a']['object']} / {p['b']['object']}" for _c, res in results for p in res.get("pairs", [])]
                return ('WARNING' if pairs else 'INFO',
                        f"{len(pairs)} crossing polygon pair{'s' * (len(pairs) != 1)}" + (": " + "; ".join(pairs[:3]) if pairs else ""))
            before, after = (sum(res[k] for _c, res in results) for k in ("before", "after"))
            return 'WARNING' if after else 'INFO', (f"{REPAIR_NAMES[code]}: {before} problems before, {after} left "
                                                    f"({len(ids)} building{'s' * (len(ids) != 1)})")
        return repair_job(ids, (code,), _version(context), None if listed else last_checked(context.scene), told)


classes = (*classes, CGML_OT_repair_geometry)


class CGML_OT_repair_all(background_job.JobOperator, Operator):
    """Repair every finding that has an automatic fix on the selected Buildings (else every Building): redraw broken polygons planar, flatten non-planar polygons, split bent surfaces, close open shells; then check again"""
    bl_idname = "cgml.repair_all"
    bl_label = "Repair All"
    bl_options = {'REGISTER'}

    # redraw first: it deletes what Flatten would drag far; closing last: it uses the final polygons
    ORDER = ("GE_REDRAW", "GE_P_NON_PLANAR", "SE_BS_UNFRAGMENTED", "CGML_FILLING_RELINK", "GE_S_NOT_CLOSED_FILL")

    def invoke(self, context, event):
        return ask_first(self, context, event, len(work_ids(context)), self.bl_label, "This runs repairs that are NOT SAFE.")

    def build_job(self, context):
        ids, failed = work_ids(context), []

        def refused(gid, code, res):
            adv = res.get("advice") or {}
            failed.append(f"{gid} {code}: {res['error_code']} {res['message']}" + (f" -- {adv['do']}" if adv else ""))

        def told(results):
            done = {}
            for code, res in results:
                done[code] = done.get(code, 0) + max(0, res["before"] - res["after"])
            text = ", ".join(f"{REPAIR_NAMES[c]}: {n} fixed" for c, n in done.items() if n) or (
                "Nothing fixed" if failed or any(res["before"] for _c, res in results) else "Nothing to repair")
            if failed:
                print("[City Modeler] Repairs not done:", *failed, sep="\n  ")
                text = f"{len(failed)} repair{'s' * (len(failed) != 1)} not done. See the Check tab. {text}"
            return 'WARNING' if failed else 'INFO', text
        return repair_job(ids, self.ORDER, _version(context), ids, told, refused)


classes = (*classes, CGML_OT_repair_all)


# ------------------------------------------------- findings in the Check tab and the viewport
MATCH_TOL_M = 0.002   # file coordinates are written with mm precision
COLOR_RING = (1.0, 0.1, 0.1, 0.9)
COLOR_EDGE = (1.0, 0.75, 0.0, 0.95)
_rows_cache = {"key": None, "rows": None, "checked": 0, "stale": False, "scene": None, "gen": 0}
_draw_cache = {"key": None, "batches": None}
_draw_handle = None


def export_offset(scene):
    """What the exporter adds to scene coordinates (``_resolve_export_offset``)."""
    from ..shared import georef as gr
    w = gr.world()
    if w and all(k in w for k in (gr.X_ORIGIN, gr.Y_ORIGIN, gr.Z_ORIGIN)):
        return float(w[gr.X_ORIGIN]), float(w[gr.Y_ORIGIN]), float(w[gr.Z_ORIGIN])
    so = getattr(scene, "cgml3_offset", (0.0, 0.0, 0.0))
    return float(so[0]), float(so[1]), float(so[2])


def last_rows(scene):
    """Rows of the last check stored in ``scene``, or None when nothing was checked yet."""
    from ..shared import agent_api, validation_findings
    raw = scene.get(agent_api.LAST_VALIDATION_KEY)
    if not raw:
        return None
    if _rows_cache["key"] != raw:
        doc = json.loads(raw)
        _rows_cache["rows"] = validation_findings.rows(doc)
        # a BuildingPart is listed beside its Building: count it as that one
        owners = {str(o["gml_id"]): _top_building(o) for o in scene.objects
                  if o.get("gml_id") and o.get("cgml3_feature") in ("Building", "BuildingPart")}
        _rows_cache["stale"], _rows_cache["scene"] = bool(doc.get("stale")), doc.get("scene")
        _rows_cache["checked"] = 0 if doc.get("left_out_only") else len(
            {str(owners[g].get("gml_id")) if g in owners else g for g in doc["buildings"]})
        _rows_cache["key"] = raw
        _rows_cache["gen"] += 1
    return _rows_cache["rows"]


def outdated(scene) -> bool:
    """The scene is no longer the one the check in ``last_rows`` read. For drawing: compared once per change."""
    if _rows_cache["stale"]:
        return True
    checked = _rows_cache["scene"]   # None: a list from an export, or a check stored by an earlier version
    return checked is not None and checked != scene_fact(
        bpy.context, ("scene print", scene.session_uid), lambda: background_job.scene_print(scene))


def verdict(scene) -> tuple:
    """``(text, icon)`` of the last check for the Check tab."""
    rows = last_rows(scene)
    if rows is None:
        return "Not checked yet", 'INFO'
    if outdated(scene):
        return "The scene changed since the check: run Check Geometry again", 'INFO'
    n, k = _rows_cache["checked"], len(rows)
    found = f"{k} finding{'s' if k != 1 else ''}" if k else "no findings"
    if not n:  # the list came from an export (cgml.list_left_out) or the check saw no building
        return (f"Not checked yet; the last export left out {k} polygon{'s' if k != 1 else ''}" if k
                else "The last check found no building with polygons"), 'INFO'
    return f"{n} building{'s' if n != 1 else ''} checked: {found}", 'ERROR' if k else 'CHECKMARK'


def save_verdict(context) -> tuple:
    """``(text, icon)`` of the last check for the Save tab; says so when it covered only some buildings."""
    from .commit_citydb import features_shown
    rows, n = last_rows(context.scene), _rows_cache["checked"]
    if rows is not None and outdated(context.scene):
        return "changed since the check", 'INFO'
    if rows is None or not n:
        return "not checked", 'INFO'
    total = sum(t == "Building" for _gid, t in features_shown(context).values())
    part = f", {n} of {total} checked" if n < total else ""
    if not rows:
        return "no findings" + part, 'CHECKMARK'
    return f"{len(rows)} open finding{'s' if len(rows) != 1 else ''}" + part, 'ERROR'


def _building_objects(scene, gid):
    root = next((o for o in scene.objects if str(o.get("gml_id") or "") == gid), None)
    return [] if root is None else [o for o in (root, *root.children_recursive) if o.type == 'MESH']


def match(objs, points, faces=True, tol=MATCH_TOL_M):
    """``{obj: [index]}``: faces whose every corner lies on ``points`` (else vertices on them)."""
    from mathutils import kdtree
    kd = kdtree.KDTree(len(points))
    for i, p in enumerate(points):
        kd.insert(p, i)
    kd.balance()
    hits = {}
    for o in objs:
        mw = o.matrix_world
        near = [kd.find(mw @ v.co)[2] <= tol for v in o.data.vertices]
        idx = ([p.index for p in o.data.polygons if all(near[i] for i in p.vertices)] if faces
               else [i for i, n in enumerate(near) if n])
        if idx:
            hits[o] = idx
    return hits


def _frame_selected(context):
    for area in context.screen.areas if context.screen else ():
        if area.type == 'VIEW_3D':
            region = next((r for r in area.regions if r.type == 'WINDOW'), None)
            with context.temp_override(area=area, region=region):
                bpy.ops.view3d.view_selected()
            return


class CGML_OT_show_finding(Operator):
    """Select this finding in Edit Mode and turn the view to it"""
    bl_idname = "cgml.show_finding"
    bl_label = "Show Finding"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty(options={'HIDDEN'})

    @classmethod
    def description(cls, context, properties):
        from ..shared import finding_catalog as fc
        rows = last_rows(context.scene) or []
        kind = fc.match(rows[properties.index]["code"])["match"] if properties.index < len(rows) else "unknown"
        return f"{cls.__doc__}.\n" + {"known": "A known error", "similar": "Similar to a known error",
                                      "unknown": "Not in the knowledge base"}[kind]

    def execute(self, context):
        import bmesh
        from ..shared import validation_findings as vf
        rows = last_rows(context.scene) or []
        if not 0 <= self.index < len(rows):
            self.report({'WARNING'}, "Run Check Geometry again: the list is out of date")
            return {'CANCELLED'}
        row = rows[self.index]
        if context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        objs = _building_objects(context.scene, row["building"])
        if not objs:
            self.report({'WARNING'}, f"{row['building']} is not in this scene")
            return {'CANCELLED'}
        pts = vf.targets(row, export_offset(context.scene))
        hits, faces = {}, bool(row["rings"])
        if pts:
            hits = match(objs, pts, faces=faces)
            if not hits and faces:  # e.g. a wall split around a hole: show the ring's corners
                hits, faces = match(objs, pts, faces=False), False
        for o in context.view_layer.objects:
            o.select_set(False)
        if not hits:  # no points (a CityDoctor count) or the mesh changed since the check
            for o in objs:
                o.select_set(True)
            context.view_layer.objects.active = objs[0]
            _frame_selected(context)
            self.report({'INFO'}, f"{row['building']}: {row['label']} (no exact place: building selected)")
            return {'FINISHED'}
        for o in hits:
            o.select_set(True)
        context.view_layer.objects.active = next(iter(hits))
        bpy.ops.object.mode_set(mode='EDIT')
        context.tool_settings.mesh_select_mode = (not faces, False, faces)
        for o, idx in hits.items():
            bm = bmesh.from_edit_mesh(o.data)
            for el in (*bm.verts, *bm.edges, *bm.faces):
                el.select_set(False)
            seq = bm.faces if faces else bm.verts
            seq.ensure_lookup_table()
            for i in idx:
                seq[i].select_set(True)
            bm.select_flush_mode()
            bmesh.update_edit_mesh(o.data)
        _frame_selected(context)
        n = sum(len(i) for i in hits.values())
        self.report({'INFO'}, f"{row['label']} {row['value']}: {n} {'face' if faces else 'vertex'}(s) selected")
        return {'FINISHED'}


class CGML_OT_clear_findings(Operator):
    """Forget the last check: empty the list and the red marks"""
    bl_idname = "cgml.clear_findings"
    bl_label = "Clear Findings"
    bl_options = {'REGISTER'}

    def execute(self, context):
        from ..shared import agent_api
        context.scene.pop(agent_api.LAST_VALIDATION_KEY, None)
        context.scene.pop("cgml_last_planarity", None)  # Copy Agent Prompt must not bring it back
        return {'FINISHED'}


# finding code -> agent_api.repair code (shared/finding_catalog.json); the rest has no automatic fix
def _fixes():
    from ..shared import finding_catalog
    return finding_catalog.fixes()


FIXES = _fixes()


class CGML_OT_report_problem(Operator):
    """List the add-on's recorded errors (Text Editor: city_modeler_error_journal) and open a pre-filled GitHub issue for the latest one; you check it and press Submit yourself"""
    bl_idname = "cgml.report_problem"
    bl_label = "Report Problem..."
    bl_options = {'REGISTER'}

    def execute(self, context):
        from ..shared import error_journal
        rows = error_journal.summary()
        if not rows:
            self.report({'INFO'}, "No errors recorded")
            return {'FINISHED'}
        txt = bpy.data.texts.get("city_modeler_error_journal") or bpy.data.texts.new("city_modeler_error_journal")
        txt.clear()
        txt.write("signature  count  known  command / code / message" + chr(10))
        for r in rows:
            txt.write(f"{r['signature']}  {r['count']:>5}  {'yes' if r['known'] else 'NEW':>5}  "
                      f"{r['command']} / {r['code']} / {r['message']}" + chr(10))
        latest = max(rows, key=lambda r: r["last"])
        draft = error_journal.issue_draft(latest["signature"])
        if error_journal.developer_mode():
            self.report({'INFO'}, f"Developer checkout: fix {latest['signature']} and add it to finding_catalog.json "
                                  "(issue page opened anyway)")
        bpy.ops.wm.url_open(url=draft["url"])
        return {'FINISHED'}


class CGML_OT_explain_finding(Operator):
    """What this finding means, whether it is a known error, its repairs (verified / not verified / unsafe), earlier
    cases and failed repairs, and the next step (knowledge base: shared/finding_catalog.json)"""
    bl_idname = "cgml.explain_finding"
    bl_label = "Explain Finding"
    bl_options = {'REGISTER'}

    code: bpy.props.StringProperty(options={'HIDDEN'})
    building: bpy.props.StringProperty(options={'HIDDEN'})
    index: bpy.props.IntProperty(default=-1, options={'HIDDEN', 'SKIP_SAVE'})  # row of the list, for the agent prompt

    @classmethod
    def description(cls, context, properties):
        from ..shared import finding_catalog
        return finding_catalog.text(properties.code)

    def invoke(self, context, event):
        return context.window_manager.invoke_popup(self, width=560)

    def draw(self, context):
        from ..shared import finding_catalog as fc
        g, h = fc.guidance(self.code), fc.history(self.code)
        m, col = g["match"], self.layout.column(align=True)
        head = {"known": ("ERROR", f"Known error {m['kb_id']} ({m['status']})"),
                "similar": ("INFO", f"Similar to {', '.join(m['similar'])} - not the same error"),
                "unknown": ("QUESTION", "Unknown error: not in the knowledge base")}[m["match"]]
        col.label(text=f"{self.code}: {head[1]}", icon=head[0])
        for line in _wrap(g.get("means") or "", 95):
            col.label(text=line)
        for rc in g.get("root_causes", []):
            col.label(text=f"{'Confirmed' if rc['confirmed'] else 'Suspected'} cause: {rc['cause']}"[:110],
                      icon='CHECKMARK' if rc["confirmed"] else 'QUESTION')
        col.separator()
        for r in g["repairs"]:
            icon, text = REPAIR_LOOK[r["class"]]
            col.label(text=f"{text}: {r['title']} ({r['repair']}, {r['status']})", icon=icon)
        for a in g["failed_approaches"]:
            col.label(text=f"Failed before ({', '.join(a['incidents'])}): {a['approach']}"[:110], icon='CANCEL')
            col.label(text=f"    -> {a['result']}"[:110])
        if h["historical"] or h["recorded"]:
            recorded = f" + {len(h['recorded'])} recorded" if h["recorded"] else ""
            col.label(text=f"Earlier cases: {', '.join(i['incident_id'] for i in h['historical'])}{recorded}",
                      icon='TIME')
        col.separator()
        for line in _wrap("Next: " + g["next_step"], 95):
            col.label(text=line, icon='FORWARD' if line.startswith("Next") else 'NONE')
        op = col.operator("cgml.record_incident", icon='BOOKMARKS')
        op.code, op.building = self.code, self.building
        if self.index >= 0:
            op = col.operator("cgml.copy_agent_prompt", icon='COPYDOWN')
            op.scope, op.index = 'ROW', self.index

    def execute(self, context):
        from ..shared import finding_catalog
        self.report({'INFO'}, f"{self.code}: {finding_catalog.text(self.code)}")
        return {'FINISHED'}


def _wrap(text, width):
    import textwrap
    return textwrap.wrap(text, width) or [""]


# how a repair class looks in the panel and the popup (finding_catalog.repair_class)
REPAIR_LOOK = {"verified": ('CHECKMARK', "Verified repair"), "unverified": ('TOOL_SETTINGS', "Not verified"),
               "unsafe": ('CANCEL', "Unsafe, not offered"), "diagnosis": ('VIEWZOOM', "Diagnosis only"),
               "unknown": ('QUESTION', "Unknown repair")}
MATCH_ICON = {"known": 'ERROR', "similar": 'INFO', "unknown": 'QUESTION'}


class CGML_OT_record_incident(Operator):
    """Write this finding into the incident log as a candidate case (no repair rule is made from it)"""
    bl_idname = "cgml.record_incident"
    bl_label = "Record Incident"
    bl_options = {'REGISTER'}

    code: bpy.props.StringProperty(options={'HIDDEN'})
    building: bpy.props.StringProperty(options={'HIDDEN'})
    note: bpy.props.StringProperty(name="Note")

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        from ..shared import agent_api
        res = agent_api.record_error_incident(self.code, self.building or None, note=self.note)
        self.report({'INFO'} if res["ok"] else {'ERROR'}, res["message"])
        return {'FINISHED'} if res["ok"] else {'CANCELLED'}


class CGML_OT_kb_browse(Operator):
    """Error knowledge base: every known finding, repair procedure (with status), earlier and recorded incidents,
    written to the Text Editor (city_modeler_knowledge_base); Search filters by code or word"""
    bl_idname = "cgml.kb_browse"
    bl_label = "Knowledge Base"
    bl_options = {'REGISTER'}

    query: bpy.props.StringProperty(name="Search", description="Code or word; empty lists everything")

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        from ..shared import finding_catalog as fc
        kb, q = fc.catalog(), self.query.strip().lower()

        def hit(*parts):
            return not q or any(q in str(p).lower() for p in parts)
        out = [f"City Modeler geometry error knowledge base ({kb['schema']}); search: {q or '-'}", "",
               "FINDINGS (kb_id, status, code: title)"]
        out += [f"  {e['kb_id']}  {e['status']:<13} {c}: {e['title']}" for c, e in kb["findings"].items()
                if hit(c, e["title"], e["means"], e["category"])]
        out += ["", "REPAIRS (kb_id, status, class, code: title) - only 'verified' is an approved method"]
        out += [f"  {r['kb_id']}  {r['status']:<13} {fc.repair_class(c):<10} {c}: {r['title']}"
                for c, r in kb["repairs"].items() if hit(c, r["title"], r["preservation"])]
        out += ["", "HISTORICAL INCIDENTS"]
        out += [f"  {i}  {inc['outcome']:<20} {', '.join(inc['finding_codes'])}: {inc['summary']}"
                for i, inc in kb["incidents"].items() if hit(i, inc["summary"], *inc["finding_codes"])]
        log = [r for r in fc.incidents() if hit(r["incident_id"], r.get("finding_code"), r.get("repair"), r["note"])]
        out += ["", f"RECORDED INCIDENTS - candidates waiting for review ({fc.incidents_path()})"]
        out += [f"  {r['incident_id']}  {r['decision']:<12} {r.get('building_id')} {r.get('finding_code')} "
                f"{r.get('repair') or ''} {r['note'][:80]}" for r in log]
        txt = bpy.data.texts.get("city_modeler_knowledge_base") or bpy.data.texts.new("city_modeler_knowledge_base")
        txt.clear()
        txt.write(chr(10).join(out) + chr(10))
        self.report({'INFO'}, f"Knowledge base in Text Editor > city_modeler_knowledge_base ({len(out)} lines)")
        return {'FINISHED'}


def _confirmed_by_person(op) -> bool:
    """True only when the operator ran through its confirm dialog in Blender's window (invoke, then OK). Called
    without the dialog (EXEC_DEFAULT, a script, background Blender) nobody approved anything."""
    if bpy.app.background or not getattr(op, "_asked", False):
        op.report({'ERROR'}, "This repair needs a person's approval: run it with its dialog in Blender's window "
                             "(bpy.ops.cgml.approve_repair('INVOKE_DEFAULT', ...)) and press OK; nothing changed")
        return False
    return True


def _one_building(title, text, command, after):
    """A repair, review or restore of one building, which cannot be cancelled half way. ``command()``: the agent
    command, or its steps; ``after(job, result)`` sets the result line."""
    def steps(job):
        yield background_job.last_step(text)
        res = command()
        if not isinstance(res, dict):
            res = yield from res
        job.undo = res["ok"] and _changed(res)
        if job.undo:
            yield background_job.last_step(text)   # the undo step comes after a redraw
        after(job, res)
        if not res["ok"]:
            raise background_job.JobFailed(res["message"])
    return background_job.Job(title, steps, object_mode=True, on_panel=True)


def _say(job, res):
    job.result('INFO' if res["ok"] else 'ERROR', res["message"])


class CGML_OT_approve_repair(background_job.JobOperator, Operator):
    """Approve one repair on one building (asked for by you or by an agent): shows what the knowledge base says and
    runs it only when you press OK; official roofs and window/door walls stay guarded, the case is recorded"""
    bl_idname = "cgml.approve_repair"
    bl_label = "Approve Repair"
    bl_options = {'REGISTER'}

    building: bpy.props.StringProperty(name="Building")
    repair: bpy.props.StringProperty(name="Repair")
    finding_code: bpy.props.StringProperty(name="Finding")

    def invoke(self, context, event):
        from ..shared import agent_api
        p = agent_api.preview_geometry_repair(self.building, self.repair)
        if not p["ok"]:
            self.report({'ERROR'}, f"{p['error_code']}: {p['message']}")
            return {'CANCELLED'}
        self._asked = True
        text = p["message"] + ("; " + "; ".join(p["warnings"]) if p["warnings"] else "")
        return context.window_manager.invoke_confirm(
            self, event, title=f"Approve {self.repair} on {self.building}?", message=text[:400], confirm_text="Approve")

    def build_job(self, context):
        from ..shared import agent_api
        if not _confirmed_by_person(self):
            return None
        token = agent_api._grant_approval(self.building, self.repair, "Approve Repair dialog")

        def after(job, res):
            # what an agent reads back after the person answered (it never sees the token)
            job.scene()["cgml_last_approved_repair"] = json.dumps(
                {k: res.get(k) for k in ("ok", "error_code", "message", "decision", "incident_id")})
            job.result('INFO' if res["ok"] else 'ERROR',
                       f"Repair {'applied' if res['ok'] else 'not applied'}: {res['message'][:200]}")
        name = REPAIR_NAMES.get(self.repair, "")
        return _one_building(f"Repairing {self.building}", name, partial(
            agent_api.targeted_repair_steps, self.building, self.repair, name, approval=token,
            finding_code=self.finding_code or None, version=_version(context)), after)


class CGML_OT_review_repair(background_job.JobOperator, Operator):
    """Your decision on a repair made earlier (often by an agent, unattended): accept keeps it; reject marks it
    rejected and (with Restore) puts the building back to the snapshot taken before the repair"""
    bl_idname = "cgml.review_repair"
    bl_label = "Review Repair"
    bl_options = {'REGISTER'}

    attempt_id: bpy.props.StringProperty(options={'HIDDEN'})
    decision: bpy.props.EnumProperty(name="Decision", items=(('ACCEPT', "Accept", "Keep the repaired geometry"),
                                                             ('REJECT', "Reject", "Do not keep it")))
    restore: bpy.props.BoolProperty(name="Restore the previous version", default=True,
                                    description="On reject, put the building back to before.gml")
    note: bpy.props.StringProperty(name="Note")

    def invoke(self, context, event):
        self._asked = True
        return context.window_manager.invoke_props_dialog(self, width=420)

    def draw(self, context):
        _draw_review(self.layout, self.attempt_id, short=True)
        self.layout.prop(self, "decision", expand=True)
        if self.decision == 'REJECT':
            self.layout.prop(self, "restore")
        self.layout.prop(self, "note")

    def build_job(self, context):
        from ..shared import agent_api
        if not _confirmed_by_person(self):
            return None
        token = agent_api._grant_approval(self.attempt_id, "REVIEW", "Review Repair dialog")
        return _one_building("Reviewing the repair", "", partial(
            agent_api.review_repair, self.attempt_id, self.decision.lower(), approval=token, note=self.note,
            restore=self.restore), _say)


class CGML_OT_restore_repair_version(background_job.JobOperator, Operator):
    """Put the building back to the snapshot taken before this repair (before.gml, imported by City Modeler)"""
    bl_idname = "cgml.restore_repair_version"
    bl_label = "Restore Previous Version"
    bl_options = {'REGISTER'}

    attempt_id: bpy.props.StringProperty(options={'HIDDEN'})

    def invoke(self, context, event):
        self._asked = True
        return context.window_manager.invoke_confirm(self, event, title="Restore the version before this repair?",
                                                     message=self.attempt_id)

    def build_job(self, context):
        from ..shared import agent_api
        if not _confirmed_by_person(self):
            return None
        token = agent_api._grant_approval(self.attempt_id, "REVIEW", "Restore Previous Version dialog")
        return _one_building("Restoring the earlier version", "", partial(
            agent_api.restore_repair_version, self.attempt_id, approval=token), _say)


def _draw_review(layout, attempt_id, short=False):
    from ..shared import finding_catalog as fc
    it = next((i for i in fc.review_queue() if i["attempt_id"] == attempt_id), None)
    col = layout.column(align=True)
    if it is None:
        col.label(text=f"{attempt_id}: not in the review queue", icon='ERROR')
        return
    col.label(text=f"{it['attempt_id']}  {it['state']}", icon='BOOKMARKS')
    col.label(text=f"Building {it.get('building_id')}  -  finding {it.get('finding_code')} ({it.get('kb_id')})")
    col.label(text=f"Repair {it.get('repair')} ({it.get('repair_kb_id')}), mode {it.get('mode')}")
    gc = it.get("geometry_changes") or {}
    changed = ", ".join(f"{c.get('feature') or ''} {c.get('gml_id')} ("
                        + (f"{c['moved']} corner(s) moved, max {c.get('max_move_m')} m" if c.get("moved") is not None
                           else f"vertices {(c.get('vertices') or ['?', '?'])[0]} -> {(c.get('vertices') or ['?', '?'])[1]}")
                        + ")" for c in gc.get("changed", []))
    col.label(text=f"Geometry changes: {changed or 'none'}"[:120])
    if gc.get("created") or gc.get("deleted"):
        col.label(text=f"Created {len(gc.get('created', []))}, deleted {len(gc.get('deleted', []))} object(s)")
    col.label(text=f"Findings before {it.get('findings_before')}  after {it.get('findings_after')}"[:120])
    for key, name in (("roof_check", "Roof preservation"), ("association_check", "Window/door walls"),
                      ("identity_check", "Building identity")):
        v = it.get(key)
        col.label(text=f"{name}: {'unchanged' if v == [] else ('not run' if v is None else '; '.join(v)[:90])}",
                  icon='CHECKMARK' if v == [] else 'ERROR' if v else 'DOT')
    col.label(text=f"Snapshot: {it.get('before_gml') or '-'}"[:120], icon='FILE')
    if it.get("after_gml"):
        col.label(text=f"Result: {it['after_gml']}"[:120], icon='FILE')
    if it.get("note"):
        col.label(text=it["note"][:120], icon='INFO')
    if not short:
        col.label(text=f"Previews: {it.get('previews') or 'not available (headless run)'}")
        for h in it["history"]:
            col.label(text=f"{h['time']}  {h['state']}  by {h['by']}"[:120], icon='TIME')


class CGML_OT_repair_review_details(Operator):
    """Everything recorded about this repair attempt: building, finding, knowledge-base case, repair, geometry
    changes, findings before/after, roof / window-door / identity checks, snapshot files, history"""
    bl_idname = "cgml.repair_review_details"
    bl_label = "Repair Details"
    bl_options = {'REGISTER'}

    attempt_id: bpy.props.StringProperty(options={'HIDDEN'})

    def invoke(self, context, event):
        return context.window_manager.invoke_popup(self, width=640)

    def draw(self, context):
        _draw_review(self.layout, self.attempt_id)

    def execute(self, context):
        from ..shared import finding_catalog as fc
        it = next((i for i in fc.review_queue() if i["attempt_id"] == self.attempt_id), None)
        self.report({'INFO'}, f"{self.attempt_id}: {it['state'] if it else 'not found'}")
        return {'FINISHED'}


class CGML_OT_fix_finding(background_job.JobOperator, Operator):
    """Repair this kind of finding on its building through the knowledge base: only a repair that is not unsafe,
    with you as the approving person; official roofs and window/door walls are guarded (a change to them is undone);
    the case is recorded; then check again"""
    bl_idname = "cgml.fix_finding"
    bl_label = "Fix Finding"
    bl_options = {'REGISTER'}

    index: bpy.props.IntProperty(options={'HIDDEN'})

    def invoke(self, context, event):
        self._asked = True  # execute grants an approval only after this dialog (a person pressed OK)
        return context.window_manager.invoke_confirm(
            self, event, title="Apply a repair that is not verified?",
            message="It changes 1 building. The knowledge base has no verified repair for this finding. You approve it; a change to an "
                    "official roof or to a window/door's wall is undone and recorded.")

    def build_job(self, context):
        from ..shared import agent_api
        if not _confirmed_by_person(self):
            return None
        rows = last_rows(context.scene) or []
        if not 0 <= self.index < len(rows) or rows[self.index]["code"] not in FIXES:
            self.report({'WARNING'}, "Run Check Geometry again: the list is out of date")
            return None
        row, files = rows[self.index], []
        checked, version = last_checked(context.scene) or [row["building"]], _version(context)
        token = agent_api._grant_approval(row["building"], FIXES[row["code"]], "Fix Finding dialog")

        # ``files``: the check of the list may read what the repair's own check wrote
        command = partial(agent_api.targeted_repair_steps, row["building"], FIXES[row["code"]], row["label"], files,
                          finding_code=row["code"], approval=token, version=version)

        def after(job, res):
            if not res["ok"]:
                agent_api.drop_files(files)
                job.result('ERROR', _refusal(res))
                return
            rr = res["evidence"].get("repair_result") or {}
            job.then = check_after(
                job.back, checked, version, 'WARNING' if rr.get("after") else 'INFO',
                f"{row['label']}: {rr.get('before', 0)} problems before, {rr.get('after', 0)} left ({row['building']})", files)
        return _one_building(f"Repairing {row['building']}", row["label"], command, after)


class CGML_OT_show_repair_building(Operator):
    """Select the repaired building and turn the view to it"""
    bl_idname = "cgml.show_repair_building"
    bl_label = "Show Building"
    bl_options = {'REGISTER', 'UNDO'}

    building: bpy.props.StringProperty(options={'HIDDEN'})

    def execute(self, context):
        if context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        objs = _building_objects(context.scene, self.building)
        if not objs:
            self.report({'WARNING'}, f"{self.building} is not in this scene")
            return {'CANCELLED'}
        for o in context.view_layer.objects:
            o.select_set(o in objs)
        context.view_layer.objects.active = objs[0]
        _frame_selected(context)
        return {'FINISHED'}


classes = (*classes, CGML_OT_show_finding, CGML_OT_clear_findings, CGML_OT_explain_finding, CGML_OT_report_problem,
           CGML_OT_fix_finding, CGML_OT_record_incident, CGML_OT_kb_browse, CGML_OT_approve_repair,
           CGML_OT_review_repair, CGML_OT_restore_repair_version, CGML_OT_repair_review_details,
           CGML_OT_show_repair_building)


def _draw_findings():
    import gpu
    from gpu_extras.batch import batch_for_shader
    from ..shared import validation_findings as vf
    context = bpy.context
    if not getattr(context.window_manager, "cgml_show_findings", True):
        return
    rows = last_rows(context.scene)
    if not rows:
        return
    offset = export_offset(context.scene)
    key = (_rows_cache["gen"], offset)
    if _draw_cache["key"] != key:
        shader = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
        rings = [p for r in rows if r["rings"] for p in vf.segments({**r, "edges": []}, offset)]
        edges = [p for r in rows if r["edges"] for p in vf.segments({**r, "rings": []}, offset)]
        _draw_cache["batches"] = [(shader, batch_for_shader(shader, 'LINES', {"pos": pts}), color)
                                  for pts, color in ((rings, COLOR_RING), (edges, COLOR_EDGE)) if pts]
        _draw_cache["key"] = key
    vp = gpu.state.viewport_get()
    gpu.state.blend_set('ALPHA')
    gpu.state.depth_test_set('NONE')  # a finding behind a wall is still shown
    for shader, batch, color in _draw_cache["batches"]:
        shader.bind()
        shader.uniform_float("viewportSize", (vp[2], vp[3]))
        shader.uniform_float("lineWidth", 3.0)
        shader.uniform_float("color", color)
        batch.draw(shader)
    gpu.state.blend_set('NONE')


def _sweep():
    """The folders of earlier checks (common/temp_folders.py): once per start, not while the add-on loads."""
    from ..shared import agent_api
    threading.Thread(target=temp_folders.sweep, args=(agent_api._stored_paths(),), name="city-modeler-sweep",
                     daemon=True).start()


def register():
    global _draw_handle
    if not bpy.app.background:
        bpy.app.timers.register(_sweep, first_interval=10.0, persistent=True)
    bpy.types.WindowManager.cgml_show_findings = bpy.props.BoolProperty(
        name="Show Findings", default=True, description="Draw the last check's findings red in the viewport")
    if not bpy.app.background and _draw_handle is None:
        _draw_handle = bpy.types.SpaceView3D.draw_handler_add(_draw_findings, (), 'WINDOW', 'POST_VIEW')


def unregister():
    global _draw_handle
    if bpy.app.timers.is_registered(_sweep):
        bpy.app.timers.unregister(_sweep)
    if _draw_handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_draw_handle, 'WINDOW')
        _draw_handle = None
    if hasattr(bpy.types.WindowManager, "cgml_show_findings"):
        del bpy.types.WindowManager.cgml_show_findings
