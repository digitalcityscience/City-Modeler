"""Open tab: one source at a time (File | Database | Online), the Developer box, the Where rule without a scene CRS.

Reads the panels as text through ui_dump's recording layout.

Usage: bash scripts/headless/run_regression.sh <out> test_open_sources.py
"""
import os
import sys
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "tests"), os.path.join(HERE, "pydeps")]

import bpy  # noqa: E402

import ui_dump  # noqa: E402

FAILURES = []


def check(label, cond, detail=""):
    print(f"  [{'OK' if cond else 'FAIL'}] {label}" + (f" - {detail}" if detail else ""))
    if not cond:
        FAILURES.append(label)


def open_tab(source, kind='TILES3D'):
    wm = bpy.context.window_manager
    wm.cgml_panel_tab, wm.cgml_open_source, wm.cgml_online_kind = 'OPEN', source, kind
    with bpy.context.temp_override(**ui_dump.area('PROPERTIES', 'WINDOW')):
        return "\n".join(ui_dump.right_panel())


def main():
    ui_dump.enable()
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj)
    wm, view = bpy.context.window_manager, bpy.context.preferences.view
    view.show_developer_ui = False
    check("File and 3D Tiles are the defaults", (wm.cgml_open_source, wm.cgml_online_kind) == ('FILE', 'TILES3D'))

    # --- each source draws its own controls and nothing of the others
    own = {("FILE", "TILES3D"): "cgml3.browse_gml_file", ("DATABASE", "TILES3D"): "cgml3.db_profile_add",
           ("ONLINE", "TILES3D"): "cgml3.tiles3d_load", ("ONLINE", "CITYJSON"): "cgml3.cityjson_url_load"}
    for key, mine in own.items():
        text = open_tab(*key)
        check(f"{key}: draws without an error", "!!" not in text, text if "!!" in text else "")
        seen = [op for op in own.values() if f"({op}" in text]
        check(f"{key}: only its own source", seen == [mine], str(seen))
        check(f"{key}: Import Filters for File and Database only", ("Import Filters" in text) == (key[0] != "ONLINE"))
        check(f"{key}: Scene Origin & Alignment below every source", "Scene Origin & Alignment" in text)

    # --- Developer Extras
    cf = sys.modules[ui_dump.ADDON + ".common.code_freshness"]
    real, cf.changed_since_load = cf.changed_since_load, lambda now=None: []
    try:
        bpy.context.scene.cgml3.filter_ui_show_advanced = True
        dev = ("cgml3.reload_addon", "Run mesh validate()", "Export Debug (Console)")
        text = open_tab('FILE')
        check("no developer items without Developer Extras", not any(t in text for t in dev))
        view.show_developer_ui = True
        text = open_tab('FILE')
        check("developer items with Developer Extras", all(t in text for t in dev), str([t for t in dev if t not in text]))
        view.show_developer_ui = False
        cf.changed_since_load = lambda now=None: ["x.py"]
        check("changed files on disk always show the Reload box", "changed since: x.py" in open_tab('FILE'))
    finally:
        cf.changed_since_load = real

    # --- Where: without a scene CRS only Lon / Lat works, whatever is stored
    gr = sys.modules[ui_dump.ADDON + ".shared.georef"]
    p = bpy.context.scene.cgml3_tiles3d
    p.aoi_mode = 'SELECTION'
    check("no scene CRS: the load operators read Lon / Lat", p.aoi_mode == 'COORDINATE', p.aoi_mode)
    for kind in ('TILES3D', 'CITYJSON'):
        check(f"no scene CRS: {kind} draws the place search", "cgml3.find_place" in open_tab('ONLINE', kind))
    geocode = import_module(ui_dump.ADDON + ".shared.geocode")
    real, geocode.search = geocode.search, lambda place: (9.99, 53.55, place)
    p.place = "Hamburg"
    bpy.ops.cgml3.find_place()
    check("Find Place fills in Lon / Lat", (round(p.lon, 2), round(p.lat, 2)) == (9.99, 53.55), (p.lon, p.lat))
    geocode.search, p.aoi_mode = real, 'SELECTION'
    p.place = " "
    try:
        bpy.ops.cgml3.find_place()
        said = ""
    except RuntimeError as exc:
        said = str(exc)
    check("Find Place without a place says why", "place" in said.lower() and p.lon != 0, said)
    world = gr.georef_world(bpy.context.scene)
    world[gr.CRS], world[gr.X_ORIGIN], world[gr.Y_ORIGIN], world[gr.MANUAL_ORIGIN] = "EPSG:25832", 0.0, 0.0, True
    check("with a scene CRS the stored choice counts", p.aoi_mode == 'SELECTION', p.aoi_mode)
    check("with a scene CRS Selection draws no place search", "cgml3.find_place" not in open_tab('ONLINE'))

    print(f"Open sources: {len(FAILURES)} failure(s)")
    if FAILURES:
        raise SystemExit(1)


main()
