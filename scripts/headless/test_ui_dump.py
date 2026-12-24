"""ui_dump.py: the empty scene dumps with every tab and no panel fails to draw; flags reach nested controls.

Usage: blender -b --factory-startup --python-use-system-env --python-exit-code 1 \\
         --python scripts/headless/test_ui_dump.py -- <out_dir>   (isolated profile: run_regression.sh)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ui_dump  # noqa: E402

layout = ui_dump.Layout()
box = layout.box()
row = box.row()
row.label(text="A")
row.label(text="B")
row.enabled = False
assert ui_dump.render(layout) == ["[box]", "  [row]", "    [label] A [greyed]", "    [label] B [greyed]"]

ui_dump.enable()
with open(ui_dump.write_state("S0_empty_scene", sys.argv[sys.argv.index("--") + 1]), encoding="utf-8") as f:
    text = f.read()
for tab, views in (("Open", ("File", "Database", "Online")), ("Edit", ()), ("Check", ()), ("Save", ("File", "Database"))):
    for name in [f"{tab} > {v}" for v in views] or [tab]:
        found = [part.split("\n===")[0] for part in text.split(f"tab {name}")[1:]]
        assert found and all(f">{tab}<" in body for body in found), f"tab {name} not drawn:\n{found}"
problems = [line for line in text.splitlines() if line.strip().startswith("!!")]
assert not problems, problems
print("[ALL PASS] ui_dump")
