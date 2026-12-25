# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
# ops/commit_citydb.py
"""Commit the scene's pending changes to 3DCityDB (B84).

The scene is a working copy of the city model picked in 1 · Open. Loading,
editing, adding and deleting objects in Blender never changes the database.
``scan`` compares the scene with what was loaded / committed last
(``citydb.changes``): new, changed, deleted, synced. One commit writes them:

1. Main thread: the new and changed top-level features are exported to one
   temporary CityGML 3.0 file (export scope IDS).
2. Background job: the active rows of every objectid are read. A new feature
   that already exists, or a changed / deleted one whose row is no longer the
   loaded one, is a conflict: nothing is written. Otherwise a preview of
   ``citydb import citygml --import-mode=terminate`` runs (it must replace
   exactly the changed rows), then ``update.write_versions`` writes all of it
   or nothing. Old versions stay in the database as history.
3. Main thread: the written roots get their new feature.id and fingerprint,
   deleted features are no longer tracked, the browse boxes follow.

State: ``scene["cgml3_db_tracked"]`` (JSON ``{city model key: {objectid:
feature id}}``) and ``root["cgml3_db_fingerprint"]``. Unload (browse panel)
removes a feature from the scene *and* from the tracked set, so it is not a
pending delete; deleting the object in Blender is.
"""

from __future__ import annotations

import hashlib
import json
import os
from array import array
from types import SimpleNamespace
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import bpy
from bpy.props import BoolProperty, CollectionProperty, StringProperty

from ..citydb import catalog, changes, losses, update
from ..citydb.changes import CHANGED, DELETED, NEW, Change
from ..common import background_job
from ..shared import export_scope
from ..shared import georef as gr
from ..shared.authoring_core.blender.registry import REGISTRY, scene_fact
from ..shared.object_helpers import children_map, slots_now
from ..shared.writer_texio import missing_textures, no_image_text
from . import browse_citydb as bc
from . import export_gml
from . import interrupted_citydb
from . import update_citydb
from .browse_gml import FEATURE_ID_PROP, SOURCE_KIND_PROP, SOURCE_PATH_PROP, _redraw_views
from ..shared import cityjson_open as co

COMMIT_JOB = "citydb-commit"
NOTHING = "Nothing to commit: the scene matches the database"
NO_MODEL = "Connect and pick a city model first (Open > Database)"
DETAILS = "Details: see the log"   # its name is known once it is written
TRACKED_PROP = "cgml3_db_tracked"
FINGERPRINT_PROP = "cgml3_db_fingerprint"
# bookkeeping of the add-on: never part of what a feature "is"
_SKIP_KEYS = frozenset({SOURCE_KIND_PROP, SOURCE_PATH_PROP, bc.SOURCE_PROFILE_PROP, bc.DB_FEATURE_ID_PROP,
                        bc.OBJECTID_PROP, bc.LOADED_LOD_PROP, FINGERPRINT_PROP,
                        co.SOURCE_PROP, co.FINGERPRINT_PROP})
# CJ-06: the browse preview tags the root (feature id) after the build
_CJ_SKIP_KEYS = _SKIP_KEYS | {FEATURE_ID_PROP}


# --------------------------------------------------------------------------- fingerprint
def _plain(value):
    if hasattr(value, "to_dict"):
        return json.dumps(value.to_dict(), sort_keys=True, default=str)
    if hasattr(value, "to_list"):
        return value.to_list()
    return value


def _props(idblock, skip=_SKIP_KEYS) -> bytes:
    return repr(sorted((k, _plain(v)) for k, v in idblock.items() if k not in skip)).encode()


def cityjson_fingerprint(root, kids=None) -> str:
    """``fingerprint`` for save into a CityJSON source (CJ-06)."""
    return fingerprint(root, _CJ_SKIP_KEYS, kids)


def _tree(root, kids=None) -> list:
    """``root`` and everything below it; ``kids``: the ``children_map`` of a scan over many roots."""
    kids = children_map() if kids is None else kids
    out = [root]
    for o in out:
        out.extend(kids.get(o, ()))
    return out


