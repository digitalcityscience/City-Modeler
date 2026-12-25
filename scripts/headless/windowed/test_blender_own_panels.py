# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
"""Blender's own Tool-tab panels in our group, on screen: closed at first, open only the Options of the current mode, and
the "Options" button of the tool header still draws. OWN_PANELS_SHOTS=<folder> also saves screenshots."""
import os
import sys

import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import addon, check, main, view, windows  # noqa: E402

SHOTS = os.environ.get("OWN_PANELS_SHOTS")


def shot(name):
    if SHOTS:
        with bpy.context.temp_override(window=windows()[0]):
            bpy.ops.screen.screenshot(filepath=os.path.join(SHOTS, name + ".png"))


def test():
    hp, cmv = addon("ui.header_panel"), addon("ui.city_modeler_view")
    for _ in range(40):  # the add-on builds its own workspace first
        yield 0.25
        if windows()[0].workspace.name == cmv.NAME and not cmv._creating:
            break
    drawn = []
    options = {m: getattr(bpy.types, n) for n, m in hp.BLENDER_PANELS.items() if m}
    for mode, cls in options.items():
        cls.append(lambda self, context, mode=mode: drawn.append((mode, context.area.type)))
    bpy.types.CGML3_PT_BlenderTools.append(lambda self, context: drawn.append(("group", context.area.type)))
    areas = windows()[0].screen.areas
    props = next(a for a in areas if a.type == 'PROPERTIES')
    props.spaces.active.context = 'TOOL'
    yield 1.0
    shot("object_mode_closed")
    check("the group is closed: nothing in it is drawn", not drawn, drawn)

    # the same group open by default, in an editor that has not remembered it as closed
    hp.give_back_blender_panels()
    hp.CGML3_PT_BlenderTools.bl_options = set()
    hp.adopt_blender_panels()
    outliner = next(a for a in areas if a.type == 'OUTLINER')
    outliner.type = 'PROPERTIES'
    outliner.spaces.active.context = 'TOOL'
    for mode in ('OBJECT', 'EDIT_MESH'):
        with view():
            bpy.ops.object.mode_set(mode='EDIT' if mode == 'EDIT_MESH' else 'OBJECT')
        yield 0.5
        drawn.clear()
        outliner.tag_redraw()
        yield 0.5
        shot(mode.lower() + "_open")
        check(f"{mode}: the open group shows only this mode's Options",
              {m for m, a in drawn if a == 'PROPERTIES'} == ({"group", mode} if mode == 'OBJECT' else {"group"}),
              drawn)  # Blender's Edit Mode Options are closed by default: its header shows, its body does not draw
        drawn.clear()
        with view():
            bpy.ops.wm.call_panel(name=options[mode].__name__, keep_open=True)
        yield 0.5
        shot(mode.lower() + "_header_options")
        check(f"{mode}: the header's Options popover draws", (mode, 'VIEW_3D') in drawn, drawn)
        windows()[0].event_simulate(type='ESC', value='PRESS', x=5, y=5)
        yield 0.3


main(test)
