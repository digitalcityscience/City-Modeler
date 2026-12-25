"""Export, check and repair do no export twice, and say that they are busy.

- Repair All on clean buildings writes one file (it was 2 per building plus one)
- Repair All on a building without its roof still closes it, and Fix's check of the list reads the file the repair's own
  check wrote
- a wait cursor, a progress and a status text run during an export and are put back, also when the writer raises
- the question of Save into Source File runs no export
- the agent's CityDoctor run is stopped after its limit, with the Java it started

Usage: bash scripts/headless/run_regression.sh <out> test_save_speed.py
"""
import os
import sys
import tempfile
import time
from contextlib import nullcontext
from importlib import import_module
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "tests"), HERE]

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled, footprint  # noqa: E402
from test_b24_header_tool_strip import check, FAILURES  # noqa: E402


def main():
    ok, name = ensure_addon_enabled()
    if not ok:
        raise SystemExit(name)
    eg, api, busy, bj = (import_module(name + m) for m in (".ops.export_gml", ".shared.agent_api", ".shared.busy",
                                                           ".common.background_job"))
    val, ec = import_module(name + ".ops.validation"), import_module(name + ".ops.export_cityjson")
    tmp = tempfile.mkdtemp(prefix="cgml_speed_")
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    for i in range(3):
        bpy.ops.cgml.building_new(points=footprint(centre=(30.0 * i, 0.0, 0.0)))
    ids = [b["gml_id"] for b in api.inspect()["buildings"]]

    exports, write = [], eg.write_gml_steps

    def counted(job, opt, *a, **k):
        exports.append(opt.scope_gml_ids)
        return write(job, opt, *a, **k)
    eg.write_gml_steps = counted

    # --- repairs
    bpy.ops.object.select_all(action='DESELECT')
    bpy.ops.cgml.repair_all()
    check("Repair All, 3 clean buildings: at most one export", len(exports) <= 1, f"{len(exports)}")
    check("Repair All: the verdict covers all three", len(val.last_checked(bpy.context.scene)) == 3)

    roof = next(o for o in api.find_object(ids[0]).children_recursive if o.get("cgml3_feature") == "RoofSurface")
    bpy.data.objects.remove(roof)
    before = api.validate([ids[0]])["buildings"][ids[0]]["checks"]
    exports.clear()
    bpy.ops.cgml.repair_all()
    after = api.validate([ids[0]])["buildings"][ids[0]]["checks"]
    check("Repair All closes the building without a roof", before and not after, f"{before} -> {after}")
    check("... the two clean ones cost no export of their own", not [e for e in exports if e in ids[1:]], str(exports))

    exports.clear()
    with api.reusing_exports():
        first = api.validate([ids[1]])
        again = api.validate([ids[1]])
        n = len(exports)
        wall = next(o for o in api.find_object(ids[1]).children_recursive if o.get("cgml3_feature") == "WallSurface")
        wall.data.vertices[0].co.z += 0.5
        moved = api.validate([ids[1]])
    check("unchanged building: the second check reads the first one's file", n == 1 and first["path"] == again["path"])
    check("a moved corner is exported again and found", len(exports) == 2 and moved["summary"] != first["summary"],
          f"{first['summary']} -> {moved['summary']}")
    api.validate([ids[1]])
    check("outside the block every check exports", len(exports) == 3, str(len(exports)))
    wall.data.vertices[0].co.z -= 0.5

    # --- busy: blender -b has no window, so the calls are recorded on a stand-in
    calls = []

    def rec(what):
        return lambda *a, **k: calls.append((what, *a))
    real = busy.bpy
    bj.bpy = SimpleNamespace(app=SimpleNamespace(background=False), ops=real.ops, data=real.data, context=real.context)
    window = SimpleNamespace(cursor_modal_set=rec("cursor"), cursor_modal_restore=rec("cursor back"),
                             workspace=SimpleNamespace(status_text_set=rec("text")))
    busy.bpy = SimpleNamespace(
        app=SimpleNamespace(background=False), ops=SimpleNamespace(wm=SimpleNamespace(redraw_timer=rec("redraw"))),
        context=SimpleNamespace(
            window=None, temp_override=lambda **k: nullcontext(),
            window_manager=SimpleNamespace(windows=[window], progress_begin=rec("begin"), progress_update=rec("update"),
                                           progress_end=rec("end"))))

    def restored():
        names = [c[0] for c in calls]
        return (calls[-1] == ("text", None) and names.count("begin") == names.count("end") == 1
                and names[-2] == "cursor back" and busy._window is None and not busy._texts and busy._loop is None)
    try:
        out = os.path.join(tmp, "o.gml")
        bpy.ops.cgml3.export_gml_file(filepath=out)
        texts = [c[1] for c in calls if c[0] == "text"]
        check("export: cursor, progress and text", ("cursor", 'WAIT') in calls
              and "City Modeler: Exporting o.gml: 3 of 3 buildings..." in texts, str(texts))
        check("export: all put back", restored(), str(calls[-4:]))

        calls.clear()
        writer = import_module(name + ".io.writer.exporter")
        real_writer = writer.export_steps

        def broken(*a, **k):
            yield bj.progress(1, 2, "buildings")
            raise RuntimeError("disk full")
        writer.export_steps = broken
        try:
            bpy.ops.cgml3.export_gml_file(filepath=out, citygml_version='3.0')
            failed = "no error"
        except RuntimeError as e:
            failed = str(e)
        finally:
            writer.export_steps = real_writer
        check("export that raises: the error is said", "disk full" in failed, failed)
        check("export that raises: all put back", restored() and len(calls) > 4, str(calls[-4:]))

        calls.clear()
        bpy.ops.cgml.repair_all()
        texts = [c[1] for c in calls if c[0] == "text"]
        check("Repair All: names the building it is at", "City Modeler: Repairing 3 of 3 buildings..." in texts, str(texts))
        check("Repair All: all put back", restored(), str(calls[-4:]))
    finally:
        busy.bpy = bj.bpy = real

    # --- Save into Source File: the question
    exports.clear()
    src = os.path.join(tmp, "src.city.json")
    ec.export_file(bpy.context, src, report=lambda *a: None)
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    bpy.ops.cgml3.import_gml_file(filepath=src, load_mode='ALL')
    root = next(o for o in bpy.data.objects if o.get("cgml3_feature") == "Building" and o.parent is None)
    root["bldg:storeysAboveGround"] = 7
    exports.clear()
    lines = ec.source_dialog_lines(bpy.context, src)
    check("Save into source: the question counts the change", any("1 changed, 0 new, 0 deleted" in x for x in lines),
          str(lines))
    check("Save into source: the question exports nothing", not exports)
    rec_ = ec.save_source(bpy.context, src, report=lambda *a: None)
    check("Save into source: saving exports once", len(exports) == 1 and rec_["changed_count"] == 1, str(exports))

    # --- CityDoctor's limit
    cd = import_module(name + ".shared.citydoctor")
    script = os.path.join(tmp, "slow.cmd" if os.name == "nt" else "slow.sh")
    with open(script, "w", encoding="ascii") as f:
        f.write("@ping -n 30 127.0.0.1\n" if os.name == "nt" else "#!/bin/sh\nsleep 30\n")
    os.chmod(script, 0o755)
    t = time.monotonic()
    try:
        cd.run(script, src, timeout=1)
        said = "no error"
    except RuntimeError as e:
        said = str(e)
    check("CityDoctor: stopped after the limit", "stopped" in said and time.monotonic() - t < 10,
          f"{said}, {time.monotonic() - t:.1f} s")

    print(f"\n{'FAILED: ' + ', '.join(FAILURES) if FAILURES else 'ALL OK'}")
    if FAILURES:
        raise SystemExit(1)


main()