def fingerprint(root, skip=_SKIP_KEYS, kids=None) -> str:
    """Hash of what the exporter reads from ``root`` and its children: names, transforms,
    custom properties, mesh geometry, materials.

    shortcut: UV layers and image textures are not hashed, a texture-only edit is not seen
    as a change; add them when textures are edited in Blender.
    """
    h = hashlib.sha1()
    for o in sorted(_tree(root, kids), key=lambda o: o.name):
        h.update(o.name.encode())
        h.update(repr([round(v, 5) for row in o.matrix_world for v in row]).encode())
        h.update(_props(o, skip))
        me = o.data if o.type == 'MESH' else None
        if me is None:
            continue
        for seq, attr, code, width in ((me.vertices, "co", 'f', 3), (me.loops, "vertex_index", 'i', 1),
                                       (me.polygons, "loop_total", 'i', 1),
                                       (me.polygons, "material_index", 'i', 1)):
            buf = array(code, bytes(array(code).itemsize * len(seq) * width))
            seq.foreach_get(attr, buf)
            h.update(buf.tobytes())
        h.update(_props(me, skip))
        for m in slots_now(me):
            if m is not None:
                h.update(m.name.encode())
                h.update(repr([round(c, 4) for c in m.diffuse_color]).encode())
                h.update(_props(m, skip))
    return h.hexdigest()


# --------------------------------------------------------------------------- tracked set
def _all_tracked(scene) -> Dict[str, Dict[str, int]]:
    try:
        data = json.loads(scene.get(TRACKED_PROP) or "{}")
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def tracked(scene, path: str) -> Dict[str, int]:
    return {str(k): int(v) for k, v in _all_tracked(scene).get(path, {}).items()}


def track(scene, path: str, add: Mapping[str, int] = (), remove: Iterable[str] = ()) -> None:
    data = _all_tracked(scene)
    entry = dict(data.get(path, {}))
    for oid in remove:
        entry.pop(oid, None)
    entry.update({str(k): int(v) for k, v in dict(add).items()})
    if entry:
        data[path] = entry
    else:
        data.pop(path, None)
    scene[TRACKED_PROP] = json.dumps(data, sort_keys=True)
    REGISTRY.mark_dirty()  # a custom property sends no depsgraph update: the panel compares again


def forget(roots) -> set:
    """Unload (file or 3DCityDB browse): the roots leave every working copy they are in, so neither the
    commit nor save into the CityJSON source counts them as deleted. A CityJSON building that was
    committed is in both (CJ-04). Returns the session paths whose boxes must follow."""
    scene, paths = bpy.context.scene, set()
    for r in roots:
        if r.get(SOURCE_KIND_PROP) == "citydb":
            path, oid = str(r.get(SOURCE_PATH_PROP)), str(r.get(bc.OBJECTID_PROP))
            paths.add(path)
            track(scene, path, remove=[oid])
            settled(next((s for s in bc.sessions() if s.path == path), None), [oid])
        if r.get(co.SOURCE_PROP):
            paths.add(str(r[co.SOURCE_PROP]))
            co.track_loaded(gr.world(), str(r[co.SOURCE_PROP]), remove=[str(r.get("gml_id"))])
    return paths


def refresh_boxes(paths) -> None:
    """Browse boxes of the other working copy after an Unload: the building shows as not loaded."""
    from . import browse_gml
    for p in paths:
        s = browse_gml.get_session(p)
        if s is not None:
            (bc._refresh_loaded if s.kind == "citydb" else browse_gml._refresh_loaded)(s)
            browse_gml.write_proxy_states(s)


def settled(session, objectids: Iterable[str]) -> None:
    """A conflict the user was told about is over: the building was loaded, written or unloaded."""
    if session is None:
        return
    session.newer.difference_update(objectids)
    conflicts = session.last_update.get("conflicts")
    for oid in objectids:
        session.accepted.pop(oid, None)
        if conflicts:
            conflicts.pop(oid, None)
            if not conflicts:
                session.last_update = {}


def stamp(scene, session, roots: Mapping[str, Tuple[object, int]], own: bool = False, prints: Mapping[str, str] = {}) -> None:
    """``{objectid: (root object or None, feature id)}`` is in the database as it is in the scene now.
    ``own``: this Blender wrote it, which holds after Ctrl+Z too. ``prints``: fingerprints known already."""
    bpy.context.view_layer.update()  # matrix_world of freshly built objects
    settled(session, roots)
    if own:
        session.accepted.update((oid, [fid]) for oid, (_obj, fid) in roots.items())
    for oid, (obj, fid) in roots.items():
        if obj is None:
            continue
        obj[SOURCE_KIND_PROP] = "citydb"
        obj[SOURCE_PATH_PROP] = session.path
        obj[bc.SOURCE_PROFILE_PROP] = session.profile
        obj[bc.DB_FEATURE_ID_PROP] = fid if fid < 2 ** 31 else str(fid)
        obj[bc.OBJECTID_PROP] = oid
        obj[FINGERPRINT_PROP] = prints.get(oid) or fingerprint(obj)
    track(scene, session.path, add={oid: fid for oid, (_obj, fid) in roots.items()})


