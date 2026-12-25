# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
"""A save to the real local 3DCityDB v5 that is cut off: Blender quits or opens a new file while it writes (nothing is
left behind), Blender is killed (a record is left, the next connection asks, both answers are right in SQL).

Own schema ``db_cut``, dropped at the end; skips like test_db_live.py. Quitting and killing need a Blender of their
own: this file starts itself again with CITY_MODELER_CUT=quit|kill; the profile, and so the record, is the same."""
import json
import os
import shutil
import signal
import subprocess
import sys
import time

import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_db_live as live  # noqa: E402
from test_db_live import EXTENT, checksum, check, go, key, kinds, lift, main, new_file, pick, pick_model, press, psql, view, NOTES  # noqa: E402,E501

S = "db_cut"
N, SOME = 60, 200   # buildings in the save; rows that are written when it is cut off
GONE = 3            # buildings the save removes as well
CUT = os.environ.get("CITY_MODELER_CUT", "")


def last_row():
    return int(psql(f"SELECT coalesce(max(id), 0) FROM {S}.feature"))


def tops():
    """(current, ended, buildings with two current versions)"""
    return tuple(int(v) for v in psql(
        f"SELECT count(*) FILTER (WHERE termination_date IS NULL), count(*) FILTER (WHERE termination_date IS NOT NULL), "
        f"count(*) FILTER (WHERE termination_date IS NULL) - count(DISTINCT objectid) FILTER (WHERE termination_date IS NULL) "
        f"FROM {S}.feature f JOIN {S}.objectclass c ON c.id = f.objectclass_id WHERE c.is_toplevel = 1").split("|"))


def marked():
    return int(psql(f"SELECT count(*) FROM {S}.feature WHERE reason_for_update ~ ' [0-9a-f]{{12}}$'"))


def slow():
    """One building takes long; citydb-tool commits the others, 20 at a time, meanwhile."""
    ids = psql(f"SELECT objectid FROM {S}.feature f JOIN {S}.objectclass c ON c.id = f.objectclass_id WHERE c.classname = 'Building'")
    psql(f"CREATE FUNCTION {S}.slow() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_sleep(12); RETURN NEW; END $$; "
         f"CREATE TRIGGER slow BEFORE INSERT ON {S}.feature FOR EACH ROW WHEN (NEW.objectid = '{sorted(ids.split())[N - 1]}') "
         f"EXECUTE FUNCTION {S}.slow()")


def records():
    folder = live.addon("ops.interrupted_citydb").folder()
    return [os.path.join(folder, n) for n in os.listdir(folder)] if os.path.isdir(folder) else []


def half_saved():
    """Load N, change them, save; returns when SOME rows are in the database."""
    new_file()
    yield 0.4
    yield from go("Connect", "cgml3.db_discover")
    pick_model(S)
    yield from go("Find", "cgml3.db_browse_view", use_extent=True, extent=EXTENT)
    ids = sorted(r.objectid for r in live.bc.active_session(bpy.context).rows)[:N + GONE]
    pick(ids)
    yield from go(f"Load {N + GONE}", "cgml3.db_browse_load", words=["Imported "])
    for i in ids[:N]:
        lift(i)
    with view():
        for i in ids[N:]:
            bpy.data.batch_remove([live.root_of(i), *live.root_of(i).children_recursive])
    live.reg.mark_dirty()
    base = last_row()
    press("cgml3.db_commit")
    end = time.perf_counter() + 120
    while last_row() < base + SOME:
        assert live.bj.running() is not None and time.perf_counter() < end, NOTES
        yield 0.02


def child():
    """The Blender that goes away in the middle."""
    live.setup()
    yield from half_saved()
    if CUT == "kill":
        print("KILL", flush=True)
        yield 60   # the parent does it
    # else main() quits, as with the window's X


def other_blender(cut, tree=False):
    """Run ``child``; ``tree``: citydb-tool goes with it, as when the power does."""
    env = {**os.environ, "CITY_MODELER_CUT": cut}
    out = os.path.join(live.tempfile.gettempdir(), "child.log")
    with open(out, "w", encoding="utf-8") as fh:
        p = subprocess.Popen([bpy.app.binary_path, "--factory-startup", "--enable-event-simulate", "--window-geometry", "100", "100",
                              "1200", "800", "--python-use-system-env", "--python", os.path.abspath(__file__), "--",
                              os.path.join(live.tempfile.gettempdir(), "child_passed")], env=env, stdout=fh, stderr=subprocess.STDOUT)
        end = time.perf_counter() + 240
        while p.poll() is None and time.perf_counter() < end:
            yield 0.05
            with open(out, encoding="utf-8", errors="replace") as log:
                if cut == "kill" and "KILL" in log.read():
                    break
        if cut == "kill":
            find = ("$all = Get-CimInstance Win32_Process -Filter \"Name='java.exe'\"; $own = @($all | ? ParentProcessId -eq "
                    f"{p.pid}); $own += @($all | ? ParentProcessId -in $own.ProcessId); $own.ProcessId")   # java starts java
            tools = subprocess.run(["powershell", "-NoProfile", "-Command", find], capture_output=True, text=True
                                   ).stdout.split() if tree else []
            p.kill()   # started here, and so is its citydb-tool
            for pid in tools:
                os.kill(int(pid), signal.SIGTERM)
            check("killed while it wrote", tools or not tree)
        p.wait()
        if cut == "kill":   # nobody else does
            for folder in live.glob.glob(os.path.join(live.tempfile.gettempdir(), "cgml_job_*")):
                shutil.rmtree(folder, ignore_errors=True)
    with open(out, encoding="utf-8", errors="replace") as log:
        text = log.read()
    check(f"the other Blender got to its save ({cut})", ("KILL" in text) if cut == "kill" else "Traceback" not in text, text[-600:])


