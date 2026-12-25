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


def inv(things=(), attributes=(), classes=(), textures=()):
    i = losses.Inventory()
    i.things.update(dict(things))
    i.attributes.update(attributes)
    i.classes.update(dict(classes))
    i.textures.update(dict(textures))
    return i


def test_lost_names_what_is_missing_and_nothing_else():
    old = inv({"external reference": 3, "terrain line": 1, "LoD0 footprint": 1, "LoD2 geometry": 9, "closed LoD2 solid": 1,
               "address": 1}, {(True, "class"), (True, "roofType")}, {"WallSurface": 9, "BuildingRoom": 2}, {"rgb": 4})
    new = inv({"external reference": 1, "LoD3 geometry": 9, "address": 1}, {(True, "roofType")}, {"WallSurface": 5}, {"rgb": 4})
    assert losses.lost(old, new) == ["2 external references", "terrain line", "LoD0 footprint", "LoD2 geometry", "2 rooms",
                                     "attribute class"]
    assert losses.lost(old, old) == []


def test_lost_textures():
    assert losses.lost(inv(textures={"a": 4}), inv()) == ["textures"]
    assert losses.lost(inv(textures={"a": 4}), inv(textures={"a": 3})) == ["textures of 1 surface"]
    assert losses.lost(inv(textures={"a": 4, "b": 2}), inv(textures={"a": 4})) == ["1 other texture theme"]
    assert losses.lost(inv(textures={"a": 4}), inv(textures={"Default": 4})) == []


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
    assert found.attributes == {(True, "note"), (True, "function")}
    assert dict(found.classes) == {"WallSurface": 1} and dict(found.textures) == {"t": 1}