# --------------------------------------------------------------------------- scan
def is_shell(root, kids=None) -> bool:
    """Every surface was deleted in Blender: only the invisible root is left. That is a deleted
    building (the writers refuse to export it)."""
    return not any(o.type == 'MESH' and len(o.data.polygons) for o in _tree(root, kids))


def remove_shells(scene, objectids: Iterable[str]) -> None:
    roots, kids = export_scope.top_level_feature_objects(scene), children_map()
    found = [roots[oid] for oid in objectids if oid in roots]
    bc._remove_objects([root for root in found if is_shell(root, kids)])


def scan(context) -> Optional[Tuple[str, List[Change]]]:
    """``(city model key, changes)`` of the scene, or None when no city model is picked."""
    path = update_citydb._scene_key(context)
    if not path:
        return None
    steps = scan_steps(context.scene, path)
    while True:
        try:
            next(steps)
        except StopIteration as end:
            return path, end.value


def scan_steps(scene, path: str):
    """The changes of the scene against the city model ``path``, a step per building."""
    known = tracked(scene, path)
    session = next((s for s in bc.sessions() if s.path == path), None)
    feats: Dict[str, Tuple[str, bool]] = {}
    kids = children_map()
    objs = export_scope.top_level_feature_objects(scene)
    for n, (gid, obj) in enumerate(objs.items()):
        yield background_job.progress(n, len(objs), "buildings compared")
        if (gid not in known and obj.get(SOURCE_KIND_PROP) == "citydb" and obj.get(SOURCE_PATH_PROP) == path
                and obj.get(bc.OBJECTID_PROP) == gid):
            # loaded before B84: the feature id is on the object, no fingerprint -> "changed"
            try:
                known[gid] = int(obj.get(bc.DB_FEATURE_ID_PROP) or 0)
            except (TypeError, ValueError):
                known[gid] = 0
        if is_shell(obj, kids):
            continue
        # Ctrl+Z went back behind a commit: what is loaded is not the current version any more
        old = session is not None and gid in known and known[gid] not in session.accepted.get(gid, [known[gid]])
        feats[gid] = (obj.name, gid in known and not old and obj.get(FINGERPRINT_PROP) == fingerprint(obj, kids=kids))
    return changes.classify(feats, known)


def scan_cached(context):
    """``scan`` for panel drawing: again only when the scene or the picked city model changed."""
    return scene_fact(context, ("commit scan", update_citydb._scene_key(context)), lambda: scan(context))


def twins_cached(context) -> List[str]:
    """What to say about buildings that share an id, for panel drawing."""
    return scene_fact(context, "same ids", lambda: [export_scope.same_id_text(gid, objs) for gid, objs
                                                    in export_scope.same_ids(context.scene).items()])


def features_shown(context) -> Dict[str, Tuple[str, str]]:
    """``{object name: (gml:id, feature type)}`` of the top-level features, for panel drawing."""
    return scene_fact(context, "top-level features", lambda: {
        o.name: (gid, export_scope._feature_name(o))
        for gid, o in export_scope.top_level_feature_objects(context.scene).items()})


def selected_shown(context) -> List[str]:
    """gml:ids of the selected features, for panel drawing."""
    return scene_fact(context, "selected features", lambda: export_scope.scope_ids(context.selected_objects))


# --------------------------------------------------------------------------- job
def commit_job(context, objectids: Optional[Iterable[str]] = None):
    """The job that writes the pending changes (all, or those of ``objectids``).

    Raises ``RuntimeError`` / ``CityDBError`` before it starts.
    """
    if not update_citydb._scene_key(context):
        raise RuntimeError(NO_MODEL)
    only = None if objectids is None else set(objectids)
    session = bc._session_for_scene(context)
    bc.check_same_crs(bc.world_crs(), session.srid)
    target = session.target
    password = bc._password(target)
    prefs = bc._tool_prefs(context)

    def steps(job):
        yield from interrupted_citydb.ask_steps(job, target, password)
        found = yield from scan_steps(job.scene(), session.path)
        todo = [c for c in changes.pending(found) if only is None or c.objectid in only]
        refuse_same_ids(job.scene(), only)
        if not todo:
            text = yield from nothing_steps(job, session, target, password)
            job.result('ERROR', text)
            raise background_job.JobFailed(text)
        job.title = (f"Saving to database: {changes.summary(todo).replace(' · ', ', ')} "
                     f"building{'s' if len(todo) != 1 else ''}")
        yield from _write_steps(job, session, target, password, prefs, todo)

    return background_job.Job("Saving to database", steps, name=COMMIT_JOB, object_mode=True, on_panel=True)


