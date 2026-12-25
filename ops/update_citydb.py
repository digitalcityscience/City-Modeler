# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
# ops/update_citydb.py
"""Write the selected loaded feature back to 3DCityDB (T10).

Only a root object that DB Browse (T09) loaded can be written back: it carries
``cgml3_source_kind=citydb``, ``cgml3_db_feature_id`` and ``cgml3_objectid``
and comes from the scene's 3DCityDB target.

1. Main thread: the root and its children are exported with the add-on's
   exporter to a temporary CityGML 3.0 file (``gml:id`` = objectid). The file
   must hold exactly that one feature and no add-on properties.
2. Background job (``common.background_job``): the active rows with that
   objectid are read, then ``citydb import citygml --preview`` runs. A dry run
   stops here; nothing is written.
3. A real run (terminate / delete need an explicit confirmation listing the
   rows) starts only when the database still has the confirmed rows and the
   preview replaces exactly those; then ``update.write_versions`` replaces
   them (all or nothing) and the new active row is read back.
4. Main thread: the root gets the new feature.id, the boxes of the replaced
   rows are swapped for the new row and the feature is loaded again from the
   database (``ops.browse_citydb.load_job``).

citydb-tool behaviour and options: ``citydb.update``.
"""

from __future__ import annotations

import os
import textwrap
import time
from contextlib import contextmanager
from typing import List, Sequence

import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty

from ..citydb import catalog, changes, losses
from ..citydb import update
from ..citydb.catalog import CatalogRow
from ..common import background_job
from ..shared.writer_texio import missing_textures, no_image_text
from . import browse_citydb as bc
from . import export_gml
from .browse_gml import SOURCE_KIND_PROP, SOURCE_PATH_PROP, _redraw_views

UPDATE_JOB = "citydb-update"
UPDATE_TIMEOUT_S = 600
ASKS = "the next save asks whether to finish this one or to take it back."


# --------------------------------------------------------------------------- target object
def feature_root(obj):
    """The outermost ancestor (or ``obj``) that carries a 3DCityDB feature id."""
    root, p = None, obj
    while p is not None:
        if p.get(bc.DB_FEATURE_ID_PROP) is not None:
            root = p
        p = p.parent
    return root


def _scene_key(context) -> str:
    try:
        target, *_ = bc.scene_target(context)
    except Exception:
        return ""
    return bc.target_key(target)


def status(context, obj=None):
    """``(root, ok, reason)`` for the active object (panel, poll and operator)."""
    obj = obj if obj is not None else getattr(context, "active_object", None)
    if obj is None:
        return None, False, "Select a building loaded from 3DCityDB"
    root = feature_root(obj)
    if root is None:
        kind = obj.get(SOURCE_KIND_PROP)
        return None, False, ("Not a loaded 3DCityDB feature" if kind == "citydb"
                             else "Not loaded from 3DCityDB (load it in Open > Database)")
    key = _scene_key(context)
    if not key:
        return root, False, "Pick the city model in Open > Database > Connection"
    ok, reason = update.eligibility({k: root.get(k) for k in root.keys()}, key)
    return root, ok, reason


def _feature_id(root) -> int:
    return int(root[bc.DB_FEATURE_ID_PROP])


def load_mode(root) -> str:
    """Reload with the LoD the root was loaded with."""
    try:
        return 'LOD2' if int(root.get(bc.LOADED_LOD_PROP, -1)) == 2 else 'HIGHEST'
    except (TypeError, ValueError):
        return 'HIGHEST'


def known_versions(session, root) -> List[int]:
    """Feature ids of the rows an update may replace: what was loaded, or what the user chose with Keep My Version."""
    from . import commit_citydb
    objectid = str(root.get(bc.OBJECTID_PROP) or "")
    if session is not None and session.accepted.get(objectid):
        return list(session.accepted[objectid])
    path = str(root.get(SOURCE_PATH_PROP) or "")
    return [commit_citydb.tracked(bpy.context.scene, path).get(objectid) or _feature_id(root)]


