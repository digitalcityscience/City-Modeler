"""Textures of a CityGML file: with "Export textures" on, an exported file has the same textured surfaces when it is
opened again, also when the image files are gone (packed); off (the default), the result says what is left out.

Usage: bash scripts/headless/run_regression.sh <out> test_texture_roundtrip.py
"""
import filecmp
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402

EXAMPLES = os.path.join(HERE, "..", "..", "Schema", "citygml_2", "examples", "2.0", "appearance")
FAILURES = []


def check(label, cond, detail=""):
    print(f"  [{'OK' if cond else 'FAIL'}] {label}" + (f" - {detail}" if detail else ""))
    if not cond:
        FAILURES.append(label)


def load(path):
    bpy.ops.wm.read_homefile(use_empty=True, use_factory_startup=False)
    bpy.ops.cgml3.import_gml_file(filepath=path, load_mode='ALL')


def textured():
    """``(surfaces with a loaded image, sorted names of the images)``"""
    n, names = 0, set()
    for o in bpy.context.scene.objects:
        for p in (o.data.polygons if o.type == 'MESH' else ()):
            m = o.data.materials[p.material_index] if p.material_index < len(o.data.materials) else None
            for node in (m.node_tree.nodes if m and m.node_tree else ()):
                if node.type == 'TEX_IMAGE' and node.image and node.image.size[0]:
                    n += 1
                    names.add(os.path.splitext(node.image.name)[0])
                    break
    return n, sorted(names)


def main():
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    tmp = tempfile.mkdtemp(prefix="cmtex_")
    for name in ("Appearance-EPSG25832.gml", "Appearance_TexCoord-Example.gml"):
        folder = os.path.join(tmp, name[:12] + name[-12:-4])
        shutil.copytree(EXAMPLES, os.path.join(folder, "in"))
        load(os.path.join(folder, "in", name))
        before = textured()
        for on in (False, True):
            bpy.context.scene.cgml3.export_textures = on
            out = os.path.join(folder, "on" if on else "off", "out.gml")
            os.makedirs(os.path.dirname(out))
            bpy.ops.cgml3.export_gml_file(filepath=out, citygml_version='3.0')
            notes = json.loads(bpy.context.scene["cgml_last_export"]).get("notes")
            check(f"{name}: {'nothing is left out' if on else 'the result says that textures are left out'}",
                  notes is None if on else "Textures of " in notes[0] and "not written" in notes[0], notes)
        images = [i for i in bpy.data.images if i.source == 'FILE' and i.size[0]]
        for i in images:
            i.pack()
        shutil.rmtree(os.path.join(folder, "in"))
        packed = os.path.join(folder, "packed", "out.gml")
        os.makedirs(os.path.dirname(packed))
        bpy.ops.cgml3.export_gml_file(filepath=packed, citygml_version='3.0')
        folders = [os.path.join(os.path.dirname(p), "appearance") for p in (out, packed)]
        check(f"{name}: packed images are written, byte for byte", images and filecmp.cmpfiles(
            *folders, sorted(os.listdir(folders[0])), shallow=False)[1:] == ([], []), str(os.listdir(folders[1])))
        for i in images:
            i.unpack(method='REMOVE')
        bpy.ops.cgml3.export_gml_file(filepath=os.path.join(folder, "gone.gml"), citygml_version='3.0')
        rec = json.loads(bpy.context.scene["cgml_last_export"])
        check(f"{name}: images that are gone are said", rec["no_image"] and "image file is missing" in rec["notes"][0], rec["notes"])
        load(packed)
        after = textured()
        check(f"{name}: the same textured surfaces after export and opening again", before[0] and before == after,
              f"{before} -> {after}")
    shutil.rmtree(tmp, ignore_errors=True)
    print("FAILED:" if FAILURES else "ALL OK", FAILURES)
    if FAILURES:
        raise SystemExit(1)


main()