def refuse_same_ids(scene, only=None) -> None:
    """Which of two buildings with one id is the one in the database? Nobody but the user knows."""
    for gid, objs in export_scope.same_ids(scene).items():
        if only is None or gid in only:
            raise background_job.JobFailed(f"{export_scope.same_id_text(gid, objs)}. Nothing written")


def current(target, password, objectids: Iterable[str]) -> Dict[str, List[int]]:
    """Worker thread: ``{objectid: feature ids}`` of the current versions the database has."""
    from ..citydb import client
    _info, used = client.verify_target(target, password)
    out: Dict[str, List[int]] = {}
    with client.connect(target.server, target.database, used) as conn:
        for fid, oid in update.replaced_rows(conn, target.schema, "", list(objectids), (), ()):
            out.setdefault(oid, []).append(fid)
    return out


def nothing_steps(job, session, target, password):
    """Nothing differs from what was loaded. What to say depends on whether the database still has that."""
    known = tracked(job.scene(), session.path)
    if not known:
        return NOTHING
    try:
        live = yield background_job.in_thread(current, target, password, known)
    except Exception as exc:
        raise background_job.JobFailed(f"Nothing in the scene changed. {bc._error_text(exc)}") from exc
    gone = len(set(known) - set(live))
    session.newer = {oid for oid, ids in live.items() if ids != [known[oid]]}
    REGISTRY.mark_dirty()
    n = len(session.newer)
    if not n and not gone:
        return NOTHING
    out = ["Nothing to commit"]
    if n:
        out.append(f"{n} building{'s are' if n != 1 else ' is'} newer in the database than in this scene: "
                   f"load {'them' if n != 1 else 'it'} again")
    if gone:
        out.append(f"{gone} building{'s are' if gone != 1 else ' is'} no longer in the database")
    return ". ".join(out)


def compare_steps(job, target, password, changed: List[str], opt=None):
    """``{objectid: [what]}``: what the new versions of the ``changed`` buildings will not have although the current ones
    in the database have it. With ``opt`` (export options) of what they write, and ``changed`` gets the current rows:
    ``{objectid: feature ids}``."""
    from ..citydb import client
    path = os.path.join(job.temp_dir(), "compare.gml")
    scope = opt or export_gml.options(scope='IDS', scope_gml_ids=",".join(changed), textures=True, xsd=False)

    def work():
        live = current(target, password, changed or losses.in_file(path))
        if opt is not None:
            changed.update(live)
        _info, used = client.verify_target(target, password)
        with client.connect(target.server, target.database, used) as conn:
            return lost_in(conn, target.schema, path, live)

    if not changed and opt is None:
        return {}
    # not kept: the ids are for this file only
    with export_gml.new_ids(keep=False) as ids:
        yield from export_gml.write_gml_steps(job, scope, path, ids, target="db", record=False)
        job.set_progress(0, 0, "comparing with the database")
        return (yield background_job.in_thread(work))


def lost_in(conn, schema: str, path: str, live: Mapping[str, Sequence[int]]) -> Dict[str, List[str]]:
    """``{objectid: what the file does not have}`` against the newest of the ``live`` rows."""
    old = losses.in_database(conn, schema, {oid: max(have) for oid, have in live.items() if have})
    new = losses.in_file(path) if old else {}
    return {oid: losses.lost(old[oid], new[oid]) for oid in old if oid in new}


def conflict_failed(session, why: Mapping[str, str], live: Mapping[str, Sequence[int]]) -> background_job.JobFailed:
    """The refusal of a write to buildings somebody else changed; the Save tab offers the choices. ``session``: None when
    it is not the scene's city model."""
    if session is not None:
        session.last_update["conflicts"] = {oid: {"why": text, "ids": list(live.get(oid, ()))} for oid, text in why.items()}
    return background_job.JobFailed(f"{len(why)} of the buildings changed in the database too"
                                    + (" (see the Save tab)" if session is not None else "") + ". Nothing written")


