"""The record of a write that nobody ended, and what a new version does not have (round 5)."""
import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "citydb" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


interrupted, losses = load("interrupted"), load("losses")
FACTS = {"marker": "City Modeler ab12", "since": 5, "end": "terminate", "port": 1, "database": "d", "schema": "s", "time": 3}


def test_record_is_held_while_open_and_stays_when_closed(tmp_path):
    rec = interrupted.Record(str(tmp_path), FACTS)
    assert interrupted.held(rec.path)
    rec.close()
    assert not interrupted.held(rec.path)
    (found,) = interrupted.records(str(tmp_path))
    assert found["since"] == 5 and found["objectids"] == [] and interrupted.of_model(found, 1, "d", "s")
    assert not interrupted.of_model(found, 1, "d", "other")
    interrupted.forget(rec.path)
    assert interrupted.records(str(tmp_path)) == [] and not interrupted.held(rec.path)


def test_unreadable_record_is_no_record(tmp_path):
    (tmp_path / "x.json").write_text("{\"mark")
    assert interrupted.records(str(tmp_path)) == [] and interrupted.records(str(tmp_path / "none")) == []


def inv(things=(), rows=(), classes=(), textures=(), models=(), themes=(), looks=()):
    """``rows``: {(class, name): (n, with unit, with code list, type)}"""
    i = losses.Inventory()
    i.things.update(dict(things))
    for (cls, name), row in dict(rows).items():
        i.row(cls, name, *row)
    i.classes.update(dict(classes))
    i.textures.update(dict(textures))
    i.themes.update(themes)
    i.looks.update(looks)
    for level, parts in dict(models).items():
        i.models[level].update(parts)
    return i


def test_lost_names_what_is_missing_and_nothing_else():
    old = inv({"external reference": 3, "terrain line": 1, "LoD0 footprint": 1, "LoD2 geometry": 9, "closed LoD2 solid": 1, "address": 1},
              {("", "class"): (1,), ("", "roofType"): (1,)}, {"WallSurface": 9, "BuildingRoom": 2}, {"rgb": 4},
              {"LoD2": {"surface": 9, "opening": 1, "shape": 1}})
    new = inv({"external reference": 1, "LoD3 geometry": 9, "address": 1}, {("", "roofType"): (1,)}, {"WallSurface": 5}, {"rgb": 4})
    assert losses.lost(old, new) == ["LoD2 model: 9 surfaces, 1 opening", "2 external references", "terrain line", "LoD0 footprint",
                                     "2 rooms", "attribute class"]
    assert losses.lost(old, old) == []


def test_lost_rows():
    def lost(was, now):
        return losses.lost(inv(rows=was, classes={"RoofSurface": 2}), inv(rows=now, classes={"RoofSurface": 1}))
    name = ("", "name")
    assert lost({name: (2, 0, 1)}, {name: (1, 0, 1)}) == ["1 name value"]
    assert lost({name: (2, 0, 1)}, {name: (2,)}) == ["code list of name"]
    assert lost({name: (2,)}, {name: (3, 1, 1)}) == []
    # the unit goes with the type
    assert lost({("", "area"): (1, 1, 0, "Measure")}, {("", "area"): (1, 0, 0, "String")}) == ["type of area"]
    # a set goes with what is in it, a deleted roof with its attributes
    assert lost({("", "set"): (1,), ("", "set/a"): (1,)}, {}) == ["attribute set"]
    assert lost({("RoofSurface", "slope"): (2,)}, {("RoofSurface", "slope"): (1,)}) == []
    # a kind of row nobody thought of
    assert lost({("", f"new{i}"): (1,) for i in range(9)}, {}) == ["attributes new0, new1, new2, new3 and 5 more"]


