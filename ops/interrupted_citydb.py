# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
# ops/interrupted_citydb.py
"""A save to 3DCityDB that nobody ended (Blender killed, power, connection lost): one question, two answers.

``update.write_versions`` leaves a record of it (``citydb.interrupted``). ``ask_steps`` is the first step of every job
that writes to a city model and the last one of those that connect to it: when the rows of such a save are still in
the database beside the versions they were to replace, it opens the dialog, and nothing else is written before.
"""

from __future__ import annotations

import os
import time

import bpy
from bpy.props import EnumProperty

from ..citydb import catalog, interrupted, update
from ..common import background_job
from ..shared import export_scope
from ..shared.authoring_core.blender.registry import REGISTRY
from . import browse_citydb as bc

STILL = "A save to this database is still running. Wait a moment and try again. Nothing written"
FIRST = "First decide about the save that was interrupted. Nothing written"
_found = {}   # what the dialog is about: ``_look``'s result and the ``target``


def folder() -> str:
    return os.path.join(bpy.utils.user_resource('CONFIG', path="city_modeler", create=True), "db_writes")


def about(target, profile: str, total: int, prints=()) -> dict:
    """What a record says beside what is needed to end it. ``prints``: ``{objectid: fingerprint}`` of what is saved,
    so that the scene can be told apart later from one with other edits. ``total``: buildings, 0 unknown."""
    s = target.server
    return {"profile": profile, "host": s.host, "port": s.port, "database": target.database, "schema": target.schema,
            "total": total, "prints": dict(prints)}


def _look(target, password):
    """Worker thread: the oldest interrupted save to this city model, or None. Records of ended ones go."""
    from ..citydb import client
    for rec in interrupted.records(folder()):
        if not interrupted.of_model(rec, target.server.port, target.database, target.schema):
            continue
        if interrupted.held(rec["path"]):
            return {"held": True}
        _info, used = client.verify_target(target, password)
        with client.connect(target.server, target.database, used) as conn:
            new = update.unfinished(conn, target.schema, rec["marker"], rec["since"])
            old = update.replaced_rows(conn, target.schema, rec["marker"], [r[0] for r in new], rec["objectids"],
                                       rec["old"]) if new and rec["end"] else []
        if new:
            return {"rec": rec, "new": {r[0]: r[2] for r in new}, "old": old, "used": used}
        if rec.get("host") == target.server.host:   # another server may have a model of the same name
            interrupted.forget(rec["path"])
    return None


def _gone(found) -> set:
    """The buildings the save was to remove. They are still current: the old versions end at the very end."""
    return {oid for _fid, oid in found["old"]} - set(found["new"]) - set(found["rec"]["objectids"])


def _buildings(n: int) -> str:
    return f"{n} building{'s' if n != 1 else ''}"


def question(found) -> list:
    """The lines of the dialog."""
    rec, new = found["rec"], found["new"]
    two = len(set(new) & {oid for _fid, oid in found["old"]})
    n, what = (two, "two versions") if two else (len(new), "been added")
    lines = [f"A save to this database was interrupted: {n} building{'s have' if n != 1 else ' has'} {what}.",
             "It started on " + time.strftime("%Y-%m-%d at %H:%M", time.localtime(rec["time"])) + "."]
    if _gone(found):
        lines.append(f"{_buildings(len(_gone(found)))} you deleted will be removed too when you finish it (ended, kept as history).")
    total = int(rec.get("total") or 0)
    if total > len(new):
        lines.append(f"{len(new)} of {total} buildings were written before it stopped.")
    elif not total:
        lines.append("It may not have got to all buildings: upload again afterwards.")
    return lines


def ask_steps(job, target, password, writing: bool = True):
    """Opens the dialog when a save to ``target`` was interrupted. ``writing``: then this job ends here."""
    if not any(interrupted.of_model(r, target.server.port, target.database, target.schema)
               for r in interrupted.records(folder())):
        return
    try:
        found = yield background_job.in_thread(_look, target, password)
    except Exception as exc:
        if writing:
            raise background_job.JobFailed(f"{bc._error_text(exc).rstrip('.')}. Nothing written") from exc
        return
    if found is None or ("held" in found and not writing):
        return
    if "held" in found:
        raise background_job.JobFailed(STILL)
    _found.clear()
    _found.update(found, target=target)
    if not bpy.app.background:
        bpy.ops.cgml3.db_interrupted('INVOKE_DEFAULT')
    if writing:
        text = f"{FIRST}. {question(found)[0]}"
        job.result('WARNING', text)   # the dialog is the message
        raise background_job.JobFailed(text)


