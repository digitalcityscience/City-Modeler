"""Check tab: findings and repairs live there, Save holds none of them, an empty scene has one way on, repairs ask first.

Reads the panels as text through ui_dump's recording layout.

Usage: bash scripts/headless/run_regression.sh <out> test_check_tab.py
"""
import os
import sys
from importlib import import_module
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "tests"), os.path.join(HERE, "pydeps")]

import bpy  # noqa: E402

import ui_dump  # noqa: E402
from addon_test_utils import footprint  # noqa: E402

FAILURES = []
STEPS = ("cgml.check_geometry", "cgml.repair_geometry", "cgml.fix_planarity", "cgml.fix_finding", "cgml.check_planarity",
         "cgml.citydoctor_", "cgml.validate_", "cgml3.sync_")


def check(label, cond, detail=""):
    print(f"  [{'OK' if cond else 'FAIL'}] {label}" + (f" - {detail}" if detail else ""))
    if not cond:
        FAILURES.append(label)


def tab(name, target='FILE'):
    wm = bpy.context.window_manager
    wm.cgml_panel_tab, wm.cgml_save_target = name, target
    with bpy.context.temp_override(**ui_dump.area('PROPERTIES', 'WINDOW')):
        text = "\n".join(ui_dump.right_panel())
    check(f"{name} {target}: draws without an error", "!!" not in text, text if "!!" in text else "")
    return text


def asked(op_class, **props):
    """What the operator's question says, or None when it runs without one."""
    seen = []

    def confirm(op, event, **kw):
        seen.append(kw)
        return {'RUNNING_MODAL'}
    ctx = SimpleNamespace(scene=bpy.context.scene, selected_objects=bpy.context.selected_objects,
                          active_object=bpy.context.active_object,
                          window_manager=SimpleNamespace(invoke_confirm=confirm))
    op = SimpleNamespace(bl_label=op_class.bl_label, bl_rna=op_class.bl_rna, report=lambda *a: None,
                         execute=lambda c: {'FINISHED'}, **props)
    op_class.invoke(op, ctx, None)
    return seen[0] if seen else None


def main():
    ui_dump.enable()
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj)
    val = import_module(ui_dump.ADDON + ".ops.validation")
    plan = import_module(ui_dump.ADDON + ".ops.planarity")

    # --- empty scene: one line and one button
    for name, target in (("EDIT", 'FILE'), ("CHECK", 'FILE'), ("SAVE", 'FILE'), ("SAVE", 'DATABASE')):
        text = tab(name, target)
        ours = [line.split("(")[-1].split(")")[0].split(" ")[0] for line in text.splitlines()
                if "(cgml" in line]
        check(f"empty scene, {name} {target}: only Open a City Model",
              text.count("Nothing open yet") == 1 and ours == ["cgml.goto_tab"], str(ours))
    bpy.ops.cgml.goto_tab(tab='OPEN', source='DATABASE')
    wm = bpy.context.window_manager
    check("goto_tab opens the tab and the source", (wm.cgml_panel_tab, wm.cgml_open_source) == ('OPEN', 'DATABASE'))

    # --- a building
    bpy.ops.cgml.building_new(points=footprint())
    text = tab("CHECK")
    check("Check: verdict before a check", "Not checked yet" in text)
    check("Check: holds the check and the repairs", all(f"({s}" in text for s in STEPS[:3]))
    check("Repairs: the two opening buttons, no panel of their own", "Openings (tolerance 1 cm)" in text
          and "[button] Fit Opening to Wall Hole {" in text and "[button] Fit Wall Hole to Opening {" in text
          and "Openings and Wall Holes" not in text)
    check("Help says where an agent's repairs wait", '"Changes to Review"' in text)

    # --- Save > File: the line above Export says what is written, one click switches to the whole scene
    bpy.ops.object.select_all(action='SELECT')
    lines = tab("SAVE").splitlines()
    i = next(i for i, line in enumerate(lines) if "(cgml3.export_gml_file" in line)
    check("Save: the selection, directly above Export", "Writes the 1 selected building (of 1)" in lines[i - 2]
          and "Whole Scene" in lines[i - 1] and "(object.select_all" in lines[i - 1], str(lines[i - 3:i + 1]))
    bpy.ops.object.select_all(action='DESELECT')
    text = tab("SAVE")
    check("Save: the whole scene", "Writes the whole scene: 1 building {" in text and "Whole Scene" not in text)
    bpy.ops.object.select_all(action='SELECT')

    # --- the add-on's own keys are listed only with Developer Extras
    view, obj = bpy.context.preferences.view, bpy.context.active_object
    obj["cgml_schema_version"], obj["bldg:address:street"] = 1, "Am Markt"
    generic = import_module(ui_dump.ADDON + ".ui.generic_attributes_ui")
    for dev in (False, True):
        view.show_developer_ui = dev
        text = tab("EDIT").split("All Properties (closed by default)")[-1]
        check(f"All Properties, Developer Extras {dev}", "bldg:address:street: Am Markt" in text
              and ("cgml_schema_version" in text) == dev)
        layout = ui_dump.Layout()
        generic._draw_generic_table(layout, generic._derive_from_custom_properties(obj, target="OBJECT"), "OBJECT")
        text = "\n".join(ui_dump.render(layout))
        check(f"Generic Attributes, Developer Extras {dev}", "bldg:address:street" in text
              and ("cgml_schema_version" in text) == dev, text)
    view.show_developer_ui = False
    del obj["cgml_schema_version"], obj["bldg:address:street"]

    for target in ('FILE', 'DATABASE'):
        text = tab("SAVE", target)
        check(f"Save {target}: no check and no repair", not [s for s in STEPS if f"({s}" in text])
        check(f"Save {target}: says the geometry is not checked", "Geometry: not checked" in text)
    wm.cgml_panel_tab = "SAVE"
    bpy.ops.cgml.check_geometry()
    check("Check Geometry leads to the Check tab", wm.cgml_panel_tab == 'CHECK')
    text = tab("CHECK")
    check("Check: verdict after a clean check", "1 building checked: no findings" in text, val.verdict(bpy.context.scene)[0])
    check("Save: says no findings", "Geometry: no findings" in tab("SAVE"))

    # --- repairs ask first, with the number of buildings
    repair = val.CGML_OT_repair_geometry
    q = asked(repair, code='GE_S_NOT_CLOSED')
    check("a repair asks and names one building", q and "on 1 building?" in q["title"], str(q))
    q = asked(repair, code='SE_BS_UNFRAGMENTED')
    check("Split Bent Surfaces: the question says it is not safe", q and "NOT SAFE" in q["message"], str(q))
    q = asked(plan.CGML_OT_fix_planarity)
    check("Fix Planarity asks too", q and "on 1 city object?" in q["title"], str(q))
    mapping = import_module(ui_dump.ADDON + ".modeltyper.operators.property_mapping")
    q = asked(mapping.CGML3_MODELTYPER_OT_ApplyPropertyMapping)
    check("Apply Property Mapping asks and names what it overwrites", q and "Overwrites the surface class" in q["message"], str(q))
    bpy.ops.object.select_all(action='DESELECT')
    bpy.context.view_layer.objects.active = None
    q = asked(repair, code='GE_S_NOT_CLOSED')
    check("nothing selected: the question says it takes every building", q and "Every building" in q["message"], str(q))

    print(f"\n{'FAILED: ' + ', '.join(FAILURES) if FAILURES else 'ALL OK'}")
    if FAILURES:
        sys.exit(1)


main()