def test_lost_textures():
    assert losses.lost(inv(textures={"a": 4}), inv()) == ["textures"]
    assert losses.lost(inv(textures={"a": 4}), inv(textures={"a": 3})) == ["textures of 1 surface"]
    assert losses.lost(inv(textures={"a": 4, "b": 2}), inv(textures={"a": 4})) == ["1 other texture theme"]
    assert losses.lost(inv(textures={"a": 4}), inv(textures={"Default": 4})) == []
    assert losses.lost(inv(themes={"heat"}), inv(themes={"Default"})) == ["appearance theme name heat"]
    assert losses.lost(inv(looks={"shininess"}), inv()) == ["appearance setting shininess"]


def test_lines_put_a_lost_model_first():
    def model(n):
        return f"LoD3 model: {n} surfaces, 2 openings"
    found = [("a", ["terrain line"]), ("b", ["terrain line"]), ("c", [model(4)]), ("d", [model(12)])]
    first, second = losses.grouped(found)
    assert first == (["c", "d"], "LoD3 model: up to 12 surfaces, 2 openings") and second == (["a", "b"], "terrain line")
    assert losses.grouped([("c", [model(4), "terrain line"])]) == [(["c"], model(4) + "; terrain line")]


def test_lines_group_equal_losses():
    many = [(f"b{i}", [f"{1 + i % 2} external reference{'s' if i % 2 else ''}", "terrain line"]) for i in range(30)]
    (line,) = losses.lines(many)
    assert line == ("Not kept in the new version of 30 buildings: up to 2 external references, terrain line. "
                    "They stay in the old version (history).")
    assert losses.lines([("b", [])]) == [] and losses.short([("b", [])]) == ""
    assert losses.lines([("b", ["address"])], kept=False)[0].endswith("they are gone.")
    assert losses.short([("b", ["terrain line"])]) == "not kept from the old version: terrain line"


GML = """<CityModel xmlns="http://www.opengis.net/citygml/3.0" xmlns:gml="http://www.opengis.net/gml/3.2"
 xmlns:gen="http://www.opengis.net/citygml/generics/3.0" xmlns:app="http://www.opengis.net/citygml/appearance/3.0"
 xmlns:bldg="http://www.opengis.net/citygml/building/3.0" xmlns:con="http://www.opengis.net/citygml/construction/3.0">
<cityObjectMember><bldg:Building gml:id="B1"><externalReference><ExternalReference/></externalReference>
<genericAttribute><gen:StringAttribute><gen:name>note</gen:name><gen:value>x</gen:value></gen:StringAttribute></genericAttribute>
<boundary><con:WallSurface gml:id="W1"><lod2MultiSurface><gml:LinearRing gml:id="R1"/></lod2MultiSurface></con:WallSurface></boundary>
<bldg:function>1000</bldg:function></bldg:Building></cityObjectMember>
<appearanceMember><app:Appearance><app:theme>t</app:theme><app:surfaceData><app:ParameterizedTexture>
<app:ring>#R1</app:ring></app:ParameterizedTexture></app:surfaceData></app:Appearance></appearanceMember></CityModel>"""


def test_in_file(tmp_path):
    p = tmp_path / "a.gml"
    p.write_text(GML)
    found = losses.in_file(str(p))["B1"]
    assert dict(found.things) == {"external reference": 1, "LoD2 geometry": 1}
    assert dict(found.rows) == {("", "note"): {"n": 1, "unit": 0, "code list": 0, "type String": 1},
                                ("", "function"): {"n": 1, "unit": 0, "code list": 0}}
    assert dict(found.classes) == {"WallSurface": 1} and dict(found.textures) == {"t": 1} and found.themes == {"t"}


def test_failed_check_names_the_building_not_the_class():
    from importlib import import_module
    update = import_module("citydb.update")
    assert update.failed_check("", ["B1"]) == "Checking the changes failed for B1; nothing written. "
    assert update.failed_check("failed to read Building 'B2' java.lang.X", ["B1", "B2"]) == "Checking the changes failed for B2; nothing written. "
    assert update.failed_check("boom", ["B1", "B2"]) == "Checking the changes failed; nothing written. "
