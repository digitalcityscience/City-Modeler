"""3DT-1: load remote 3D Tiles as plain context meshes, then adopt, export and authenticate.

Synthetic fixture (scripts/tests/tiles3d_fixtures.py); no network beyond 127.0.0.1.
Checks: whole buildings around a lon/lat point (100 m), exact placement on the World origin, plain
meshes (no gml_id, not exported), source id + internal UUID, unsupported structures reported, no
duplicate on a second load, textures on/off, weld/planar optional, geometry check, Make City Object
identity policy (same / new / conflict), export identity conflict, Bearer auth with the secret never
in the .blend, the scene or the load record.

Usage (isolated profile, see tickets/README.md):
  bash scripts/headless/run_regression.sh <out> test_3dt01_tiles3d_load.py
"""
import http.server
import json
import os
import sys
import tempfile
import threading
import uuid
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))

import bpy  # noqa: E402
import numpy as np  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402
import tiles3d_fixtures as fx  # noqa: E402

FAILURES = []


def check(label, cond, detail=""):
    print(f"  [{'OK' if cond else 'FAIL'}] {label}" + (f" - {detail}" if detail else ""))
    if not cond:
        FAILURES.append(label)


def tile_objects():
    return {o.name: o for o in bpy.context.scene.objects if o.get("tiles3d_source_id")}


def last():
    return json.loads(bpy.context.scene["cgml3_tiles3d_last"])


def select_only(*objs):
    for o in bpy.context.scene.objects:
        o.select_set(False)
    for o in objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = objs[0] if objs else None


def load(**kw):
    p = bpy.context.scene.cgml3_tiles3d
    for k, v in kw.items():
        setattr(p, k, v)
    try:
        return bpy.ops.cgml3.tiles3d_load()
    except RuntimeError as exc:   # an ERROR report raises in background mode
        return str(exc)


