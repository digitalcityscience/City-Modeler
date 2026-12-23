"""3DT-2: a textured 3D Tiles building keeps its texture through Make City Object; the Save tab's
"Export textures" (off by default) decides whether CityGML 3.0 / 2.0 and CityJSON write it.

Synthetic fixture (scripts/tests/tiles3d_fixtures.py, BLDG_TEX: b3dm with TEXCOORD_0 and an embedded PNG);
no network beyond the local folder. The loaded image is packed (its temporary file is gone), so the
writers must take the image bytes from the .blend.

Usage (isolated profile, see tickets/README.md):
  bash scripts/headless/run_regression.sh <out> test_3dt02_texture_export.py
"""
import json
import os
import sys
import tempfile
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402
import tiles3d_fixtures as fx  # noqa: E402

FAILURES = []


def check(label, cond, detail=""):
    print(f"  [{'OK' if cond else 'FAIL'}] {label}" + (f" - {detail}" if detail else ""))
    if not cond:
        FAILURES.append(label)


def images_of(obj):
    out = set()
    for m in obj.data.materials:
        if m and m.use_nodes:
            out |= {n.image for n in m.node_tree.nodes if n.type == 'TEX_IMAGE' and n.image}
    return out


def main():
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    tmp = tempfile.mkdtemp(prefix="cm3dt2_")
    os.environ["CGML3_INDEX_CACHE_DIR"] = os.path.join(tmp, "cache", "index")
    api = import_module(f"{addon}.shared.agent_api")
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    fix = fx.write_fixture(os.path.join(tmp, "tiles"))
    from pyproj import Transformer
    lon, lat = Transformer.from_crs(fx.CRS, "EPSG:4326", always_xy=True).transform(*fix["center"])
    p = bpy.context.scene.cgml3_tiles3d
    p.source, p.url = "CUSTOM", fix["url"]
    for k, v in fx.source_kwargs().items():
        setattr(p, k, v)
    p.aoi_mode, p.lon, p.lat, p.with_textures = 'COORDINATE', lon, lat, True
    bpy.ops.cgml3.tiles3d_load()
    tex = next((o for o in bpy.context.scene.objects if o.get("tiles3d_source_id") == "BLDG_TEX"), None)
    check("loaded with a packed image and UVs", tex is not None and len(tex.data.uv_layers) == 1
          and any(i.packed_file for i in images_of(tex)))
    if tex is None:
        raise SystemExit(1)

    for o in bpy.context.scene.objects:
        o.select_set(o is tex)
    bpy.context.view_layer.objects.active = tex
    bpy.ops.cgml.make_citygml(identity='SAME')
    imgs = images_of(tex)
    check("Make City Object keeps the image and the UVs", tex.get("cgml3_feature") and imgs
          and len(tex.data.uv_layers) >= 1, f"{len(imgs)} images, {len(tex.data.uv_layers)} uv layers")
    textured = sum(1 for p_ in tex.data.polygons if images_of_slot(tex, p_.material_index))
    check("every surface still carries the texture", textured == len(tex.data.polygons),
          f"{textured}/{len(tex.data.polygons)}")

    gid = str(tex["gml_id"])
    check("Export textures is off by default", bpy.context.scene.cgml3.export_textures is False)
    for on in (False, True):
        tag = "on" if on else "off"
        for ver in ("3.0", "2.0"):
            out = os.path.join(tmp, f"v{ver[0]}_{tag}")
            os.makedirs(out)
            path = os.path.join(out, "tex.gml")
            r = api.export(path, ver, scope="IDS", gml_ids=[gid], textures=on)
            text = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
            app_dir = os.path.join(out, "appearance")
            files = os.listdir(app_dir) if os.path.isdir(app_dir) else []
            sizes = [os.path.getsize(os.path.join(app_dir, f)) for f in files]
            has = "ParameterizedTexture" in text and "textureCoordinates" in text
            check(f"CityGML {ver} textures {tag}: ParameterizedTexture {'written' if on else 'not written'}",
                  r.get("ok") and has == on, str(r.get("message"))[:200])
            check(f"CityGML {ver} textures {tag}: image file {'written' if on else 'not written'}",
                  (bool(files) and all(s > 0 for s in sizes)) if on else not files, f"{files} {sizes}")
            if on and text:
                bad = uv_count_mismatches(path)
                check(f"CityGML {ver}: one texture coordinate pair per ring point (closing point included)",
                      not bad, str(bad[:3]))
        out = os.path.join(tmp, f"cj_{tag}")
        os.makedirs(out)
        path = os.path.join(out, "tex.city.json")
        r = api.export(path, "3.0", scope="IDS", gml_ids=[gid], format="cityjson", textures=on)
        doc = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
        app = doc.get("appearance") or {}
        imgs = [t.get("image") for t in app.get("textures") or []]
        geoms = [g for o in doc.get("CityObjects", {}).values() for g in o.get("geometry") or []]
        textured = [g for g in geoms if g.get("texture")]
        if on:
            check("CityJSON textures on: appearance, texture vertices and per-geometry values",
                  r.get("ok") and imgs and app.get("vertices-texture") and textured, str(r.get("message"))[:300])
            check("CityJSON textures on: the image file exists next to it", imgs and all(
                os.path.isfile(os.path.join(out, f)) and os.path.getsize(os.path.join(out, f)) > 0 for f in imgs),
                str(imgs))
            vals = next(iter(textured[0]["texture"].values()))["values"] if textured else []
            flat = vals[0] if textured and textured[0]["type"] == "Solid" else vals
            check("CityJSON textures on: every surface of the building has texture values",
                  flat and all(v != [[None]] for v in flat), str(flat)[:200])
        else:
            check("CityJSON textures off: no appearance", r.get("ok") and not app and not textured
                  and not os.path.isdir(os.path.join(out, "appearance")), str(r.get("message"))[:300])
    check("Export textures is off again after the calls", bpy.context.scene.cgml3.export_textures is False)

    # CityJSONSeq: the feature line carries its own appearance, the header none
    out = os.path.join(tmp, "seq")
    os.makedirs(out)
    path = os.path.join(out, "tex.city.jsonl")
    r = api.export(path, "3.0", scope="IDS", gml_ids=[gid], format="cityjson", seq=True, textures=True)
    lines = [json.loads(line) for line in open(path, encoding="utf-8")] if os.path.exists(path) else []
    feat = next((f for f in lines[1:] if f.get("id") == gid), {})
    app = feat.get("appearance") or {}
    check("CityJSONSeq textures: in the feature line, not in the header", r.get("ok") and lines
          and "appearance" not in lines[0] and app.get("textures") and app.get("vertices-texture"),
          str(r.get("message"))[:300])
    check("CityJSONSeq textures: the image file exists", all(
        os.path.isfile(os.path.join(out, t["image"])) for t in app.get("textures") or [{"image": "?"}]))

    print("FAILED:" if FAILURES else "ALL OK", FAILURES)
    if FAILURES:
        raise SystemExit(1)