def connect():
    new_file()
    yield 0.4
    bpy.context.scene.cgml3.db_schema = S
    yield from go("Connect", "cgml3.db_discover")
    pick_model(S)
    yield from go("Find", "cgml3.db_browse_view", use_extent=True, extent=EXTENT)
    yield 0.4


def test():
    if CUT:
        yield from child()
        return
    if not live.setup():
        return
    try:
        live.schema(S, live.sd.S_GML)
        slow()
        before, start = checksum(S), tops()

        # --- File > New in the write
        yield from half_saved()
        t = time.perf_counter()
        new_file()
        print(f"NOTE File > New came back after {time.perf_counter() - t:.1f} s", flush=True)
        yield 0.5
        check("File > New: the database is as before", checksum(S) == before and tops() == start, tops())
        check("... no record", records() == [], records())

        # --- quit in the write
        t = time.perf_counter()
        yield from other_blender("quit")
        check("quit: the database is as before", checksum(S) == before and tops() == start, tops())
        check("... no record", records() == [], records())

        # --- killed, with citydb-tool: some buildings have two versions
        yield from other_blender("kill", tree=True)
        yield 1.0
        half = tops()
        k = half[2]
        check("killed: buildings with two versions, one record", 0 < k < N and marked() > 0 and len(records()) == 1, (half, marked()))
        with open(records()[0], encoding="utf-8") as fh:
            text = fh.read()
        print("NOTE record", {n: (v if n not in ("objectids", "old", "prints") else len(v)) for n, v in json.loads(text).items()})
        check("... it holds no password and no user name", live.SECRET not in text and '"user' not in text)
        yield from connect()
        inter = live.addon("ops.interrupted_citydb")
        lines = inter.question(inter._found) if inter._found else []
        print("NOTE dialog", lines)
        check("connecting asks", lines and lines[0] == f"A save to this database was interrupted: {k} buildings have two versions.", lines)
        check("... and says that buildings will be removed", f"{GONE} buildings you deleted will be removed too when you finish it "
              "(ended, kept as history)." in lines, lines)
        yield from key('ESC')
        yield 0.3
        state = checksum(S)
        ids = sorted(r.objectid for r in live.bc.active_session(bpy.context).rows)
        for label, idname, kw in (("Commit", "cgml3.db_commit", {}), ("Upload", "cgml3.export_to_db", dict(live_kw(), db_schema=S))):
            if label == "Commit":
                with view():
                    bpy.ops.cgml.building_new(points=live.footprint(12, 8), height=6, epsg=25832)
                live.reg.mark_dirty()
            yield from go(f"{label} before the choice", idname, level='WARNING', limit=0.35, words=["First decide about the save"], **kw)
            yield from key('ESC')
            yield 0.3
        check("... nothing is written before the choice", checksum(S) == state)
        yield from go("Take it back", "cgml3.db_interrupted", choice='TAKE_BACK', words=["Taken back: the database is as it was before", f"{GONE} buildings you deleted are still in it"])
        check("taken back: every table as before (SQL)", checksum(S) == before and tops() == start and records() == [], tops())

        # --- killed alone: citydb-tool goes on to its end
        yield from other_blender("kill")
        held = live.addon("citydb.interrupted").held(records()[0])
        yield from connect_quietly()
        yield from go("Finish while citydb-tool still writes", "cgml3.db_interrupted", choice='FINISH', level='ERROR' if held else 'INFO',
                      words=["is still running" if held else "Finished"])
        end = time.perf_counter() + 120
        while records() and live.addon("citydb.interrupted").held(records()[0]) and time.perf_counter() < end:
            yield 0.2
        if records():
            yield from go("Finish the save", "cgml3.db_interrupted", choice='FINISH', words=[f"Finished: {N} buildings are saved, {GONE} removed (ended)"])
        check(f"finished: {N} new versions, {N + GONE} old ones ended (SQL)", tops() == (start[0] - GONE, start[1] + N + GONE, 0) and marked() == 0
              and records() == [], tops())

        # --- killed with some written, then finished: those that got there
        now = tops()
        yield from other_blender("kill", tree=True)
        yield 1.0
        k = tops()[2]
        yield from connect_quietly()
        yield from go("Finish a save that stopped half way", "cgml3.db_interrupted", choice='FINISH',
                      words=[f"Finished: {k} building", f"{GONE} removed (ended)",
                             f"the other {N - k} were not written. Save them again"])
        check("... those that were written are the current ones (SQL)", tops() == (now[0] - GONE, now[1] + k + GONE, 0) and marked() == 0
              and records() == [], (k, tops()))
    finally:
        psql(f"DROP SCHEMA IF EXISTS {S} CASCADE")


def live_kw():
    return dict(db_host=live.HOST, db_port=str(live.PORT), db_name="citydb", db_user=live.USER)


def connect_quietly():
    """The dialog that opens is closed."""
    yield from connect()
    yield from key('ESC')
    yield 0.3


main(test)
