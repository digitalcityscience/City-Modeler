"""A generic attribute that was text stays text, also when it looks like a date: on a building and on a surface, in both
versions, through two round trips and after another attribute was added on the card. A real date stays a date."""
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402

FAILURES = []
ATTR = "<genericAttribute><gen:{0}Attribute><gen:name>{1}</gen:name><gen:value>2023-01-26</gen:value></gen:{0}Attribute></genericAttribute>"
WALL = ('<boundary><con:{0} gml:id="{0}1">{1}<lod2MultiSurface><gml:MultiSurface><gml:surfaceMember><gml:Polygon gml:id="{0}p">'
        '<gml:exterior><gml:LinearRing><gml:posList srsDimension="3">{2}</gml:posList></gml:LinearRing></gml:exterior></gml:Polygon>'
        '</gml:surfaceMember></gml:MultiSurface></lod2MultiSurface></con:{0}></boundary>')
HEAD = ('<CityModel xmlns="http://www.opengis.net/citygml/3.0" xmlns:gml="http://www.opengis.net/gml/3.2" '
        'xmlns:gen="http://www.opengis.net/citygml/generics/3.0" xmlns:bldg="http://www.opengis.net/citygml/building/3.0" '
        'xmlns:con="http://www.opengis.net/citygml/construction/3.0"><cityObjectMember><bldg:Building gml:id="B1">')
RINGS = {"GroundSurface": "0 0 0 0 9 0 9 9 0 9 0 0 0 0 0", "RoofSurface": "0 0 5 9 0 5 9 9 5 0 9 5 0 0 5",
         "WallSurface": "0 0 0 9 0 0 9 0 5 0 0 5 0 0 0"}


# what a 3.0 building says more than once, or with a unit or a code list; the order is the schema's
RICH = ("""<gml:name codeSpace="http://a">N1</gml:name>""", """<gml:name>N2</gml:name>""",
        """<gml:identifier codeSpace="http://b">I1</gml:identifier>""",
        """<gen:MeasureAttribute><gen:name>area</gen:name><gen:value uom="m2">12.5</gen:value></gen:MeasureAttribute>""",
        """<gen:CodeAttribute><gen:name>prot</gen:name><gen:value codeSpace="http://c">7</gen:value></gen:CodeAttribute>""",
        """<gen:UriAttribute><gen:name>link</gen:name><gen:value>http://d</gen:value></gen:UriAttribute>""",
        """<bldg:function codeSpace="http://e">1000</bldg:function>""", """<bldg:function>1010</bldg:function>""",
        """<bldg:storeyHeightsAboveGround uom="m">4 3 3</bldg:storeyHeightsAboveGround>""")
SURFACE = RICH[3].replace("area", "slope")


def rich(path):
    """Those of ``RICH`` and ``SURFACE`` the file has not."""
    text = re.sub(r">\s+<", "><", open(path, encoding="utf-8").read())
    return [r for r in (*RICH, SURFACE) if r not in text]


def kinds(path):
    """{attribute name: its element}"""
    text = open(path, encoding="utf-8").read()
    found = {}
    for kind, body in re.findall(r"<gen:(\w+?)Attribute\b(.*?)</gen:\1Attribute>", text, re.S):
        for name in ("bText", "bDate", "sText", "sDate", "added"):
            if name in body:
                found[name] = kind.lower()
    return found


def check(label, got, want):
    print(f"  [{'OK' if got == want else 'FAIL'}] {label} - {got}")
    if got != want:
        FAILURES.append(label)


def load(path):
    bpy.ops.wm.read_homefile(use_empty=True)
    bpy.ops.cgml3.import_gml_file(filepath=path, load_mode='ALL')


def main():
    ok, addon = ensure_addon_enabled()
    assert ok, addon
    folder = tempfile.mkdtemp()
    src = os.path.join(folder, "in.gml")
    both = ATTR.format("String", "{0}Text") + ATTR.format("Date", "{0}Date")
    with open(src, "w", encoding="utf-8") as fh:
        fh.write(HEAD + both.format("b") + "".join(WALL.format(c, both.format("s") if c == "WallSurface" else "", r)
                                                   for c, r in RINGS.items()) + "</bldg:Building></cityObjectMember></CityModel>")
    want = {"bText": "string", "bDate": "date", "sText": "string", "sDate": "date"}
    for version in ("3.0", "2.0"):
        path = src
        for trip in (1, 2):
            load(path)
            path = os.path.join(folder, f"{version}_{trip}.gml")
            bpy.ops.cgml3.export_gml_file(filepath=path, citygml_version=version)
            check(f"{version}, trip {trip}", kinds(path), want)
        load(path)
        root = next(o for o in bpy.data.objects if o.get("gml_id") == "B1")
        bpy.context.view_layer.objects.active = root
        root.select_set(True)
        bpy.ops.cgml.attr_generic_set(name="added", value="2024-05-06", kind='STRING')
        path = os.path.join(folder, f"{version}_card.gml")
        bpy.ops.cgml3.export_gml_file(filepath=path, citygml_version=version)
        check(f"{version}, after the card", kinds(path), {**want, "added": "string"})
        bpy.ops.cgml.attr_generic_set(name="bText", value="2024-05-06", kind='DATE')
        bpy.ops.cgml3.export_gml_file(filepath=path, citygml_version=version)
        check(f"{version}, the card makes it a date", kinds(path), {**want, "added": "string", "bText": "date"})
    gen = "<genericAttribute>{}</genericAttribute>".format
    src = os.path.join(folder, "rich.gml")
    with open(src, "w", encoding="utf-8") as fh:
        fh.write(HEAD + RICH[2] + RICH[0] + RICH[1] + "".join(map(gen, RICH[3:6]))
                 + "".join(WALL.format(c, gen(SURFACE) if c == "WallSurface" else "", r) for c, r in RINGS.items())
                 + "".join(RICH[6:8]) + "<bldg:storeysAboveGround>3</bldg:storeysAboveGround>" + RICH[8]
                 + "</bldg:Building></cityObjectMember></CityModel>")
    path = src
    for trip in (1, 2):
        load(path)
        path = os.path.join(folder, f"rich_{trip}.gml")
        bpy.ops.cgml3.export_gml_file(filepath=path, citygml_version="3.0")
        check(f"names, codes, units, trip {trip}: not kept", rich(path), [])
    check("... every number of a list", "bpy id property" in open(path, encoding="utf-8").read(), False)
    # an edit wins over what was read
    root = next(o for o in bpy.data.objects if o.get("gml_id") == "B1")
    bpy.context.view_layer.objects.active = root
    root.select_set(True)
    bpy.ops.cgml.attr_generic_set(name="area", value="big", kind='STRING')
    bpy.ops.cgml3.export_gml_file(filepath=path, citygml_version="3.0")
    check("an edited value", (rich(path), "<gen:value>big</gen:value>" in open(path, encoding="utf-8").read()), ([RICH[3]], True))
    print("FAILED:" if FAILURES else "ALL OK", FAILURES)
    if FAILURES:
        raise SystemExit(1)


main()