def main():
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    tmp = tempfile.mkdtemp(prefix="cm3dt_")
    os.environ["CGML3_INDEX_CACHE_DIR"] = os.path.join(tmp, "cache", "index")   # tiles cache beside it
    es = import_module(f"{addon}.shared.export_scope")
    creds = import_module(f"{addon}.citydb.credentials")
    t3 = import_module(f"{addon}.ops.tiles3d")
    gr = import_module(f"{addon}.shared.georef")
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    fix = fx.write_fixture(os.path.join(tmp, "tiles"))
    from pyproj import Transformer
    lon, lat = Transformer.from_crs(fx.CRS, "EPSG:4326", always_xy=True).transform(*fix["center"])

    p = bpy.context.scene.cgml3_tiles3d
    check("Hamburg LoD3 is the default endpoint",
          p.source == "HH_LOD3" and p.url.endswith("/LoD3_untexturiert/tileset.json") and p.buffer_m == 100.0)
    # catalog.json presets: label carries country and place for the search popup; choosing one brings URL + point
    items = {i.identifier: i for i in p.bl_rna.properties["source"].enum_items}
    geo = import_module(f"{addon}.shared.tiles3d.geo")
    check("every catalog source is offered, labelled 'country › place — name'",
          set(geo.PRESETS) | {"CUSTOM"} == set(items)
          and items["PL_POZ_LOD2"].name.startswith("Poland › Poznan (Poznań) — ")
          and items["HH_LOD2"].value == 1, str(len(items)))
    p.source = "DE_BY_LOD2_VCM"
    check("a preset sets its URL and Lon/Lat point", p.url == geo.PRESETS["DE_BY_LOD2_VCM"].url
          and abs(p.lon - 11.5755) < 1e-4 and abs(p.lat - 48.1374) < 1e-4)
    check("source search operator registered", hasattr(bpy.types, "CGML3_OT_Tiles3DSearchSource")
          or "tiles3d_search_source" in dir(bpy.ops.cgml3))
    bpy.ops.cgml3.tiles3d_search_source('EXEC_DEFAULT', source="NL_RTM_LOD2_TEX")
    check("search result becomes the source", p.source == "NL_RTM_LOD2_TEX" and p.with_textures)
    p.source, p.url = "CUSTOM", fix["url"]
    for k, v in fx.source_kwargs().items():
        setattr(p, k, v)
    p.aoi_mode, p.lon, p.lat = 'COORDINATE', lon, lat

    # --- 1 load
    res = load()
    objs = tile_objects()
    glb_name = next((n for n in objs if n.startswith("glbtile.glb#")), None)
    names = set(objs) - {glb_name} | ({"BLDG_GLB"} if glb_name else set())
    check("buildings around the point loaded whole", res == {'FINISHED'} and names == fix["inside_100m"],
          f"{res} {sorted(objs)}")
    rec = last()
    check("unsupported structures reported", {"IMPLICIT_TILING", "CONTENT_PNTS"} <= set(rec["notes"]), str(rec["notes"]))
    w = gr.world()
    check("empty scene got the source's CRS and an origin", w is not None and w.get(gr.CRS) == fx.CRS
          and (float(w[gr.X_ORIGIN]), float(w[gr.Y_ORIGIN])) == (564900.0, 5934300.0))
    origin = np.array([float(w[gr.X_ORIGIN]), float(w[gr.Y_ORIGIN]), float(w[gr.Z_ORIGIN])])
    a = objs.get("BLDG_A")
    if a is not None:
        verts = np.array([tuple(a.matrix_world @ v.co) for v in a.data.vertices]) + origin
        exp = fix["buildings"]["BLDG_A"][0]
        d = np.sqrt(((exp[:, None] - verts[None]) ** 2).sum(-1)).min(1).max()
        check("placed exactly on the World origin (< 1 mm)", d < 1e-3, f"{d:.6f} m")
        check("source triangles kept as they are", len(a.data.polygons) == 12 and len(a.data.vertices) == 8)
        check("plain mesh: no gml_id, not a feature, skipped on export",
              "gml_id" not in a and "cgml3_feature" not in a and es.is_plain_blender_object(a))
        check("source id + internal UUID + source keys",
              a["tiles3d_source_id"] == "BLDG_A" and str(uuid.UUID(a["tiles3d_uuid"])) == a["tiles3d_uuid"]
              and a["cgml3_source_kind"] == "3dtiles" and a["tiles3d_url"] == fix["url"])
        check("broken attribute key repaired", a.get("tiles3d:Grundhöhe NN") == fx.GROUND
              and "tiles3d:GrundhÃ¶he NN" not in a, str(list(a.keys())))
        chk = json.loads(a.get("tiles3d_geometry_check", "{}"))
        check("geometry checked on load", chk.get("closed") is True and chk.get("codes") == {}, str(chk))
        check("in its own collection", a.users_collection[0].name.startswith("3D Tiles: "))
    check("World georef counts as in use with only 3D Tiles objects", gr.georef_in_use() and gr.scene_crs_lock() == fx.CRS)

    # --- 2 no duplicate
    before = len(tile_objects())
    load()
    check("second load adds nothing", len(tile_objects()) == before
          and last()["stats"]["buildings_already_in_scene"] >= len(fix["inside_100m"]), str(last()["stats"]))

    # --- 3 textures and cleanup options
    for n in ("BLDG_TEX", "BLDG_B"):
        bpy.data.objects.remove(tile_objects()[n])
    load(with_textures=True, planar=True)
    objs = tile_objects()
    tex = objs.get("BLDG_TEX")
    img = None
    if tex is not None and tex.data.materials:
        nodes = tex.data.materials[0].node_tree.nodes
        img = next((n.image for n in nodes if n.type == 'TEX_IMAGE'), None)
    check("textures: UVs and a packed image", tex is not None and len(tex.data.uv_layers) == 1
          and img is not None and img.packed_file is not None)
    b = objs.get("BLDG_B")
    check("weld + planar on request: box becomes 6 quads", b is not None and len(b.data.polygons) == 6
          and len(b.data.vertices) == 8, f"{len(b.data.polygons) if b else None}")
    load(with_textures=False, planar=False)

    # --- 4 export skips plain meshes
    gml = os.path.join(tmp, "plain.gml")
    try:
        bpy.ops.cgml3.export_gml_file(filepath=gml, citygml_version="3.0")
    except RuntimeError:
        pass
    text = open(gml, encoding="utf-8").read() if os.path.exists(gml) else ""
    check("plain 3D Tiles meshes are not exported", "BLDG_" not in text)

    # --- 5 adoption
    objs = tile_objects()
    select_only(objs["BLDG_A"])
    bpy.ops.cgml.make_citygml(identity='SAME')
    a = objs["BLDG_A"]
    check("SAME: source id becomes the gml:id", a.get("gml_id") == "BLDG_A" and a.get("cgml3_feature") == "Building"
          and a.get("tiles3d_adoption") == "SAME" and a.get("tiles3d_source_id") == "BLDG_A")
    sids = {str(a.data.materials[p.material_index].get("con_surface_id")) for p in a.data.polygons}
    check("adopted: triangles merged into polygons, one surface per plane",
          len(a.data.polygons) == 6 and len(sids) == 6 and "None" not in sids, f"{len(a.data.polygons)} {sids}")
    select_only(objs["BLDG_B"])
    bpy.ops.cgml.make_citygml(identity='NEW')
    bb = objs["BLDG_B"]
    check("NEW: a new gml:id, source id kept as reference",
          str(bb.get("gml_id", "")).startswith("UUID_") and bb.get("tiles3d_source_id") == "BLDG_B")
    if glb_name:
        g = objs[glb_name]
        select_only(g)
        bpy.ops.cgml.make_citygml(identity='SAME')
        check("SAME with a made-up id falls back to a new id", g.get("gml_id") != glb_name
              and g.get("tiles3d_adoption") == "NEW")
    bpy.ops.mesh.primitive_cube_add(size=4, location=(300, 300, 2))
    other = bpy.context.active_object
    bpy.ops.cgml.make_citygml()
    other["gml_id"] = "BLDG_CMPT"
    cm = objs["BLDG_CMPT"]
    select_only(cm)
    try:
        bpy.ops.cgml.make_citygml(identity='SAME')
    except RuntimeError:
        pass
    check("adoption refused when the gml:id is taken", "cgml3_feature" not in cm and "gml_id" not in cm)

    # --- 6 export identity conflict
    other["gml_id"] = "BLDG_A"
    check("conflict detected", es.identity_conflicts(bpy.context.scene).get("BLDG_A") is not None)
    gml2 = os.path.join(tmp, "conflict.gml")
    try:
        r = bpy.ops.cgml3.export_gml_file(filepath=gml2, citygml_version="3.0")
    except RuntimeError as exc:
        r = str(exc)
    check("export refused on an identity conflict", not os.path.exists(gml2) and "identity conflict" in str(r), str(r))
    bpy.data.objects.remove(other)
    gml3 = os.path.join(tmp, "adopted.gml")
    try:
        bpy.ops.cgml3.export_gml_file(filepath=gml3, citygml_version="3.0")
    except RuntimeError:
        pass
    text = open(gml3, encoding="utf-8").read() if os.path.exists(gml3) else ""
    check("adopted building exported under its source id", 'gml:id="BLDG_A"' in text)

    # --- 7 authentication (Bearer over localhost), secret never saved
    r = load(url=fix["url"] + "?api_key=abc")
    check("a key in the URL query is refused and removed from the field",
          "query parameter" in str(r) and "api_key" not in p.url, str(r))
    r = load(url="https://user:pw@example.org/tileset.json")
    check("credentials in the URL are refused", "not in the URL" in str(r), str(r))
    token = "tok-" + uuid.uuid4().hex
    seen = []

    class H(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=os.path.dirname(fix["path"]), **k)

        def log_message(self, *a):
            pass

        def do_GET(self):
            seen.append(self.headers.get("Authorization"))
            if self.headers.get("Authorization") != f"Bearer {token}":
                self.send_response(401)
                self.end_headers()
                return
            super().do_GET()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        for o in list(tile_objects().values()):
            bpy.data.objects.remove(o)
        p.url = f"http://127.0.0.1:{srv.server_address[1]}/tileset.json"
        p.auth_kind = "BEARER"
        r = load()
        check("no stored credentials: load refused", r != {'FINISHED'} and not tile_objects(), str(r))
        creds.store(t3.credential_key(p), "wrong", remember=False)
        r = load()
        check("rejected credentials reported", "rejected" in str(r) and not tile_objects(), str(r))
        creds.store(t3.credential_key(p), token, remember=False)
        r = load()
        check("Bearer load works", r == {'FINISHED'} and len(tile_objects()) == len(fix["inside_100m"]), str(r))
        check("every request carried the token", seen and seen[-1] == f"Bearer {token}")
        blend = os.path.join(tmp, "saved.blend")
        bpy.ops.wm.save_as_mainfile(filepath=blend, copy=True, compress=False)
        data = open(blend, "rb").read()
        check("token not in the .blend", token.encode() not in data and token[4:].encode() not in data)
        check("token not in the load record or properties",
              token not in bpy.context.scene["cgml3_tiles3d_last"]
              and all(token not in str(v) for o in bpy.data.objects for v in o.values()))
        cache = os.path.join(tmp, "cache", "tiles")
        nss = sorted(os.listdir(cache))
        check("authenticated cache kept apart", any(n.startswith("auth-") for n in nss)
              and all(token not in n for n in nss), str(nss))
    finally:
        srv.shutdown()
        creds.forget(t3.credential_key(p))

    # --- 8 panel draw code references only existing properties / operators (no UI in -b)
    class Layout:
        def __init__(self):
            self.props, self.ops = [], []

        def __getattr__(self, name):
            return lambda *a, **k: self

        def prop(self, data, name, **k):
            self.props.append((data, name))
            return self

        def operator(self, idname, **k):
            self.ops.append(idname)
            return type("Op", (), {})()

    panel_mod = import_module(f"{addon}.ui.tiles3d_panel")
    wf = import_module(f"{addon}.ui.workflow_panels")
    lay = Layout()
    for kind, source, mode in (("NONE", "HH_LOD3", 'SELECTION'), ("HEADERS", "CUSTOM", 'COORDINATE')):
        p.auth_kind, p.source, p.aoi_mode = kind, source, mode
        for cls in panel_mod.classes:   # the source panel and its Options
            cls.draw(type("P", (), {"layout": lay})(), bpy.context)
    plain = bpy.data.objects.new("PlainProbe", bpy.data.meshes.new("PlainProbe"))
    plain["tiles3d_source_id"] = "X"
    wf.CGML3_PT_Edit._draw_plain(None, lay, bpy.context, plain)
    bad = [n for d, n in lay.props if not hasattr(d, n)]
    ops_missing = [i for i in lay.ops if not hasattr(getattr(bpy.ops, i.split(".")[0]), i.split(".")[1])]
    check("panel draws only existing properties and operators", not bad and not ops_missing and len(lay.props) > 10,
          f"{bad} {ops_missing}")

    print(f"3DT-1 headless: {len(FAILURES)} failure(s)")
    if FAILURES:
        raise SystemExit(1)


main()