def _write_steps(job, session, target, password, prefs, todo):
    """Export ``todo``, ask the database, write."""
    from ..citydb import client

    write = [c for c in todo if c.kind in (NEW, CHANGED)]
    write_ids = [c.objectid for c in write]

    path = os.path.join(job.temp_dir(), "commit.gml")
    opt = export_gml.options(srs_name=f"EPSG:{session.srid}" if session.srid else "", scope='IDS',
                             scope_gml_ids=",".join(write_ids), textures=True)
    prints: Dict[str, str] = {}   # {objectid: fingerprint} of what is exported
    notes = []   # what the result line says about the export
    print(f"[CityDB Commit] {session.label}: {changes.summary(todo)}")

    conn_kw = dict(host=target.server.host, port=str(target.server.port), db=target.database,
                   user=target.server.user, password=password, db_schema=target.schema,
                   sslmode=target.server.sslmode)

    def versions(used):
        with client.connect(target.server, target.database, used) as conn:
            return {c.objectid: catalog.active_versions(conn, target.schema, c.objectid) for c in todo}

    def on_output(_line):
        """Reading the output line by line is what makes it cancellable; the lines go to the log only."""

    def preview():
        """What the database would do; it writes nothing and may be cancelled."""
        from .citydb_cli import CityDBTool
        info, used = client.verify_target(target, password)
        bc.check_same_crs(crs, info.srid if info is not None else 0)
        before = versions(used)
        live = {oid: [r.id for r in rows] for oid, rows in before.items()}
        result = {"before": before, "log": "", "used": used, "tool": CityDBTool(prefs),
                  "conflicts": changes.conflicts(todo, live, session.accepted), "live": live}
        if result["conflicts"] or not write:
            return result
        job.set_progress(0, 0, "checking what would change")
        with client.connect(target.server, target.database, used) as conn:
            result["lost"] = lost_in(conn, target.schema, path, {oid: live[oid] for oid in write_ids})
        ok, log = result["tool"].import_citygml_to_db(
            path, **conn_kw, **update.import_options('TERMINATE', preview=True), on_output=on_output,
            cancelled=job.cancelled)
        result["log"] = log
        report = update.parse_import_log(log)
        replaced = sum(len(before[c.objectid]) for c in write)
        if not ok:
            result["problem"] = update.failed_check(log, write_ids) + DETAILS
        elif report.duplicates != replaced:
            result["problem"] = (f"The database would replace {report.duplicates} building"
                                 f"{'s' if report.duplicates != 1 else ''} instead of {replaced}. Nothing written")
        elif report.problems:
            result["problem"] = f"The database reports: {report.problems[0]}. Nothing written"
        return result

    def commit(result):
        problem, log, _done = update.write_versions(
            result["tool"], path if write else "", conn_kw,
            lambda: client.connect(target.server, target.database, result["used"]), target.schema,
            update.import_options('TERMINATE', preview=False), end="terminate",
            expect=(write_ids, [r.id for rows in result["before"].values() for r in rows]), on_output=on_output,
            closing=job.closing.is_set, folder=folder, about=interrupted_citydb.about(
                target, session.profile, len(write_ids), prints))
        result["log"] += "\n" + log
        if problem:
            result["problem"] = f"{problem}; nothing written. {DETAILS}"
            return
        result["after"] = versions(result["used"])

    def export(job, ids):
        try:
            export_gml.preflight()
            rec = yield from export_gml.write_gml_steps(job, opt, path, ids, target="db")
        except background_job.JobCancelled:
            raise
        except Exception as exc:
            raise background_job.JobFailed(f"Export failed: {exc}") from exc
        problem = yield background_job.in_thread(changes.export_problem, path, write_ids)
        if problem is not None:
            raise background_job.JobFailed(problem)
        if opt.xsd:
            yield from export_gml.xsd_steps(job, path, opt, rec, free=False)
        notes.extend(filter(None, (rec["geometry_skipped"] and export_scope.skipped_text(rec["geometry_skipped"]),
                                   no_image_text(n for oid, n in missing_textures(job.scene()).items() if oid in write_ids),
                                   export_gml.xsd_warning(rec))))
        roots, kids = export_scope.top_level_feature_objects(job.scene()), children_map()
        for n, oid in enumerate(write_ids):   # after the export, which gives new parts their id
            yield background_job.progress(n, len(write_ids), "buildings noted")
            prints[oid] = fingerprint(roots[oid], kids=kids)

    crs, folder = bc.world_crs(), interrupted_citydb.folder()

    def steps():
        with update_citydb.recorded(job, session, commit=True):
            for c in todo:
                update.validate_objectid(c.objectid)
            # not free waits: an edit made meanwhile would be stamped below as if it had been written
            with export_gml.new_ids() as ids:
                if write:
                    yield from export(job, ids)
                result = yield background_job.in_thread(preview)
            try:
                if not result["conflicts"] and "problem" not in result:
                    yield background_job.last_step("saving to the database")
                    yield background_job.in_thread(commit, result)
            finally:
                if result["log"]:
                    from ..shared.export_helpers import log_text_to_blender
                    log = log_text_to_blender("citydb_commit", result["log"])
                    if "problem" in result:
                        result["problem"] = result["problem"].replace(DETAILS, f"Details: Text Editor > {log}")
            show(job, result)

    def show(job, result):
        REGISTRY.mark_dirty()
        if result["conflicts"]:
            raise conflict_failed(session, result["conflicts"], result["live"])
        if "after" not in result:
            raise background_job.JobFailed(result["problem"])
        scene = job.scene()
        roots = export_scope.top_level_feature_objects(scene)
        done = {NEW: 0, CHANGED: 0, DELETED: 0}
        stamps: Dict[str, Tuple[object, int]] = {}
        untrack: List[str] = []
        old_ids: List[int] = []
        new_rows = []
        for c in todo:
            rows = result["after"].get(c.objectid, [])
            was = [r.id for r in result["before"][c.objectid]]
            if c.kind == DELETED:
                if not rows:
                    untrack.append(c.objectid)
                    old_ids += was
                    done[DELETED] += 1
            elif rows:
                row = max(rows, key=lambda r: r.id)
                stamps[c.objectid] = (roots.get(c.objectid), row.id)
                old_ids += was
                new_rows.append(row)
                done[c.kind] += 1
        stamp(scene, session, stamps, own=True, prints=prints)
        track(scene, session.path, remove=untrack)
        remove_shells(scene, untrack)
        if session.rows:
            bc.replace_rows(session, old_ids, new_rows)
        session.last_update.update(done=dict(done), written=True)
        text = (f"Committed to {session.label}: {done[NEW]} added, {done[CHANGED]} updated, "
                f"{done[DELETED]} removed")
        text = " · ".join(filter(None, [text, losses.short([(c.objectid, result.get("lost", {}).get(c.objectid, ()))
                                                            for c in write]), *notes]))
        session.message = text
        job.result('WARNING' if any("format warning" in n or "a texture" in n for n in notes) else 'INFO', text)

    yield from steps()


