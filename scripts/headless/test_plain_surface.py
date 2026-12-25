"""A plain-colour surface keeps its own material but shares its shader (memory of an open city and of undo).

- no imported plain material (3.0, 2.0) or drawn building has a Principled node of its own; the materials stay one per surface
- its colour and roughness are exported, also a colour changed on one surface, and come back; the others keep theirs
- emission needs a shader of its own and keeps the colour
- a load that fails takes the shared shader with it

Usage: bash scripts/headless/run_regression.sh <out> test_plain_surface.py
"""
import os
import sys
import tempfile
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "tests"), HERE]

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled, footprint  # noqa: E402
from test_b24_header_tool_strip import check, FAILURES  # noqa: E402

FILES = os.path.join(HERE, "..", "..", "test_files", "Building")


def main():
    ok, name = ensure_addon_enabled()
    if not ok:
        raise SystemExit(name)
    mc, wm = import_module(name + ".shared.materials_common"), import_module(name + ".shared.writer_materials")
    sb, v3 = import_module(name + ".common.builder_support.scene_build"), import_module(name + ".common.builder_support.v3.materials")
    tmp = tempfile.mkdtemp(prefix="cgml_plain_")

    def new_scene():
        bpy.ops.wm.read_homefile(use_empty=True)
        ensure_addon_enabled()
        bpy.context.scene.world = bpy.data.worlds.new("World")

    def opened(path):
        new_scene()
        bpy.ops.cgml3.import_gml_file(filepath=path, load_mode='ALL')

    def look(m):
        x3d = wm.extract_x3d_params_from_material(m)
        return tuple(round(v, 4) for v in (*wm.extract_base_color_rgba(m), x3d["shininess"], *x3d["emissiveColor"]))

    def looks():
        return {m["gml_polygon_id"]: look(m) for m in bpy.data.materials if m.get("gml_polygon_id")}

    def shared(m):
        return mc.surface_shader(m).type == 'GROUP'

    for v in "23":
        opened(os.path.join(FILES, f"Railway_Scene_LoD3_CityGML{v}_Building_only.gml"))
        mats = [m for m in bpy.data.materials if m.get("gml_polygon_id") and not wm.extract_x3d_params_from_material(m)["emissiveColor"][0]
                and not any(n.type == 'TEX_IMAGE' for n in m.node_tree.nodes)]
        own = [m.name for m in mats if not shared(m)]
        check(f"{v}.0: every plain material shares its shader", len(mats) > 50 and not own, f"{len(mats)}, own {own[:3]}")
        check(f"{v}.0: one shared shader", [g.name for g in bpy.data.node_groups] == [mc.PLAIN_GROUP])

    new_scene()
    bpy.ops.cgml.building_new(points=footprint())
    mats = [m for m in bpy.data.materials if m.get("gml_polygon_id")]
    check("drawn building: six materials, one shader", len(mats) == 6 and all(map(shared, mats)), f"{len(mats)}")
    roof = next(m for m in mats if m.get("SurfaceTyp") == "RoofSurface")
    # what the Material tab sets: the colour of the surface and the one of Solid shading
    roof.diffuse_color = roof.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (0.1, 0.2, 0.6, 1.0)
    before = looks()
    check("only that roof changed", sum(v[:3] == (0.1, 0.2, 0.6) for v in before.values()) == 1)
    path = os.path.join(tmp, "out.gml")
    bpy.ops.cgml3.export_gml_file(filepath=path, citygml_version="3.0")
    opened(path)
    after = looks()
    near = before.keys() == after.keys() and all(abs(a - b) < 0.002 for k in before for a, b in zip(before[k], after[k]))
    check("colours and shininess come back", near, f"{before} -> {after}")
    check("the reopened file shares its shader too", all(shared(m) for m in bpy.data.materials if m.get("gml_polygon_id")))

    mat = next(m for m in bpy.data.materials if m.get("gml_polygon_id"))
    was = look(mat)
    v3._apply_x3d_optics(mat, (*was[:4], 0.25, 0.5, 0.0, 0.0))
    check("emission: a shader of its own, same colour", not shared(mat) and look(mat) == (*was[:4], 0.75, 0.5, 0.0, 0.0), look(mat))
    check("... linked to the output", mat.node_tree.nodes["Principled BSDF"].outputs["BSDF"].is_linked and len(mat.node_tree.nodes) == 2)

    new_scene()
    try:
        with sb.SceneBuild() as build:
            v3.get_or_create_material_by_name("a", None, (0.5, 0.5, 0.5), build.materials)
            made = len(bpy.data.node_groups)
            raise KeyError
    except KeyError:
        pass
    check("a load that ends early leaves nothing", made == 1 and not len(bpy.data.node_groups) and not len(bpy.data.materials))

    print("FAILURES:", FAILURES)
    sys.exit(1 if FAILURES else 0)


main()
