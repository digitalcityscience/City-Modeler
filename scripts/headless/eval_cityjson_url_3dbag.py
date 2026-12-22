"""Real-data check (network, not a regression test): load 3DBAG LoD2.2 around Delft (50 m) through
CityJSON (URL) into an empty scene and print what came in.

Usage: bash scripts/headless/run_regression.sh <out> eval_cityjson_url_3dbag.py
"""
import os
import sys
import tempfile
import time
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402


def main():
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    os.environ["CGML3_INDEX_CACHE_DIR"] = os.path.join(tempfile.mkdtemp(prefix="cmcj_"), "cache", "index")
    gr = import_module(f"{addon}.shared.georef")
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    p, area = bpy.context.scene.cgml3_cityjson_url, bpy.context.scene.cgml3_tiles3d
    p.source = "NL_3DBAG"
    area.aoi_mode, area.buffer_m = 'COORDINATE', 50.0
    t = time.time()
    res = bpy.ops.cgml3.cityjson_url_load()
    roots = [o for o in bpy.context.scene.objects if o.get("cgml3_feature") and not o.parent]
    w = gr.world()
    mats = {m.get("SurfaceTyp") for o in bpy.context.scene.objects if o.type == 'MESH' for m in o.data.materials if m}
    print(f"RESULT {res} {len(roots)} buildings in {time.time() - t:.1f} s; CRS {w.get(gr.CRS)}; "
          f"origin {w.get(gr.X_ORIGIN)}, {w.get(gr.Y_ORIGIN)}; surfaces {sorted(m for m in mats if m)}")
    print("RESULT first:", roots[0].get("gml_id") if roots else None)
    if res != {'FINISHED'} or not roots:
        raise SystemExit(1)


main()