# --------------------------------------------------------------------------- upload (Export to 3DCityDB)
def upload_session(context, target):
    """The session of the city model an upload goes to, None when it is neither the scene's nor browsed."""
    if update_citydb._scene_key(context) == bc.target_key(target):
        return bc._session_for_scene(context)
    return bc.get_session(target)


def refuse_replacing(scene, target, session, live: Mapping[str, Sequence[int]], written: Iterable[str]) -> None:
    """The rule of a commit for those of ``written`` that were loaded from this city model: only what was loaded, or what
    the user said, is replaced. ``live``: the current feature ids."""
    known = tracked(scene, bc.target_key(target))
    why = changes.conflicts([Change(CHANGED, oid, known[oid]) for oid in written if oid in known], live,
                            session.accepted if session is not None else {})
    if why:
        raise conflict_failed(session, why, live)


def upload_notes(job, target, password, session, opt, end: str, filtered: bool):
    """The lines about what an upload with ``opt`` replaces. Nothing is written."""
    live: Dict[str, List[int]] = {}
    try:
        lost = yield from compare_steps(job, target, password, live, SimpleNamespace(
            **{**vars(opt), "citygml_version": '3.0', "textures": True, "xsd": False}))
    except (background_job.JobCancelled, background_job.JobFailed):
        raise
    except Exception as exc:
        raise background_job.JobFailed(str(exc) if isinstance(exc, ValueError) else bc._error_text(exc)) from exc
    refuse_replacing(job.scene(), target, session, live, live)
    n = sum(map(len, live.values()))
    if not n:
        return ["Nothing in the database has one of these ids: no version is replaced."]
    lines = [f"{'Up to ' if filtered else ''}{n} current version{'s' if n != 1 else ''} in the database will be "
             + ("deleted for good." if end == "delete" else "ended (they stay as history)."),
             *losses.lines(list(lost.items()), kept=end != "delete")]
    if opt.citygml_version == '2.0':
        lines.append("The upload is CityGML 2.0, which may keep less than this.")
    no_image = no_image_text(name for oid, name in missing_textures(job.scene()).items() if oid in live)
    return lines + ([no_image] if no_image else [])