# --------------------------------------------------------------------------- export
def export_steps(job, root, path: str, srid: int, ids):
    """Write ``root`` and its children, and only them, to ``path``; ``ids``: from ``export_gml.new_ids``."""
    view_layer = bpy.context.view_layer
    shown = [o for o in [root, *root.children_recursive]
             if o.name in view_layer.objects and not o.hide_get(view_layer=view_layer)]
    if root not in shown:
        raise background_job.JobFailed("The feature is hidden or excluded from the view layer; show it first")
    opt = export_gml.options(srs_name=f"EPSG:{srid}" if srid else "", scope='SELECTION', textures=True)
    try:
        export_gml.preflight()
        rec = yield from export_gml.write_gml_steps(job, opt, path, ids, target="db", selected=shown)
        if opt.xsd:
            yield from export_gml.xsd_steps(job, path, opt, rec, free=False)
        return rec
    except (background_job.JobCancelled, background_job.JobFailed):
        raise
    except Exception as exc:
        raise background_job.JobFailed(f"Export failed: {exc}") from exc


# --------------------------------------------------------------------------- job
def update_job(context, root, mode: str = 'TERMINATE', *, dry_run: bool = True,
               expected_ids: Sequence[int] = (), reload: bool = True):
    """The job exports ``root``, runs the preview and, unless ``dry_run``, the import.

    Raises ``RuntimeError`` / ``InvalidId`` / ``CityDBError`` before anything is written.
    """
    from ..citydb import client
    from . import commit_citydb, interrupted_citydb

    if mode not in update.TOOL_MODES:
        raise RuntimeError(f"Unknown update mode {mode}")
    _root, ok, reason = status(context, root)
    if not ok:
        raise RuntimeError(reason)
    if not dry_run and mode in update.CONFIRM_MODES and not expected_ids:
        raise RuntimeError(f"{mode.title()} needs an explicit confirmation of the rows it replaces")
    objectid = update.validate_objectid(str(root[bc.OBJECTID_PROP]))
    old_fid = commit_citydb.tracked(context.scene, str(root.get(SOURCE_PATH_PROP))).get(objectid) or _feature_id(root)
    root_name = root.name
    session = bc._session_for_scene(context)
    if session.origin is None and session.srid:
        # a new session (preview closed): the reload must use the World origin of the loaded model
        origin = session.fixed_origin or bc.existing_origin(context, f"EPSG:{session.srid}")
        if origin is not None:
            bc._apply_origin(context, session, tuple(origin), f"EPSG:{session.srid}")
    crs = bc.world_crs()
    bc.check_same_crs(crs, session.srid)
    target = session.target
    password = bc._password(target)
    prefs = bc._tool_prefs(context)
    folder = interrupted_citydb.folder()
    prints = {}
    expected = [int(i) for i in expected_ids]
    reload_mode = load_mode(root)

    job = background_job.Job(f"{'Previewing update of' if dry_run else 'Updating'} {objectid}", lambda job: steps(job),
                             name=UPDATE_JOB, undo=not dry_run, object_mode=True, on_panel=True)
    path = os.path.join(job.temp_dir(), "update.gml")
    run = "dry run" if dry_run else update.TOOL_MODES[mode]
    print(f"[CityDB Update] {objectid} (id {old_fid}): {run} with --import-mode={update.TOOL_MODES[mode]}")

    conn_kw = dict(host=target.server.host, port=str(target.server.port), db=target.database,
                   user=target.server.user, password=password, db_schema=target.schema,
                   sslmode=target.server.sslmode)

    def on_output(_line):
        """Reading the output line by line is what makes it cancellable; the lines go to the log only."""

    def ask():
        """The preview; it writes nothing and may be cancelled."""
        from .citydb_cli import CityDBTool
        info, used = client.verify_target(target, password)
        bc.check_same_crs(crs, info.srid if info is not None else 0)
        with client.connect(target.server, target.database, used) as conn:
            active = catalog.active_versions(conn, target.schema, objectid)
            lost = commit_citydb.lost_in(conn, target.schema, path, {objectid: [r.id for r in active]}).get(objectid, [])
        # the same rule as a commit: only what was loaded, or what the user said, is replaced
        why = changes.conflicts([changes.Change(changes.CHANGED, objectid, old_fid)],
                                {objectid: [r.id for r in active]}, session.accepted)
        if active and why and mode != 'SKIP':
            return {"ok": True, "log": "", "preview": update.ImportReport(), "active": active, "conflicts": why, "problem": None}
        job.set_progress(0, 0, "checking what would change")
        tool = CityDBTool(prefs)
        ok, log = tool.import_citygml_to_db(path, **conn_kw, **update.import_options(mode, preview=True),
                                            on_output=on_output, cancelled=job.cancelled)
        preview = update.parse_import_log(log)
        result = {"ok": ok, "log": log, "preview": preview, "active": active, "used": used, "tool": tool,
                  "lost": lost, "conflicts": {}, "problem": None}
        if ok and not dry_run:
            result["problem"] = update.plan_problem(mode, expected, active, preview)
        return result

    def write(result):
        def connect():
            return client.connect(target.server, target.database, result["used"])
        skip = mode == 'SKIP'
        problem, log, _done = update.write_versions(
            result["tool"], path, conn_kw, connect, target.schema, update.import_options(mode, preview=False),
            end="" if skip else update.TOOL_MODES[mode],
            expect=None if skip else ([objectid], [r.id for r in result["active"]]), on_output=on_output,
            closing=job.closing.is_set, folder=folder, about=interrupted_citydb.about(target, session.profile, 1, prints))
        result["write_problem"] = f"{problem}; nothing written. "
        result.update(ok=not problem, log=result["log"] + "\n" + log, report=update.parse_import_log(log))
        with connect() as conn:
            result["after"] = catalog.active_versions(conn, target.schema, objectid)

    def steps(job):
        t_start = time.perf_counter()
        yield from interrupted_citydb.ask_steps(job, target, password)
        commit_citydb.refuse_same_ids(job.scene(), [objectid])
        with recorded(job, session, objectid=objectid, old_id=old_fid, mode=mode, dry_run=dry_run):
            # not free waits: an edit made meanwhile would be stamped below as if it had been written
            with export_gml.new_ids() as ids:
                rec = yield from export_steps(job, bpy.data.objects[root_name], path, session.srid, ids)
                problem = yield background_job.in_thread(update.export_problem, path, objectid)
                if problem is not None:
                    raise background_job.JobFailed(problem)
                prints[objectid] = commit_citydb.fingerprint(bpy.data.objects[root_name])
                session.last_update["export_s"] = time.perf_counter() - t_start
                result = yield background_job.in_thread(ask)
            try:
                if result["ok"] and not dry_run and not result["problem"] and not result["conflicts"]:
                    yield background_job.last_step("saving to the database")
                    yield background_job.in_thread(write, result)
            finally:
                if result["log"]:
                    from ..shared.export_helpers import log_text_to_blender
                    result["log_name"] = log_text_to_blender("citydb_update", result["log"])
            no_image = [n for oid, n in missing_textures(job.scene()).items() if oid == objectid]
            show(job, result, " · ".join(filter(None, (no_image_text(no_image), export_gml.xsd_warning(rec)))))
            session.last_update["seconds"] = time.perf_counter() - t_start

    def show(job, result, note):
        active: List[CatalogRow] = result["active"]
        losing = "" if mode == 'SKIP' else losses.short([(objectid, result.get("lost", ()))])
        preview: update.ImportReport = result["preview"]
        session.update_plan = {"objectid": objectid, "rows": list(active), "ids": [r.id for r in active],
                               "duplicates": preview.duplicates, "mode": mode}
        session.last_update.update(active=[r.id for r in active], duplicates=preview.duplicates,
                                   counts=dict(preview.counts))
        if result["conflicts"]:
            raise commit_citydb.conflict_failed(session, result["conflicts"], {objectid: [r.id for r in active]})
        if not result["ok"]:
            raise background_job.JobFailed((update.failed_check(result["log"], [objectid], "Checking the update") if "after" not in result
                                            else result["write_problem"])
                                           + f"Details: Text Editor > {result.get('log_name', 'none')}")
        if dry_run:
            session.message = " · ".join(filter(None, (dry_run_message(mode, objectid, active, preview), losing, note)))
            job.result('WARNING' if note else 'INFO', session.message)
            return
        if result["problem"]:
            raise background_job.JobFailed(result["problem"])
        after: List[CatalogRow] = result.get("after", [])
        new = update.new_active_row([r.id for r in active], after)
        if new is None:
            session.message = (f"Nothing written for {objectid}: "
                               + ("the feature exists (skip)" if result["report"].skipped_file else "no new row"))
            job.undo = False
            job.result('WARNING', session.message)
            return
        obj = bpy.data.objects.get(root_name)
        if obj is not None and obj.get(bc.OBJECTID_PROP) == objectid:
            # B84: the written state is the new base of the pending changes
            commit_citydb.stamp(bpy.context.scene, session, {objectid: (obj, new.id)}, own=True, prints=prints)
        bc.replace_rows(session, [r.id for r in active], after)
        session.update_plan = {}
        session.last_update.update(new_id=new.id, written=True)
        kept = "is kept as history" if mode == 'TERMINATE' else "was deleted"
        session.message = " · ".join(filter(None, (f"Updated {objectid}. The old version {kept}.", losing, note)))
        job.result('WARNING' if note else 'INFO', session.message)
        if reload:
            bc.set_selection_fids(session, [new.id])
            try:
                job.then = bc.load_job(bpy.context, session, [new.id], reload_mode)
            except Exception as exc:  # it is written all the same
                why = str(exc) if isinstance(exc, RuntimeError) else bc._error_text(exc)
                session.message += f" · not loaded again: {why}"
                job.result('WARNING', session.message)

    return job