def resolve_job(context, choice: str):
    """The job that ends the interrupted save the dialog asked about, else the one to the scene's city model:
    ``FINISH`` it, or ``TAKE_BACK``."""
    if _found:   # an upload may go to another city model than the scene's
        target, password = _found["target"], _found["used"]
        session = bc.get_session(target)
    else:
        session = bc._session_for_scene(context)
        target, password = session.target, bc._password(session.target)
    finish = choice == 'FINISH'

    def work(found):
        from ..citydb import client
        rec, schema = found["rec"], target.schema
        with client.connect(target.server, target.database, found["used"]) as conn:
            if finish:
                expect = (rec["objectids"], rec["old"]) if rec["objectids"] or rec["old"] else None
                update.swap_versions(conn, schema, rec["marker"], rec["since"], rec["end"], expect,
                                     part=len(found["new"]) < len(rec["objectids"]), ends=rec.get("ends"))
            else:
                update.discard_versions(conn, schema, rec["marker"], rec["since"], stopped=True)
        interrupted.forget(rec["path"])
        if finish and session is not None and session.rows:
            with client.connect(target.server, target.database, found["used"]) as conn:
                return [r for oid in found["new"] for r in catalog.active_versions(conn, schema, oid)]
        return []

    def steps(job):
        try:
            found = yield background_job.in_thread(_look, target, password)
            if found is None:
                job.result('INFO', "No interrupted save to this database")
                return
            if "held" in found:
                raise background_job.JobFailed(STILL)
            yield background_job.last_step("ending the old versions" if finish else "removing the new versions")
            rows = yield background_job.in_thread(work, found)
        except update.DatabaseChanged as exc:
            raise background_job.JobFailed("Somebody else changed one of these buildings since. Choose Take It Back, "
                                           "then commit again. Nothing written") from exc
        except background_job.JobFailed:
            raise
        except Exception as exc:
            raise background_job.JobFailed(bc._error_text(exc)) from exc
        _found.clear()
        yield from _show(job, session, found, rows, finish)

    return background_job.Job("Finishing the interrupted save" if finish else "Taking back the interrupted save", steps,
                              object_mode=True, on_panel=True)


def _show(job, session, found, rows, finish):
    from . import commit_citydb as cc
    rec, new, scene = found["rec"], found["new"], job.scene()
    REGISTRY.mark_dirty()
    if not finish:
        n = len(_gone(found))
        text = ("Taken back: the database is as it was before that save"
                + (f", {_buildings(n)} you deleted {'are' if n != 1 else 'is'} still in it" if n else "")
                + ". Commit again to write your changes")
    else:
        roots = export_scope.top_level_feature_objects(scene)
        same = {}
        for n, (oid, fid) in enumerate(new.items()):
            yield background_job.progress(n, len(new), "buildings compared")
            if oid in roots and rec["prints"].get(oid) == cc.fingerprint(roots[oid]):
                same[oid] = (roots[oid], fid)
        if session is not None:
            session.last_update = {}
            cc.stamp(scene, session, same, own=True)
            gone = _gone(found)
            cc.track(scene, session.path, remove=gone)
            cc.remove_shells(scene, gone)
        if session is not None and session.rows:
            bc.replace_rows(session, [fid for fid, _oid in found["old"]], rows)
        total = int(rec.get("total") or 0)
        text = f"Finished: {len(new)} building{'s are' if len(new) != 1 else ' is'} saved"
        if _gone(found):
            text += f", {len(_gone(found))} removed (ended)"
        if total > len(new):
            text += f", the other {total - len(new)} were not written. Save them again"
    if session is not None:
        session.last_update = {"message": text}
        session.message = text
    job.result('INFO', text)


class CGML3_OT_db_interrupted(background_job.JobOperator, bpy.types.Operator):
    """Decide about a save to the database that was interrupted"""
    bl_idname = "cgml3.db_interrupted"
    bl_label = "Interrupted Save"
    bl_options = {'REGISTER'}

    choice: EnumProperty(name="Choice", options={'SKIP_SAVE'}, items=[
        ('FINISH', "Finish the Save", "Keep the new versions; the old ones end and stay as history"),
        ('TAKE_BACK', "Take It Back", "Remove the new versions; the database is as before the save")])

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=480, title="Interrupted Save", confirm_text="OK")

    def draw(self, context):
        col = self.layout.column(align=True)
        for i, line in enumerate(question(_found) if _found else ()):
            col.label(text=line, icon='ERROR' if i == 0 else 'BLANK1')
        self.layout.prop(self, "choice", expand=True)

    def build_job(self, context):
        try:
            return resolve_job(context, self.choice)
        except Exception as exc:
            return bc._report_start_error(self, exc)


operator_classes = (CGML3_OT_db_interrupted,)