def uploaded(scene, target, session, prints: Mapping[str, str], before: Mapping[str, Sequence[int]],
             after: Mapping[str, Sequence[int]]) -> None:
    """What was loaded from this city model and written again is the current version now, as after a commit."""
    roots = export_scope.top_level_feature_objects(scene)
    done = {oid: (roots[oid], ids[0]) for oid, ids in after.items()
            if oid in prints and oid in roots and len(ids) == 1 and list(ids) != list(before.get(oid, ()))}
    if session is not None and done:
        stamp(scene, session, done, own=True, prints=prints)
        REGISTRY.mark_dirty()


def list_job(context, ids: Optional[Iterable[str]]):
    """The job that fills the list of the commit dialog and opens it. Nothing is written."""
    only = None if ids is None else set(ids)
    session = bc._session_for_scene(context)
    path, target, password = session.path, session.target, bc._password(session.target)
    bc.check_same_crs(bc.world_crs(), session.srid)

    def steps(job):
        yield from interrupted_citydb.ask_steps(job, target, password)
        found = yield from scan_steps(job.scene(), path)
        todo = [c for c in changes.pending(found) if only is None or c.objectid in only]
        refuse_same_ids(job.scene(), only)
        if not todo:
            text = yield from nothing_steps(job, session, target, password)
            job.result('INFO' if text == NOTHING else 'WARNING', text)
            return
        try:
            lost = yield from compare_steps(job, target, password, [
                c.objectid for c in todo if c.kind == CHANGED or c.kind == NEW and c.objectid in session.accepted])
        except (background_job.JobCancelled, background_job.JobFailed):
            raise
        except ValueError as exc:   # the export refuses
            raise background_job.JobFailed(str(exc)) from exc
        except Exception as exc:
            raise background_job.JobFailed(bc._error_text(exc)) from exc
        no_image = missing_textures(job.scene())
        items = bpy.context.window_manager.cgml3_db_commit_items
        items.clear()
        for c in sorted(todo, key=lambda c: (changes.PENDING.index(c.kind), c.name or c.objectid)):
            item = items.add()
            item.objectid, item.kind = c.objectid, c.kind
            item.label = c.objectid if c.name in ("", c.objectid) else f"{c.name}  ({c.objectid})"
            item.lost, item.no_image = json.dumps(lost.get(c.objectid, [])), c.objectid in no_image
        bpy.ops.cgml3.db_commit('INVOKE_DEFAULT', from_dialog=True)

    return background_job.Job("Comparing the scene with the database", steps, undo=False, object_mode=True)


# --------------------------------------------------------------------------- operators
class CGML3_DBChangeItem(bpy.types.PropertyGroup):
    objectid: StringProperty()
    kind: StringProperty()
    label: StringProperty()
    lost: StringProperty(default="[]")      # JSON list: what the new version will not have (``citydb.losses``)
    no_image: BoolProperty()                # a texture image is missing
    include: BoolProperty(name="Commit", default=True, description="Write this change to the database")


_ICONS = {NEW: 'ADD', CHANGED: 'GREASEPENCIL', DELETED: 'TRASH', changes.SYNCED: 'CHECKMARK'}