_dialog_notes: List[str] = []   # what the open dialog says about the comparison


def _name(root) -> str:
    objectid = str(root[bc.OBJECTID_PROP])
    return objectid if root.name == objectid else f"{root.name} ({objectid})"


def dialog_job(context, root, mode: str, reload: bool):
    """The job that compares ``root`` with the database and opens the confirmation. Nothing is written."""
    from . import commit_citydb, interrupted_citydb
    session = bc._session_for_scene(context)
    bc.check_same_crs(bc.world_crs(), session.srid)
    target, password = session.target, bc._password(session.target)
    objectid, root_name = str(root[bc.OBJECTID_PROP]), root.name

    def steps(job):
        yield from interrupted_citydb.ask_steps(job, target, password)
        commit_citydb.refuse_same_ids(job.scene(), [objectid])
        try:
            lost = yield from commit_citydb.compare_steps(job, target, password, [objectid])
        except (background_job.JobCancelled, background_job.JobFailed):
            raise
        except ValueError as exc:   # the export refuses
            raise background_job.JobFailed(str(exc)) from exc
        except Exception as exc:
            raise background_job.JobFailed(bc._error_text(exc)) from exc
        _dialog_notes[:] = losses.lines([(objectid, lost.get(objectid, ()))], kept=mode != 'DELETE')
        if objectid in missing_textures(job.scene()):
            _dialog_notes.append(no_image_text([root_name]))
        bpy.ops.cgml3.db_update_feature('INVOKE_DEFAULT', mode=mode, dry_run=False, reload=reload, from_dialog=True)

    return background_job.Job(f"Comparing {objectid} with the database", steps, undo=False, object_mode=True)


