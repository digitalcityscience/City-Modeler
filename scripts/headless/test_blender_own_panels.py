"""Blender's own Options and Workspace panels of the Tool tab sit in one closed group while the add-on is on.

After enabling and after two reloads: our group is their parent, each registered once with all its sub-panels, each
Options panel polls only in its own mode, the tool header has one Options button. After unregister() (also when one
panel could not be moved): as Blender had them.

Usage: bash scripts/headless/run_regression.sh <out> test_blender_own_panels.py
"""
import importlib
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "tests")]

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402

GROUP = "CGML3_PT_BlenderTools"
MODES = {"VIEW3D_PT_tools_object_options": 'OBJECT', "VIEW3D_PT_tools_meshedit_options": 'EDIT_MESH',
         "WORKSPACE_PT_main": None}


def registered():
    return [c for c in bpy.types.Panel.__subclasses__() if c.is_registered]


def family():
    """{top panel: its sub-panels}, by name."""
    return {n: sorted(c.__name__ for c in registered() if getattr(c, "bl_parent_id", "") == n) for n in MODES}


def header_hooks():
    return [f for f in bpy.types.VIEW3D_HT_tool_header._dyn_ui_initialize() if f.__name__ == "draw_blender_options"]


def expect_adopted(when):
    assert [c.__name__ for c in registered()].count(GROUP) == 1, when
    assert family() == BEFORE, (when, family())
    for name, mode in MODES.items():
        found = [c for c in registered() if c.__name__ == name]
        assert len(found) == 1 and found[0].bl_parent_id == GROUP, (when, name, found)
        for now in ('OBJECT', 'EDIT_MESH', 'SCULPT'):
            shown = not hasattr(found[0], "poll") or found[0].poll(type("C", (), {"mode": now}))
            assert shown == (mode in (None, now)), (when, name, now)
    assert len(header_hooks()) == 1, when


def expect_blenders_own(when):
    assert GROUP not in [c.__name__ for c in registered()], when
    assert family() == BEFORE, (when, family())
    for name in MODES:
        cls = getattr(bpy.types, name)
        assert cls.is_registered and not {"bl_parent_id", "poll"} & set(cls.__dict__), (when, name)
    assert not header_hooks(), when


BEFORE = family()
assert all(BEFORE.values()), BEFORE
ok, P = ensure_addon_enabled()
assert ok, P
expect_adopted("enabled")
for i in (1, 2):
    sys.modules[P].unregister()
    expect_blenders_own(f"unregister {i}")
    for m in [m for m in sys.modules if m == P or m.startswith(P + ".")]:
        del sys.modules[m]
    importlib.import_module(P).register()
    expect_adopted(f"reload {i}")
sys.modules[P].unregister()
expect_blenders_own("last unregister")

# Blender refuses the new parent (our group is not registered): the panels stay Blender's
hp = sys.modules[P + ".ui.header_panel"]
for name, mode in MODES.items():
    hp._move_blender_panel(name, mode, True)
hp._move_blender_panel("VIEW3D_PT_not_in_this_version", None, True)
expect_blenders_own("refused parent")
sys.modules[P].register()
expect_adopted("registered again")
print("[ALL PASS] Blender's own panels")
