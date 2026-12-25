# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
"""The database jobs in a window against the real local 3DCityDB v5: what the user reads, how long the window stands
still, what is in the database afterwards (asked with SQL), also after Esc, a conflict and a write that breaks.

Works in its own schemas ``db_live`` (S.gml, 300 buildings) and ``db_live_up``, dropped at the end. Skips when
CITYDB_PASSWORD / CGML3_TEST_DB_PASSWORD is not set or the port is closed. Prints one ``TIME`` line per job."""
import glob
import os
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
from contextlib import contextmanager

import bpy

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", "..", ".."))
sys.path[:0] = [HERE, os.path.join(HERE, "..")]
from harness import addon, check, key, main, view  # noqa: E402
import scene_dump as sd  # noqa: E402

SECRET = os.environ.get("CGML3_TEST_DB_PASSWORD") or os.environ.get("CITYDB_PASSWORD", "")
HOST, PORT, USER, CONTAINER = "127.0.0.1", 55433, "citydb", "citydb-v5-dev"
LIVE, UP = "db_live", "db_live_up"
EXTENT = (564000.0, 5933000.0, 568000.0, 5938000.0)
SMALL = os.path.join(ROOT, "..", "citydb-v5", "data", "buildings_lod2_citygml_3_0.gml")
GAP_S = float(os.environ.get("CITY_MODELER_GAP_LIMIT", 0.25))
LAST_S = 2.0
MANY = 120   # changed buildings in one commit: more than citydb-tool would write in one small batch
NOTES, DRAWS, SAID = [], [], []
JARGON = ("citydb-tool", "Traceback", "[INFO]", "[ERROR]", "Exception", "job", "tick")