@contextmanager
def recorded(job, session, **facts):
    """What the Save tab shows of the last write to the database, however it ends."""
    session.last_update = facts
    try:
        with bc._told(session):
            yield
    except background_job.JobFailed as exc:
        session.last_update["error"] = session.message
        if job.last and exc.__cause__ is not None:  # it broke during or after the write, not a refusal
            job.result('ERROR', f"{job.title} failed: {session.message.rstrip('.')}. The connection broke while saving: "
                                f"{ASKS}")
        raise
    finally:
        session.last_update["message"] = session.message
        _redraw_views()


def dry_run_message(mode: str, objectid: str, active: Sequence[CatalogRow], preview: update.ImportReport) -> str:
    if not active:
        return f"Preview: {objectid} is not in the database any more. Nothing written."
    if mode == 'SKIP':
        if preview.skipped_file:
            return f"Preview: {objectid} exists already, nothing would be written."
        return f"Preview: would add {objectid}. Nothing written."
    text = f"Preview: would replace {objectid}. Nothing written."
    if len(active) > 1:
        text += f" All {len(active)} versions in the database would be replaced."
    return text


# --------------------------------------------------------------------------- operator
_MODE_ITEMS = [
    ('TERMINATE', "Terminate", "Keep the current row as history (termination_date) and insert the edited "
                               "feature as a new row (recommended)"),
    ('DELETE', "Delete", "Delete the current row and insert the edited feature as a new row"),
    ('SKIP', "Skip", "Insert only if no active row with this objectid exists (never changes an existing feature)"),
]