class CGML3_OT_db_commit(background_job.JobOperator, bpy.types.Operator):
    """Write the pending changes of the scene to the 3DCityDB city model. Nothing reaches the database before"""
    bl_idname = "cgml3.db_commit"
    bl_label = "Commit to 3DCityDB"
    bl_options = {'REGISTER'}

    objectids: StringProperty(name="Object ids", default="", options={'SKIP_SAVE'},
                              description="Comma-separated gml:ids to commit (empty: every pending change)")
    only_selected: BoolProperty(name="Selected only", default=False, options={'SKIP_SAVE'},
                                description="Commit only the changes of the selected buildings")
    from_dialog: BoolProperty(default=False, options={'SKIP_SAVE', 'HIDDEN'})

    def _ids(self, context) -> Optional[List[str]]:
        if self.from_dialog:
            return [i.objectid for i in context.window_manager.cgml3_db_commit_items if i.include]
        if self.only_selected:
            return export_scope.scope_ids(context.selected_objects)
        return export_scope.parse_ids(self.objectids) or None

    def invoke(self, context, event):
        if not self.from_dialog:   # the comparison takes a while with many buildings: it opens the dialog when done
            if not update_citydb._scene_key(context):
                self.report({'ERROR'}, NO_MODEL)
                return {'CANCELLED'}
            try:
                background_job.start(list_job(context, self._ids(context)))
            except Exception as exc:
                bc._report_start_error(self, exc)
                return {'CANCELLED'}
            return {'INTERFACE'}
        return context.window_manager.invoke_props_dialog(self, width=520, title="Commit to 3DCityDB",
                                                          confirm_text="Commit")

    def draw(self, context):
        layout = self.layout
        layout.label(text=f"To: {update_citydb._where(context)}", icon='NETWORK_DRIVE')
        col = layout.column(align=True)
        kind = None
        for item in context.window_manager.cgml3_db_commit_items:
            if item.kind != kind:
                kind = item.kind
                col.separator()
                col.label(text={NEW: "Add to the database", CHANGED: "Replace in the database",
                                DELETED: "Remove from the database"}[kind], icon=_ICONS[kind])
            col.prop(item, "include", text=item.label)
        chosen = [i for i in context.window_manager.cgml3_db_commit_items if i.include]
        for line in (*losses.lines([(i.objectid, json.loads(i.lost)) for i in chosen if i.kind != DELETED]),
                     no_image_text(i.objectid for i in chosen if i.no_image)):
            update_citydb.wrapped(layout, line, 'ERROR')
        layout.label(text="Replaced and removed versions stay in the database as history (terminated).",
                     icon='INFO')

    def build_job(self, context):
        ids = self._ids(context)
        if ids is not None and not ids:
            self.report({'WARNING'}, "Nothing chosen: nothing written")
            return None
        try:
            return commit_job(context, ids)
        except Exception as exc:
            return bc._report_start_error(self, exc)


class CGML3_OT_db_keep(bpy.types.Operator):
    """Keep the features deleted in Blender in the database: they are no longer a pending delete"""
    bl_idname = "cgml3.db_keep"
    bl_label = "Keep in Database"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        found = scan(context)
        gone = [c.objectid for c in (found[1] if found else ()) if c.kind == DELETED]
        if not gone:
            self.report({'INFO'}, "No deleted features")
            return {'CANCELLED'}
        track(context.scene, found[0], remove=gone)
        remove_shells(context.scene, gone)
        self.report({'INFO'}, f"{len(gone)} feature(s) stay in the database (load them again in Open > Database)")
        return {'FINISHED'}


class CGML3_OT_db_resolve(bpy.types.Operator):
    """Keep my version: the next commit replaces what the database has of this feature with the scene's"""
    bl_idname = "cgml3.db_resolve"
    bl_label = "Keep My Version"
    bl_options = {'REGISTER', 'UNDO'}

    objectid: StringProperty(options={'SKIP_SAVE'})

    def execute(self, context):
        session = bc.active_session(context)
        conflicts = session.last_update.get("conflicts", {}) if session is not None else {}
        entry = conflicts.get(self.objectid)
        if entry is None:
            self.report({'ERROR'}, "No conflict known for this feature; commit again")
            return {'CANCELLED'}
        ids = entry["ids"]
        session.accepted[self.objectid] = ids   # more than one after a connection that broke while saving
        root = export_scope.top_level_feature_objects(context.scene).get(self.objectid)
        if ids:  # the database row becomes the base; no fingerprint -> "changed"
            track(context.scene, session.path, add={self.objectid: ids[0]})
            if root is not None and FINGERPRINT_PROP in root:
                del root[FINGERPRINT_PROP]
        else:  # gone in the database: commit it as new, or forget the delete
            track(context.scene, session.path, remove=[self.objectid])
            if root is not None and root.get(SOURCE_KIND_PROP) == "citydb":
                del root[SOURCE_KIND_PROP]
        del conflicts[self.objectid]
        _redraw_views()
        return {'FINISHED'}


property_classes = (CGML3_DBChangeItem,)
operator_classes = (CGML3_OT_db_commit, CGML3_OT_db_keep, CGML3_OT_db_resolve)


def register():
    bpy.types.WindowManager.cgml3_db_commit_items = CollectionProperty(type=CGML3_DBChangeItem,
                                                                       options={'SKIP_SAVE'})


def unregister():
    try:
        del bpy.types.WindowManager.cgml3_db_commit_items
    except AttributeError:
        pass