def uv_count_mismatches(path):
    """[(ring id, points, uv pairs)] where a TexCoordList does not match its ring."""
    from lxml import etree

    def ln(e):
        return e.tag.rsplit("}", 1)[-1] if isinstance(e.tag, str) else ""

    root = etree.parse(path).getroot()
    points = {}
    for r in (e for e in root.iter() if ln(e) == "LinearRing"):
        rid = next((v for k, v in r.attrib.items() if k.endswith("}id")), "")
        pl = [e for e in r if ln(e) == "posList"]
        points[rid] = len(pl[0].text.split()) // 3 if pl else sum(1 for e in r if ln(e) == "pos")
    out = []
    for tcl in (e for e in root.iter() if ln(e) == "TexCoordList"):
        for c, r in zip([e for e in tcl if ln(e) == "textureCoordinates"], [e for e in tcl if ln(e) == "ring"]):
            rid, n = r.text.strip().lstrip("#"), len(c.text.split()) // 2
            if points.get(rid) != n:
                out.append((rid, points.get(rid), n))
    return out


def images_of_slot(obj, idx):
    m = obj.data.materials[idx] if idx < len(obj.data.materials) else None
    return m and m.use_nodes and any(n.type == 'TEX_IMAGE' and n.image for n in m.node_tree.nodes)


main()