class CGML3_OT_db_update_feature(background_job.JobOperator, bpy.types.Operator):
    """Write the selected building back to the 3DCityDB it was loaded from"""
    bl_idname = "cgml3.db_update_feature"
    bl_label = "Update Feature in 3DCityDB"
    bl_options = {'REGISTER'}

    mode: EnumProperty(name="Mode", items=_MODE_ITEMS, default='TERMINATE')
    dry_run: BoolProperty(name="Preview", default=True, options={'SKIP_SAVE'},
                          description="Only show what would change, write nothing")
    confirmed: BoolProperty(name="Confirm", default=False, options={'SKIP_SAVE'},
                            description="Required for terminate and delete")
    expected_ids: StringProperty(name="Rows", default="", options={'SKIP_SAVE'},
                                 description="Comma-separated feature ids the confirmation covers")
    reload: BoolProperty(name="Reload", default=True, options={'SKIP_SAVE'},
                         description="Load the written feature again from the database")
    from_dialog: BoolProperty(default=False, options={'SKIP_SAVE', 'HIDDEN'})

    @classmethod
    def poll(cls, context):
        if background_job.refusal():
            cls.poll_message_set(background_job.refusal())
            return False
        _root, ok, reason = status(context)
        if not ok:
            cls.poll_message_set(reason)
        return ok

    @classmethod
    def description(cls, context, props):
        if props.dry_run:
            return "Show what writing the selected feature back would change in the database (writes nothing)"
        return dict((k, d) for k, _n, d in _MODE_ITEMS).get(props.mode, "")

    def _needs_confirmation(self) -> bool:
        return not self.dry_run and self.mode in update.CONFIRM_MODES

    def invoke(self, context, event):
        if not self._needs_confirmation():
            return self.execute(context)
        root, ok, reason = status(context)
        if not ok:
            self.report({'ERROR'}, reason)
            return {'CANCELLED'}
        if not self.from_dialog:   # what the new version will not have is asked first; that opens the dialog
            try:
                background_job.start(dialog_job(context, root, self.mode, self.reload))
            except Exception as exc:
                bc._report_start_error(self, exc)
                return {'CANCELLED'}
            return {'INTERFACE'}
        ids = known_versions(bc.active_session(context), root)
        self.expected_ids = ",".join(str(i) for i in ids)
        self.confirmed = False
        self._lines = update.confirm_lines(self.mode, _name(root), len(ids), _where(context))
        return context.window_manager.invoke_props_dialog(self, width=560, title="Write back to 3DCityDB",
                                                          confirm_text=self.mode.title())

    def draw(self, context):
        layout = self.layout
        for i, line in enumerate(getattr(self, "_lines", ()) or ()):
            layout.label(text=line, icon='ERROR' if i == 0 else 'BLANK1')
        for line in _dialog_notes:
            wrapped(layout, line, 'ERROR')
        n = len([t for t in self.expected_ids.split(",") if t.strip()])
        verb = "replace" if self.mode == 'TERMINATE' else "delete"
        layout.prop(self, "confirmed", text=f"Yes, {verb} {n} version{'s' if n != 1 else ''}")
        layout.prop(self, "reload", text="Load the written feature again")

    def build_job(self, context):
        root, ok, reason = status(context)
        if not ok:
            self.report({'ERROR'}, reason)
            return None
        expected: List[int] = []
        if self._needs_confirmation():
            try:
                expected = catalog.validate_feature_ids(t for t in self.expected_ids.split(",") if t.strip())
            except catalog.InvalidId as exc:
                self.report({'ERROR'}, str(exc))
                return None
            if not (self.confirmed and expected):
                self.report({'ERROR'}, f"{self.mode.title()} not confirmed: nothing written")
                return None
        try:
            return update_job(context, root, self.mode, dry_run=self.dry_run, expected_ids=expected,
                              reload=self.reload)
        except Exception as exc:
            return bc._report_start_error(self, exc)


def wrapped(layout, text: str, icon: str) -> None:
    """A long line of a dialog, which has no sidebar to measure."""
    col = layout.column(align=True)
    for i, line in enumerate(textwrap.wrap(text, 88)):
        col.label(text=line, icon=icon if i == 0 else 'BLANK1')


def _where(context) -> str:
    try:
        target, *_ = bc.scene_target(context)
    except Exception:
        return "the scene's 3DCityDB"
    s = target.server
    return f"{s.user}@{s.host}:{s.port}/{target.database}/{target.schema}"


operator_classes = (CGML3_OT_db_update_feature,)
