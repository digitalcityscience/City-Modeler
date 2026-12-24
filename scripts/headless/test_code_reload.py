"""Reload Extension really loads the code on disk, and the Open tab says which code runs.

Heavy third-party packages must not load with the add-on (numpy alone costs 0.6 s at every Blender start).

A loaded module's file is touched (content unchanged): the panel must say a file changed; after
``reload_from_disk()`` the module is a new object, the code id is the same ("no change"), the warning is gone and
the operators are registered again. The file's mtime is put back.

Usage: bash scripts/headless/run_regression.sh <out> test_code_reload.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402

FAILURES = []


def check(label, cond, detail=""):
    print(f"  [{'OK' if cond else 'FAIL'}] {label}" + (f" - {detail}" if detail else ""))
    if not cond:
        FAILURES.append(label)


class Layout:
    def __init__(self):
        self.text = []

    def __getattr__(self, name):
        return lambda *a, **k: self

    def label(self, text="", **k):
        self.text.append(text)


def panel_text(addon):
    lay = Layout()
    sys.modules[addon].CGML3_PT_Reload.draw(type("P", (), {"layout": lay})(), bpy.context)
    return " | ".join(lay.text)


HEAVY = ("numpy", "lxml", "pyproj", "psycopg", "keyring", "cgml_cjval")


def main():
    before = [m for m in HEAVY if m in sys.modules]
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    loaded = [m for m in HEAVY if m in sys.modules]
    check("numpy and other heavy packages not imported by register()", not loaded, f"{loaded}, before: {before}")
    cf = sys.modules[addon + ".common.code_freshness"]
    st = cf.state()
    check("register() recorded the loaded code", len(st["id"]) == 8 and st["modules"] > 100, str(st))
    check("panel: same as disk", "Same as the files on disk" in panel_text(addon), panel_text(addon))

    old_mod = sys.modules[addon + ".ops.tiles3d"]
    path = old_mod.__file__
    mtime = os.stat(path).st_mtime_ns
    try:
        os.utime(path, ns=(mtime + 5_000_000_000, mtime + 5_000_000_000))
        cf._cache["at"] = 0.0
        text = panel_text(addon)
        check("panel: a changed file is reported", "changed since: tiles3d.py" in text, text)

        lines = sys.modules[addon].reload_from_disk()
        print("  reload:", lines)
        cf = sys.modules[addon + ".common.code_freshness"]
        check("module re-imported from disk", sys.modules[addon + ".ops.tiles3d"] is not old_mod)
        check("same content -> same code id", "(no change)" in lines[0] and cf.state()["id"] == st["id"], lines[0])
        check("panel: same as disk after reload", "Same as the files on disk" in panel_text(addon), panel_text(addon))
        check("operators registered again", hasattr(bpy.ops.cgml3, "tiles3d_load") and hasattr(bpy.ops.cgml3, "reload_addon"))
    finally:
        os.utime(path, ns=(mtime, mtime))
    print(f"code reload: {len(FAILURES)} failure(s)")
    if FAILURES:
        raise SystemExit(1)


main()
