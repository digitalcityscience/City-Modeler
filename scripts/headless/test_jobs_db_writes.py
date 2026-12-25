# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
"""Commit and update as jobs, with a stand-in for the database and citydb-tool: what is written, what the user reads
when it is refused, cancelled or breaks half way. The real ones are in test_b84_db_commit.py and test_t10_db_update.py."""
import glob
import os
import shutil
import sys
import tempfile
from contextlib import nullcontext
from importlib import import_module

import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_b24_header_tool_strip import check, FAILURES  # noqa: E402
from addon_test_utils import ensure_addon_enabled, footprint  # noqa: E402

tempfile.tempdir = tempfile.mkdtemp()   # run_regression.sh runs other jobs beside this one
DB, CALLS = {}, []   # objectid -> [feature id, ...]; the calls of citydb-tool that write
HOOK = {}


def main():
    ok, name = ensure_addon_enabled()
    assert ok, name

    def mod(m):
        return import_module(f"{name}.{m}")
    bc, cc, uc, bj = (mod(m) for m in ("ops.browse_citydb", "ops.commit_citydb", "ops.update_citydb", "common.background_job"))
    client, catalog, update, cli = mod("citydb.client"), mod("citydb.catalog"), mod("citydb.update"), mod("ops.citydb_cli")
    row = catalog.CatalogRow
    ids = iter(range(100, 1000))
    written = []   # the ids of the last import

    def write(self, path, preview=False, on_output=None, cancelled=None, stdin=None, **_kw):
        members, _internal = update.inspect_export(path)
        old = [m for m in members if DB.get(m)]
        if preview:
            if HOOK.get("cancel"):
                HOOK["cancel"].cancel()
            return True, f"Deleting {len(old) + HOOK.get('extra', 0)} duplicates from database in preview mode"
        assert not cancelled() and os.path.isfile(stdin.name), "only the end of Blender stops the write, and it is on record"
        CALLS.append("import")
        if HOOK.get("break"):
            raise OSError("connection lost")
        if HOOK.get("refuse"):
            return False, "tool says no"
        written[:] = members
        return True, ""

    def swap(conn, schema, marker, since, end, expect, ends=None):
        CALLS.append("swap")
        if HOOK.get("swap fails"):
            raise RuntimeError("no")
        objectids, old = expect or (written, [i for m in written for i in DB.get(m, ())])
        for m in [m for m, have in DB.items() if set(have) & set(old)]:
            del DB[m]
        DB.update({m: [next(ids)] for m in objectids})
        return {"written": len(objectids), "ended": len(old)}

    def discard(conn, schema, marker, since, stopped=False):
        CALLS.append("discard")
        if HOOK.get("break"):
            raise OSError("connection lost")

    def export(self, output, **_kw):
        shutil.copy2(HOOK["reload"], output)
        return True, "1 features exported"
    update.swap_versions, update.discard_versions, update.last_id = swap, discard, lambda conn, schema: 0
    update.replaced_rows = lambda conn, schema, marker, oids, *_: [(i, m) for m in oids for i in DB.get(m, ())]
    update.unfinished = lambda conn, schema, marker, since: []
    mod("citydb.losses").in_database = lambda conn, schema, fids: {}
    records = mod("ops.interrupted_citydb").folder
    client.verify_target = lambda target, password: (None, password)
    client.connect = lambda *a, **k: nullcontext()
    catalog.active_versions = lambda conn, schema, oid: [row(i, oid, "Building", (0, 0, 0, 9, 9, 9), ("lod2Solid",))
                                                         for i in DB.get(oid, [])]
    tool = cli.CityDBTool
    tool.import_citygml_to_db, tool.export_db_to_citygml = write, export

    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    sc = bpy.context.scene.cgml3
    sc.xsd_validate = False
    sc.db_profile, sc.db_host, sc.db_port, sc.db_name = "test", "127.0.0.1", "1", "none"
    sc.db_user, sc.db_schema, sc.db_target_srid = "nobody", "citydb", 25832

    def new(x):
        bpy.ops.cgml.building_new(points=footprint(centre=(x, 0.0, 0.0)), epsg=25832)
        return bpy.context.active_object["gml_id"]

    def kinds():
        return {c.objectid: c.kind for c in cc.scan(bpy.context)[1]}

    def root(gid):
        return mod("shared.export_scope").top_level_feature_objects(bpy.context.scene)[gid]

    def commit(**hook):
        CALLS.clear()
        HOOK.clear()
        HOOK.update(hook)
        job = cc.commit_job(bpy.context)
        if "cancel" in HOOK:
            HOOK["cancel"] = job
        try:
            bj.run(job)
        except Exception:  # noqa: BLE001 - job.message is what is looked at
            pass
        check("no temp folder left", not glob.glob(os.path.join(tempfile.gettempdir(), "cgml_job_*")))
        return job, bc.active_session(bpy.context)

    a, b = new(0.0), new(30.0)
    pending = {a: "new", b: "new"}

    job, s = commit(cancel=True)
    check("cancelled in the preview: nothing written", job.state == "cancelled" and not CALLS and not DB
          and kinds() == pending and "Nothing was changed" in job.message, job.message)
    job, s = commit(extra=1)
    check("the preview counts other rows: refused", job.state == "failed" and not CALLS and "would replace 1" in job.message,
          job.message)
    check("... and the Save tab says so", s.last_update["error"] == s.last_update["message"] == s.message, str(s.last_update))
    job, s = commit(refuse=True)
    check("citydb-tool refuses: still pending", job.state == "failed" and kinds() == pending
          and "nothing written" in job.message, job.message)
    job, s = commit(**{"break": True})
    check("the connection breaks in the write: not called unchanged", job.state == "failed" and kinds() == pending
          and "connection broke while saving" in job.message and len(os.listdir(records())) == 1 and "Nothing was changed" not in job.message, job.message)

    job, s = commit()
    check("commit of two new ones", job.state == "done" and kinds() == {a: "synced", b: "synced"}
          and "2 added, 0 updated, 0 removed" in job.message, job.message)
    check("no record of a write is left", os.listdir(records()) == [])
    check("the operator refuses when nothing is pending", refused(bpy.ops.cgml3.db_commit, "Nothing to commit"))

    root(a)["bldg:storeysAboveGround"] = 3
    bpy.ops.object.select_all(action='DESELECT')
    bpy.data.batch_remove([root(b), *root(b).children_recursive])
    check("one changed, one deleted", kinds() == {a: "changed", b: "deleted"}, str(kinds()))
    mine = DB[a]
    DB[a] = [7]
    job, s = commit()
    check("conflict: nothing written", job.state == "failed" and not CALLS and list(s.last_update["conflicts"]) == [a]
          and "1 of the buildings changed in the database too" in job.message, job.message)
    DB[a] = mine
    job, s = commit(**{"swap fails": True})
    check("the last step fails: the new rows are taken back", CALLS == ["import", "swap", "discard"]
          and "nothing written" in job.message and kinds() == {a: "changed", b: "deleted"}, f"{job.message} {kinds()}")
    job, s = commit()
    check("both in one step", CALLS == ["import", "swap"] and kinds() == {a: "synced"} and b not in DB
          and "1 updated, 1 removed" in job.message, job.message)

    # --- one feature, by id
    root(a)["bldg:storeysAboveGround"] = 4
    HOOK.clear()
    CALLS.clear()
    HOOK["reload"] = reload = os.path.join(tempfile.mkdtemp(), "a.gml")
    bpy.ops.cgml3.export_gml_file(filepath=HOOK["reload"], citygml_version='3.0', srs_name="EPSG:25832")
    old = DB[a][0]
    bc._apply_origin(bpy.context, s, (0.0, 0.0, 0.0), "EPSG:25832")
    bpy.context.view_layer.objects.active = root(a)
    res = bpy.ops.cgml3.db_update_feature(dry_run=True)
    check("dry run writes nothing", res == {'FINISHED'} and not CALLS and "Nothing written" in s.message, s.message)
    check("other rows than confirmed: refused", refused(bpy.ops.cgml3.db_update_feature, "", dry_run=False, confirmed=True,
                                                       expected_ids="5") and not CALLS, s.message)
    res = bpy.ops.cgml3.db_update_feature(dry_run=False, confirmed=True, expected_ids=str(old))
    r = root(a)
    check("XSD off: not checked", "format warning" not in s.message, s.message)
    check("update writes, and the building is loaded again", res == {'FINISHED'} and CALLS == ["import", "swap"] and DB[a] != [old]
          and int(r[bc.DB_FEATURE_ID_PROP]) == DB[a][0] and kinds() == {a: "synced"}, f"{s.message} {kinds()}")

    # --- the XSD option: a warning in the result, not a refusal
    sc.xsd_validate = True
    addon = sys.modules[name]
    real, addon._validate_citygml = addon._validate_citygml, lambda *a: ("not what the schema says", "", "")
    root(a)["bldg:storeysAboveGround"] = 5
    bpy.context.view_layer.objects.active = root(a)
    bpy.ops.cgml3.db_update_feature(dry_run=True)
    check("dry run with the XSD option warns", " · format warning (see Text Editor > " in s.message, s.message)
    job, s = commit()
    check("commit with the XSD option: written, with the warning", job.state == "done" and job.level == 'WARNING'
          and "1 updated" in job.message and " · format warning (see Text Editor > " in job.message, job.message)
    addon._validate_citygml = real
    sc.xsd_validate = False
    HOOK.clear()
    HOOK["reload"] = reload
    old = DB[a][0]

    # --- the citydb-tool dialogs
    CALLS.clear()
    DB[a] = [old]
    res = bpy.ops.cgml3.export_to_db(pre_delete_existing_features=True, import_mode='import_all')
    check("Export to 3DCityDB: import, then swap", res == {'FINISHED'} and CALLS == ["import", "swap"] and DB[a] != [old],
          f"{res} {CALLS}")
    CALLS.clear()
    HOOK["swap fails"], before = True, dict(DB)
    check("... a failed swap: taken back", refused(bpy.ops.cgml3.export_to_db, "nothing written")
          and CALLS == ["import", "swap", "discard"] and DB == before, str(CALLS))
    HOOK["break"] = True
    check("... the connection breaks: said, and what to do", refused(bpy.ops.cgml3.export_to_db, "the next save asks whether"))
    bpy.data.batch_remove(list(bpy.data.objects))
    res = bpy.ops.cgml3.import_from_db()
    check("Import from 3DCityDB", res == {'FINISHED'} and list(mod("shared.export_scope").top_level_feature_objects(
        bpy.context.scene)) == [a], str(res))
    n = len(bpy.data.objects), len(bpy.data.collections)
    with open(HOOK["reload"], "w", encoding="utf-8") as fh:
        fh.write("<broken")
    check("... a broken file changes nothing", refused(bpy.ops.cgml3.import_from_db, "")
          and n == (len(bpy.data.objects), len(bpy.data.collections)))
    check("no temp folder left at the end", not glob.glob(os.path.join(tempfile.gettempdir(), "cgml_job_*")))
    check("nothing runs", bj.running() is None and not bj.refusal())

    print("RESULT:", "FAILED " + str(FAILURES) if FAILURES else "all passed")
    sys.exit(1 if FAILURES else 0)


def refused(op, text, **kw):
    try:
        return op(**kw) == {'CANCELLED'}
    except RuntimeError as exc:
        return text in str(exc)


main()
