"""Export keeps what the source says (export audit 2026-12-22, eval_export_audit.py), each output checked
against its own input only:

- gml:name of a Building survives CityGML 3.0 -> 3.0 / 2.0 / CityJSON; an installation never gets its
  Blender id-with-.001 as a name, and the stored name is not also written as a generic attribute
- a CityGML 2.0 bldg:measuredHeight becomes con:height (measured, highestRoofEdge / lowestGroundPoint) in 3.0
- a CityGML 3.0 con:dateOfConstruction / dateOfDemolition gives the 2.0 bldg:yearOfConstruction / ...Demolition
- con:relationToConstruction of installations (3.0, CityJSON) is kept, in XSD order, and in CityJSON
- every CityGML output is XSD valid

Usage (isolated profile, see tickets/README.md):
  bash scripts/headless/run_regression.sh <out> test_export_semantics.py
"""
import json
import os
import re
import sys
import tempfile
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))
sys.path.insert(0, HERE)

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402
from test_b24_header_tool_strip import check, FAILURES  # noqa: E402

TF = os.path.join(HERE, "..", "..", "test_files", "Building")
SAMPLES = os.environ.get("CITY_MODELER_SAMPLES") or os.path.expanduser("~/Desktop/blender_test_files/buildings")
API = None


def open_file(path):
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    for w in list(bpy.data.worlds):
        bpy.data.worlds.remove(w)
    bpy.ops.cgml3.import_gml_file(filepath=path, load_mode='ALL')


def export(fmt, ver):
    d = tempfile.mkdtemp(prefix="cm_sem_")
    path = os.path.join(d, "out.city.json" if fmt == "cityjson" else "out.gml")
    r = API.export(path, ver, format=fmt, xsd=True)
    text = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
    return r, text


def main():
    global API
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    API = import_module(addon + ".shared.agent_api")

    open_file(os.path.join(TF, "Railway_Scene_LoD3_CityGML3_Building_only.gml"))
    r, g3 = export("citygml", "3.0")
    check("3.0 -> 3.0: XSD valid", r["ok"] and r["export"]["xsd"] == "valid", str(r.get("message"))[:200])
    check("3.0 -> 3.0: Building gml:name kept", "<gml:name>Station KIT/KHH-1</gml:name>" in g3)
    check("3.0 -> 3.0: installation names kept, not as generic attributes",
          "<gml:name>Chimney 1</gml:name>" in g3 and ">gml:name<" not in g3)
    check("3.0 -> 3.0: relationToConstruction kept before bldg:function",
          re.search(r"<con:relationToConstruction>outside</con:relationToConstruction>\s*<bldg:function>", g3)
          is not None)
    r, g2 = export("citygml", "2.0")
    check("3.0 -> 2.0: XSD valid", r["ok"] and r["export"]["xsd"] == "valid", str(r.get("message"))[:200])
    check("3.0 -> 2.0: name kept", "<gml:name>Station KIT/KHH-1</gml:name>" in g2)
    check("3.0 -> 2.0: construction dates give the years", "<bldg:yearOfConstruction>1985</bldg:yearOfConstruction>"
          in g2 and "<bldg:yearOfDemolition>2026</bldg:yearOfDemolition>" in g2)
    check("3.0 -> 2.0: no 3.0-only relationToConstruction as a generic attribute", "relationToConstruction" not in g2)
    r, cj = export("cityjson", "3.0")
    doc = json.loads(cj) if cj else {}
    objs = doc.get("CityObjects", {})
    names = {o.get("attributes", {}).get("name") for o in objs.values()}
    rels = {o.get("attributes", {}).get("relationToConstruction") for o in objs.values()
            if o.get("type") == "BuildingInstallation"}
    check("3.0 -> CityJSON: names and relationToConstruction", {"Station KIT/KHH-1", "Chimney 1"} <= names
          and rels == {"outside"}, f"{names} {rels}")

    open_file(os.path.join(TF, "Railway_Scene_LoD3_CityGML2_Building_only.gml"))
    r, g3 = export("citygml", "3.0")
    check("2.0 -> 3.0: XSD valid", r["ok"] and r["export"]["xsd"] == "valid", str(r.get("message"))[:200])
    check("2.0 -> 3.0: measuredHeight becomes con:height",
          re.search(r"<con:height>\s*<con:Height>\s*<con:highReference>highestRoofEdge</con:highReference>\s*"
                    r"<con:lowReference>lowestGroundPoint</con:lowReference>\s*<con:status>measured</con:status>\s*"
                    r"<con:value uom=\"m\">11.72</con:value>", g3) is not None)
    r, cj = export("cityjson", "3.0")
    heights = {o.get("attributes", {}).get("measuredHeight") for o in json.loads(cj)["CityObjects"].values()
               if o.get("type") == "Building"} if cj else set()
    check("2.0 -> CityJSON: measuredHeight", heights == {11.72}, str(heights))

    sample = os.path.join(SAMPLES, "buildings_lod3_citygml_3_0.gml")
    if os.path.isfile(sample):
        open_file(sample)
        r, g3 = export("citygml", "3.0")
        check("LoD3 sample: no installation named after its id (.001)",
              r["ok"] and re.search(r"<gml:name>ID_[0-9a-f-]+\.\d{3}</gml:name>", g3) is None)
    cj_sample = os.path.join(SAMPLES, "buildings_lod3_cityjson_2_0.city.json")
    if os.path.isfile(cj_sample):
        open_file(cj_sample)
        r, cj = export("cityjson", "3.0")
        rels = {o.get("attributes", {}).get("relationToConstruction") for o in json.loads(cj)["CityObjects"].values()
                if o.get("type") == "BuildingInstallation"} if cj else set()
        check("CityJSON -> CityJSON: relationToConstruction kept", rels == {"outside"}, str(rels))
        r, g3 = export("citygml", "3.0")
        check("CityJSON -> 3.0: XSD valid with relationToConstruction", r["ok"] and r["export"]["xsd"] == "valid"
              and "<con:relationToConstruction>outside" in g3, str(r.get("message"))[:200])

    print("FAILED:" if FAILURES else "ALL OK", FAILURES)
    if FAILURES:
        raise SystemExit(1)


main()