# --------------------------------------------------------------------------- the database, not through the add-on
def psql(sql, schema=""):
    p = subprocess.run(["docker", "exec", "-i", *(["-w", "/3dcitydb"] if schema else []), CONTAINER, "psql", "-qtA",
                        "-v", "ON_ERROR_STOP=1", "-U", USER, "-d", "citydb",
                        *(["-v", f"schema_name={schema}", "-f", sql] if schema else ["-c", sql])],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert p.returncode == 0, (p.stdout + p.stderr)[-600:]
    return p.stdout.strip()


def rows(objectid, schema=LIVE):
    """[(feature id, terminated)]"""
    out = psql(f"SELECT id, termination_date IS NOT NULL FROM {schema}.feature WHERE objectid = '{objectid}' ORDER BY id")
    return [(int(a), b == "t") for a, b in (line.split("|") for line in out.splitlines())]


def buildings(schema=LIVE):
    """Current buildings."""
    return int(psql(f"SELECT count(*) FROM {schema}.feature f JOIN {schema}.objectclass c ON c.id = f.objectclass_id "
                    "WHERE c.classname = 'Building' AND f.termination_date IS NULL"))


def checksum(schema=LIVE):
    return psql("SELECT md5(" + " || ".join(
        f"coalesce((SELECT string_agg(t::text, '|' ORDER BY id) FROM {schema}.{t} t), '')"
        for t in ("feature", "property", "geometry_data", "appearance", "surface_data", "tex_image", "address", "implicit_geometry")) + ")")


def refuse(when, schema=LIVE):
    """The database refuses one row, as it would with a broken connection or a full disk in the middle."""
    psql(f"CREATE FUNCTION {schema}.stop_here() RETURNS trigger LANGUAGE plpgsql AS "
         f"$$ BEGIN RAISE EXCEPTION 'stopped by the test'; END $$; CREATE TRIGGER stop_here BEFORE {when.split()[0]} ON "
         f"{schema}.feature FOR EACH ROW WHEN ({when.split(' ', 1)[1]}) EXECUTE FUNCTION {schema}.stop_here()")


def accept(schema=LIVE):
    psql(f"DROP FUNCTION {schema}.stop_here() CASCADE")


# --------------------------------------------------------------------------- the window
def drawn():
    job = bj.running()
    DRAWS.append((time.perf_counter(), None if job is None else job.last))


def beat():
    """Ask for a frame all the time, so a long time without one is a window that stands still."""
    if bj.running() is not None:
        bj.tag_redraw_all()
    return 0.02


def press(idname, dialog=False, **kw):
    """The button as if its dialog had just been confirmed (``dialog``: the button itself)."""
    cat, name = idname.split(".")
    op = getattr(getattr(bpy.ops, cat), name)
    rna = getattr(bpy.types, op.idname())
    own = rna.__dict__.get("invoke")
    if own and not dialog:
        rna.invoke = lambda self, context, event: self.execute(context)
    try:
        with view():
            try:
                op('INVOKE_DEFAULT', **kw)
            except RuntimeError as exc:   # refused before anything started
                NOTES.append(('ERROR', str(exc).strip()))
    finally:
        if own and not dialog:
            rna.invoke = own


def go(label, idname, esc=None, words=(), level='INFO', limit=GAP_S, **kw):
    """Press the button and wait for the end. ``esc(job)``: when the user presses Esc. ``words``: in the result."""
    NOTES.clear()
    t0 = time.perf_counter()
    press(idname, **kw)
    started = time.perf_counter() - t0
    seen, pressed, end = [], None, t0 + 240
    while bj.running() is not None:
        assert time.perf_counter() < end, f"stuck: {bj.status_text()}"
        text = bj.status_text()
        if text and text not in seen:
            seen.append(text)
        if esc is not None and pressed is None and esc(bj.running()):
            pressed = time.perf_counter()
            yield from key('ESC')
        yield 0.02
    t1 = time.perf_counter()
    yield 0.2
    gap, last, before, state = 0.0, 0.0, t0, False
    for t, s in [d for d in DRAWS if t0 <= d[0] <= t1] + [(t1, None)]:
        if state:   # announced in the frame the wait began with
            last = max(last, t - before)
        else:
            gap = max(gap, t - before)
        before, state = t, state if s is None else s
    said = " / ".join(f"{lv}: {tx}" for lv, tx in NOTES)
    SAID.extend([*seen, said])
    print(f"TIME {label}: {t1 - t0:.2f} s, pressing the button {started * 1000:.0f} ms, longest without a frame "
          f"{gap * 1000:.0f} ms, after the last step was announced {last * 1000:.0f} ms"
          + (f", ended {t1 - pressed:.2f} s after Esc" if pressed else ""), flush=True)
    for text in seen:
        print(f"     status: {text}")
    print(f"     result: {said}", flush=True)
    check(f"{label}: the result", NOTES and NOTES[-1][0] == level and all(w in said for w in words), said)
    check(f"{label}: said once", said.lower().count("nothing w") <= 1, said)
    check(f"{label}: no jargon", not [w for w in JARGON if w in said or any(w in t for t in seen)], said)
    if not os.environ.get("CITY_MODELER_NO_TIMES"):
        check(f"{label}: the window stays alive", gap <= limit and last <= LAST_S, f"{gap:.2f} s, {last:.2f} s")


def new_file():
    with view():
        sd.new_scene()
    prefs = bpy.context.preferences.addons[bj.__name__.rsplit(".", 2)[0]].preferences
    p = prefs.db_profiles.get("live") or prefs.db_profiles.add()
    p.name, p.host, p.port, p.user = "live", HOST, PORT, USER
    prefs.db_active_profile = p.name
    prefs.browse_load_limit = 200
    prefs.db_browse_limit = 1000
    creds._session[p.server().key] = SECRET   # never store(): that touches the keychain


def pick_model(schema):
    wm = bpy.context.window_manager
    wm.cgml3_db_models_index = [f"{i.database}/{i.schema}" for i in wm.cgml3_db_models].index(f"citydb/{schema}")


def root_of(objectid):
    return scope.top_level_feature_objects(bpy.context.scene).get(objectid)


def lift(objectid, dz=1.0):
    """One roof corner of a building."""
    roof = next(o for o in root_of(objectid).children_recursive if o.get("cgml3_feature") == "RoofSurface")
    roof.data.vertices[0].co.z += dz
    roof.data.update()
    reg.mark_dirty()


def kinds():
    with view():
        return {c.objectid: c.kind for c in cc.scan(bpy.context)[1] if c.kind != "synced"}


def pick(ids):
    s = bc.active_session(bpy.context)
    bpy.ops.cgml3.db_browse_select(action='SET', feature_ids=",".join(str(r.id) for r in s.rows if r.objectid in ids))


def connect_and_find():
    creds._session[f"{USER}@{HOST}:{PORT}"] = "obviously-wrong"
    yield from go("Connect, wrong password", "cgml3.db_discover", level='ERROR', words=["Wrong user name or password"])
    creds._session[f"{USER}@{HOST}:{PORT}"] = SECRET
    yield from go("Connect", "cgml3.db_discover")
    pick_model(LIVE)
    check("Connect: the model is the target", bpy.context.scene.cgml3.db_schema == LIVE)
    bpy.context.scene.cgml3.db_schema = "no_such_schema"
    yield from go("Find buildings, unknown schema", "cgml3.db_browse_view", level='ERROR',
                  words=["'no_such_schema'", "is not a 3DCityDB schema"], use_extent=True, extent=EXTENT)
    bpy.context.scene.cgml3.db_schema = LIVE
    yield from go("Find buildings, first page", "cgml3.db_browse_view", words=["300 buildings in view"],
                  use_extent=True, extent=EXTENT)
    with view():
        bpy.ops.view3d.view_all()
    yield 0.5
    yield from go("Find buildings in view", "cgml3.db_browse_view", words=["buildings in view"])
    check("... 300 outlines", len(bc.active_session(bpy.context).rows) == 300)


def load():
    ids = [r.objectid for r in bc.active_session(bpy.context).rows]
    before, scene = checksum(), sd.dump()
    pick(ids[:20])
    scene = sd.dump()
    yield from go("Load, Esc while reading", "cgml3.db_browse_load", esc=lambda job: job.free and len(DRAWS) > 0
                  and "reading" in bj.status_text(), level='WARNING', words=["Cancelled: ", "Nothing was changed"])
    yield from go("Load, Esc while building", "cgml3.db_browse_load", esc=lambda job: job.progress.done > 2,
                  level='WARNING', words=["Cancelled: ", "Nothing was changed"])
    after = sd.dump()
    check("Esc: the scene as before", not [k for k in scene if list(sd._diff(scene[k], after.get(k)))],
          [list(sd._diff(scene[k], after.get(k)))[:2] for k in scene][:4])
    yield from go("Load 20 picked", "cgml3.db_browse_load", words=["Imported 20 features"])
    check("... all are the same as the database", len(bc.active_session(bpy.context).loaded) == 20 and not kinds(), kinds())
    check("loading writes nothing", checksum() == before)
    return ids


def commit(ids):
    a, b, c, d = ids[:4]
    yield from go("Commit, nothing changed", "cgml3.db_commit", level='ERROR', words=["Nothing to commit"])
    yield from go("Commit button, nothing changed", "cgml3.db_commit", dialog=True, words=["Nothing to commit"])
    lift(a)
    before = checksum()
    # the first export of a session loads the writer; without .pyc files (this test's profile) that is 0.2 to 0.26 s
    yield from go("Commit, Esc in the check", "cgml3.db_commit", limit=0.35, esc=lambda job: "checking what" in bj.status_text(),
                  level='WARNING', words=["Cancelled: ", "Nothing was changed"])
    check("... nothing written, still changed", checksum() == before and kinds() == {a: "changed"}, kinds())
    old = rows(a)
    yield from go("Commit 1 changed, Esc in the last step", "cgml3.db_commit", esc=lambda job: job.last,
                  words=["0 added, 1 updated, 0 removed"])
    new = rows(a)
    check("... old row terminated, one new", len(old) == 1 and len(new) == 2 and new[0] == (old[0][0], True)
          and not new[1][1] and buildings() == 300, new)
    check("... the scene knows it", int(root_of(a)["cgml3_db_feature_id"]) == new[1][0] and not kinds(), kinds())

    lift(a)
    lift(b)
    with view():
        bpy.data.batch_remove([root_of(c), *root_of(c).children_recursive])
        bpy.ops.cgml.building_new(points=footprint(12, 8), height=6, epsg=25832)
    reg.mark_dirty()
    mine = bpy.context.view_layer.objects.active["gml_id"]
    check("three kinds are pending", kinds() == {a: "changed", b: "changed", c: "deleted", mine: "new"}, kinds())
    yield from go("Commit 1 new, 2 changed, 1 deleted", "cgml3.db_commit", words=["1 added, 2 updated, 1 removed"])
    check("... all four are in the database", [t for _i, t in rows(a)] == [True, True, False]
          and [t for _i, t in rows(b)] == [True, False] and [t for _i, t in rows(c)] == [True]
          and [t for _i, t in rows(mine)] == [False] and buildings() == 300, buildings())

    # somebody else writes the building this scene has changed too
    lift(a)
    lift(b)
    old = rows(a)[-1][0]
    ok, log = tool.import_citygml_to_db(sd.S_GML, **conn(LIVE), import_mode="terminate", feature_ids=[a])
    assert ok, log
    before = checksum()
    yield from go("Commit, changed by someone else", "cgml3.db_commit", level='ERROR',
                  words=["1 of the buildings changed in the database too (see the Save tab). Nothing written."])
    check("... not even the building without a conflict", checksum() == before and rows(a)[-1][0] != old
          and set(kinds()) == {a, b}, kinds())
    with view():
        bpy.ops.cgml3.db_resolve(objectid=a)
    yield from go("Commit, Keep My Version", "cgml3.db_commit", words=["2 updated"])
    check("... one current row", [t for _i, t in rows(a)].count(False) == 1 and not kinds(), rows(a))

    # the write breaks: all buildings of the commit, or none
    lift(b)
    lift(d)
    before = checksum()
    refuse(f"INSERT NEW.objectid = '{d}'")
    yield from go("Commit, the database refuses a building", "cgml3.db_commit", level='ERROR',
                  words=["Writing to the database failed", "Details: Text Editor > "])
    accept()
    check("... none is written", checksum() == before and set(kinds()) == {b, d}, kinds())
    with view():
        bpy.data.batch_remove([root_of(d), *root_of(d).children_recursive])
    reg.mark_dirty()
    refuse(f"UPDATE OLD.objectid = '{d}' AND NEW.termination_date IS NOT NULL")
    yield from go("Commit, the removal breaks", "cgml3.db_commit", level='ERROR',
                  words=["Writing to the database failed; nothing written", "Details: Text Editor > "])
    accept()
    check("... the change is not written either", checksum() == before and kinds() == {b: "changed", d: "deleted"}, kinds())
    yield from go("Commit both", "cgml3.db_commit", words=["1 updated, 1 removed"])
    check("... done", not kinds() and rows(d)[-1][1])


def many(ids):
    pick(ids[20:20 + MANY])
    yield from go(f"Load {MANY} picked", "cgml3.db_browse_load", words=[f"Imported {MANY} features"])
    for i in ids[20:20 + MANY]:
        lift(i)
    before = checksum()
    refuse(f"INSERT NEW.objectid = '{ids[19 + MANY]}'")
    yield from go(f"Commit {MANY} changed, the last one is refused", "cgml3.db_commit", level='ERROR',
                  words=["Writing to the database failed"])
    accept()
    check("... none is written", checksum() == before)
    yield from go(f"Commit {MANY} changed", "cgml3.db_commit", words=[f"{MANY} updated"])
    check("... every one once", buildings() == 299 and not kinds(), (buildings(), len(kinds())))


def dialog(ids):
    """The Commit button with every building loaded: the list, nothing written; then OK in the dialog."""
    pick(ids[20 + MANY:])
    yield from go("Load the rest", "cgml3.db_browse_load", words=["Imported "])
    n = len(bc.active_session(bpy.context).loaded)
    check("nearly all 300 are loaded", n > 290, n)
    a = ids[200]
    lift(a)
    before = checksum()
    NOTES.clear()
    t0, seen = time.perf_counter(), []
    press("cgml3.db_commit", dialog=True)
    pressed = time.perf_counter() - t0
    while bj.running() is not None:
        seen.append(bj.status_text())
        yield 0.02
    t1 = time.perf_counter()
    draws = [t for t, _s in DRAWS if t0 <= t <= t1]
    gap = max(b - a for a, b in zip([t0, *draws], [*draws, t1]))
    print(f"TIME Commit button to its dialog, {n} loaded: {t1 - t0:.2f} s, pressing the button {pressed * 1000:.0f} ms, "
          f"longest without a frame {gap * 1000:.0f} ms; {seen[-1]}", flush=True)
    items = [(i.kind, i.objectid) for i in bpy.context.window_manager.cgml3_db_commit_items]
    check("the dialog lists the change, nothing is written", items == [("changed", a)] and not NOTES and checksum() == before, items)
    check("the comparison leaves the window alive", gap <= GAP_S, gap)
    yield 0.5
    yield from key('RET')   # OK
    end = time.perf_counter() + 60
    while (bj.running() is not None or not NOTES) and time.perf_counter() < end:
        yield 0.05
    check("OK writes it", NOTES and "0 added, 1 updated, 0 removed" in NOTES[-1][1] and not kinds(), NOTES)


@contextmanager
def no_connection():
    """Lost between the import and the swap."""
    up = addon("citydb.update")
    real = up.swap_versions, up.discard_versions

    def gone(*_a, **_k):
        raise OSError("connection lost")
    up.swap_versions = up.discard_versions = gone
    try:
        yield
    finally:
        up.swap_versions, up.discard_versions = real


def lost(ids):
    """The connection is lost in the middle of a commit: both versions are there; how to get out."""
    a = ids[200]
    lift(a)
    with no_connection():
        yield from go("Commit, the connection is lost", "cgml3.db_commit", level='ERROR',
                      words=["The connection broke while saving", "asks whether to finish this one or to take it back"])
    check("... both versions are there", [t for _i, t in rows(a)].count(False) == 2, rows(a))
    before = checksum()
    yield from go("Commit again after that", "cgml3.db_commit", level='WARNING', words=["First decide about the save", "Nothing written"])
    check("... nothing written", checksum() == before)
    yield from key('ESC')   # the dialog
    yield 0.3
    yield from go("Finish the save", "cgml3.db_interrupted", choice='FINISH', words=["Finished: 1 building is saved"])
    check("... one current version", [t for _i, t in rows(a)].count(False) == 1 and not kinds(), rows(a))


def update(ids):
    a = ids[5]
    lift(a, 2)
    root = root_of(a)
    with view():
        bpy.ops.object.select_all(action='DESELECT')
        root.select_set(True)
        bpy.context.view_layer.objects.active = root
    before, old = checksum(), rows(a)[-1][0]
    yield from go("Update, preview", "cgml3.db_update_feature", dry_run=True, words=[f"Preview: would replace {a}. Nothing written"])
    check("... nothing written", checksum() == before)
    yield from go("Update, Esc in the check", "cgml3.db_update_feature", dry_run=False, confirmed=True, expected_ids=str(old),
                  esc=lambda job: "checking what" in bj.status_text(), level='WARNING', words=["Cancelled: ", "Nothing was changed"])
    check("... nothing written", checksum() == before)
    yield from go("Update and load again", "cgml3.db_update_feature", dry_run=False, confirmed=True, expected_ids=str(old),
                  words=[f"Updated {a}. The old version is kept as history", "Imported 1 feature"])
    new = rows(a)
    check("... old row terminated, one new", (old, True) in new and [t for _i, t in new].count(False) == 1, new)
    check("... the scene knows it", int(root_of(a)["cgml3_db_feature_id"]) == new[-1][0] and not kinds(), kinds())

    # nobody has the row any more: nothing to replace
    psql(f"UPDATE {LIVE}.feature SET termination_date = now() WHERE id = {new[-1][0]}")
    before = checksum()
    with view():
        bpy.context.view_layer.objects.active = root_of(a)
    yield from go("Update of a building that is gone", "cgml3.db_update_feature", dry_run=False, confirmed=True,
                  expected_ids=str(new[-1][0]), level='ERROR', words=["no longer in the database (removed by someone else)"])
    check("... nothing written", checksum() == before)
    psql(f"UPDATE {LIVE}.feature SET termination_date = NULL WHERE id = {new[-1][0]}")


def unload():
    before = checksum()
    yield from go("Unload all", "cgml3.db_browse_unload", all=True, words=["Unloaded"])
    check("... the database is not changed, nothing is pending", checksum() == before and not bc.active_session(bpy.context).loaded
          and "deleted" not in kinds().values(), kinds())


def upload_and_import():
    new_file()
    yield 0.3
    with view():
        bpy.ops.cgml3.import_gml_file(filepath=SMALL, load_mode='ALL')
    kw = dict(db_host=HOST, db_port=str(PORT), db_name="citydb", db_user=USER)
    yield from go("Upload, unknown schema", "cgml3.export_to_db", db_schema="no_such_schema", level='ERROR',
                  words=["is not a 3DCityDB schema"], **kw)
    yield from go("Upload", "cgml3.export_to_db", db_schema=UP, words=["Uploaded to the database: 3 "], **kw)
    check("... 3 buildings", buildings(UP) == 3, buildings(UP))
    before = checksum(UP)
    yield from go("Upload without removing, Esc", "cgml3.export_to_db", db_schema=UP, pre_delete_existing_features=False,
                  esc=lambda job: "connecting" in bj.status_text(), level='WARNING', words=["Cancelled: "], **kw)
    check("... none is written", checksum(UP) == before, buildings(UP))
    yield from go("Upload without removing, Esc while saving", "cgml3.export_to_db", db_schema=UP,
                  pre_delete_existing_features=False, esc=lambda job: "saving to" in bj.status_text(),
                  words=["Uploaded to the database: 3 "], **kw)
    check("... all are written", buildings(UP) == 6, buildings(UP))
    yield from go("Upload again", "cgml3.export_to_db", db_schema=UP, words=["Uploaded to the database: 3 "], **kw)
    check("... still 3 buildings", buildings(UP) == 3, buildings(UP))
    refuse("INSERT NEW.objectid = 'DEHHALKAJ000179L'", UP)
    before = checksum(UP)
    yield from go("Upload, the database refuses a building", "cgml3.export_to_db", db_schema=UP, level='ERROR',
                  words=["Writing to the database failed; nothing written. Details: Text Editor > "], **kw)
    accept(UP)
    check("... the old buildings are as they were", checksum(UP) == before and buildings(UP) == 3, buildings(UP))
    with no_connection():
        yield from go("Upload, the connection is lost", "cgml3.export_to_db", db_schema=UP, level='ERROR',
                      words=["the connection broke while saving", "asks whether to finish this one or to take it back"], **kw)
    check("... both versions are there", buildings(UP) == 6, buildings(UP))
    yield from go("Upload after that", "cgml3.export_to_db", db_schema=UP, level='WARNING', words=["First decide about the save"], **kw)
    yield from key('ESC')
    yield 0.3   # the scene has no city model of its own: the answer is for the one that was asked about
    yield from go("Take it back", "cgml3.db_interrupted", choice='TAKE_BACK', words=["Taken back"])
    yield from go("Upload once more", "cgml3.export_to_db", db_schema=UP,
                  words=["Uploaded to the database: 3 buildings written, 3 old versions ended"], **kw)

    check("... 3 buildings again", buildings(UP) == 3, buildings(UP))

    new_file()
    yield 0.3
    before, scene = checksum(UP), sd.dump()
    yield from go("Import, Esc", "cgml3.import_from_db", db_schema=UP, esc=lambda job: "reading" in bj.status_text(),
                  level='WARNING', words=["Cancelled: ", "Nothing was changed"], **kw)
    after = sd.dump()
    check("... the scene as before", not [k for k in scene if list(sd._diff(scene[k], after.get(k)))])
    with view():
        bpy.ops.ed.undo_push(message="base")
    yield from go("Import", "cgml3.import_from_db", db_schema=UP, words=["Loaded from database: Imported 3 features"], **kw)
    with view():
        bpy.ops.ed.undo()
    yield 0.2
    check("... one Ctrl+Z takes it back", not scope.top_level_feature_objects(bpy.context.scene))
    check("... the database is not changed", checksum(UP) == before)


def upload_many(ids):
    new_file()
    yield 0.3
    with view():
        bpy.ops.cgml3.import_gml_file(filepath=sd.S_GML, load_mode='ALL')
    ids = ids[20:20 + MANY]
    kw = dict(db_host=HOST, db_port=str(PORT), db_name="citydb", db_user=USER, db_schema=UP, scope='IDS',
              scope_gml_ids=",".join(ids))
    there = buildings(UP)
    # a warning: the other buildings of the scene are named as left out. First export of a new scene: up to 0.25 s
    yield from go(f"Upload {MANY}", "cgml3.export_to_db", level='WARNING', limit=0.35, words=[f"Uploaded to the database: {MANY} "], **kw)
    check("... they are there", buildings(UP) == there + MANY, buildings(UP))
    before = checksum(UP)
    refuse(f"INSERT NEW.objectid = '{ids[-1]}'", UP)
    yield from go(f"Upload {MANY}, the last one is refused", "cgml3.export_to_db", level='ERROR',
                  words=["nothing written"], **kw)
    accept(UP)
    check("... the database is as it was", checksum(UP) == before and buildings(UP) == there + MANY, buildings(UP))
    yield from go(f"Upload {MANY} again", "cgml3.export_to_db", level='WARNING', words=[f"Uploaded to the database: {MANY} "], **kw)
    check("... every one once", checksum(UP) != before and buildings(UP) == there + MANY, buildings(UP))


def no_password():
    path = os.path.join(tempfile.gettempdir(), "live.blend")
    with view():
        bpy.ops.wm.save_as_mainfile(filepath=path, compress=False, copy=True)
    with open(path, "rb") as fh:
        found = {"blend": fh.read().count(SECRET.encode())}
    found["texts"] = sum(t.as_string().count(SECRET) for t in bpy.data.texts) + TEXTS.count(SECRET)
    found["what the user read"] = "\n".join(SAID).count(SECRET)
    found["files left"] = 0
    for f in glob.glob(os.path.join(tempfile.gettempdir(), "**"), recursive=True):
        if os.path.isfile(f) and os.path.getsize(f) < 50e6:
            with open(f, "rb") as fh:
                found["files left"] += fh.read().count(SECRET.encode())
    print("PASSWORD", found)
    check("the password is nowhere", not any(found.values()), found)


def conn(schema):
    return dict(host=HOST, port=str(PORT), db="citydb", user=USER, password=SECRET, db_schema=schema)


def setup():
    """False: no database to test with. (Also for the other test_db_*.py.)"""
    global bj, bc, cc, creds, scope, reg, tool, footprint, TEXTS
    if not SECRET:
        print("SKIP: CITYDB_PASSWORD is not set")
        return False
    with socket.socket() as s:
        s.settimeout(3)
        if s.connect_ex((HOST, PORT)):
            print(f"SKIP: no database on {HOST}:{PORT}")
            return False
    libs = tempfile.mkdtemp()   # the driver only, no keyring: a test never reaches the user's keychain
    for w in glob.glob(os.path.join(ROOT, "wheels", "psycopg-*.whl")) + glob.glob(
            os.path.join(ROOT, "wheels", "psycopg_binary-*cp313-win_amd64.whl")):
        zipfile.ZipFile(w).extractall(libs)
    sys.path.insert(0, libs)
    from addon_test_utils import footprint
    bj, bc, cc, creds = (addon(m) for m in ("common.background_job", "ops.browse_citydb", "ops.commit_citydb", "citydb.credentials"))
    scope, reg = addon("shared.export_scope"), addon("shared.authoring_core.blender.registry").REGISTRY
    bj.notify = lambda level, text: NOTES.append((level, text))
    bpy.types.SpaceView3D.draw_handler_add(drawn, (), 'WINDOW', 'POST_PIXEL')
    bpy.app.timers.register(beat, persistent=True)
    tool = addon("ops.citydb_cli").CityDBTool(bc._tool_prefs(bpy.context))
    TEXTS = ""
    return True


def schema(name, path=None):
    psql(f"DROP SCHEMA IF EXISTS {name} CASCADE")
    psql("create-schema.sql", name)
    if path:
        ok, log = tool.import_citygml_to_db(path, **conn(name))
        assert ok, log[-600:]


def test():
    global TEXTS
    if not setup():
        return
    try:
        schema(LIVE, sd.S_GML)
        schema(UP)
        new_file()
        yield 0.5
        yield from connect_and_find()
        ids = yield from load()
        yield from commit(ids)
        yield from many(ids)
        yield from dialog(ids)
        yield from lost(ids)
        yield from update(ids)
        yield from unload()
        TEXTS = "\n".join(t.as_string() for t in bpy.data.texts)
        yield from upload_and_import()
        yield from upload_many(ids)
        no_password()
    finally:
        for name in (LIVE, UP):
            psql(f"DROP SCHEMA IF EXISTS {name} CASCADE")


if __name__ == "__main__":
    main(test)
