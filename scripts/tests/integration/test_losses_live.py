"""What ``citydb.losses`` reads from 3DCityDB and from a file is the same thing (round 6 of the job design): a file that
was just imported loses nothing against itself, and every kind of property that is taken out of it is named."""
import re
import sys
from pathlib import Path

import pytest

from test_t02_citydb_live import PASSWORD, citydb_tool, server  # noqa: F401
import test_write_versions_live as live

pytestmark = live.pytestmark
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from citydb import client, losses  # noqa: E402
import rich_building  # noqa: E402

SCHEMA = "losses_live"
FILES = Path(__file__).resolve().parents[3] / "test_files"
SAMPLES = [p for d in ("Building", "BuildingParts", "CityFurniture", "Railway") for p in sorted((FILES / d).rglob("*.gml"))
           if "opengis.net/citygml/3.0" in p.read_text(encoding="utf-8", errors="replace")[:4000]]
BUILDINGS = FILES.parent.parent / "citydb-v5" / "data" / "buildings_lod2_citygml_3_0.gml"


@pytest.fixture
def imported(server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(live, "SCHEMA", SCHEMA)

    def load(path):
        """``{objectid: Inventory}`` of what the database has of the file."""
        ok, log = citydb_tool().import_citygml_to_db(str(path), host=server.host, port=str(server.port), db="citydb",
                                                     user=server.user, password=PASSWORD, db_schema=SCHEMA)
        assert ok, log[-800:]
        with client.connect(server, "citydb", PASSWORD) as conn:
            rows = conn.execute(f"SELECT max(f.id), f.objectid FROM {SCHEMA}.feature f JOIN {SCHEMA}.objectclass c "
                                "ON c.id = f.objectclass_id AND c.is_toplevel = 1 GROUP BY 2").fetchall()
            return losses.in_database(conn, SCHEMA, {oid: fid for fid, oid in rows})

    live.script("create-schema.sql")
    try:
        yield load
    finally:
        live.script("drop-schema.sql")


def test_a_file_loses_nothing_against_itself(imported):
    assert len(SAMPLES) > 5
    wrong = {}
    for path in SAMPLES:
        new = losses.in_file(str(path))
        for oid, old in imported(path).items():
            if oid in new and losses.lost(old, new[oid]):
                wrong[path.name, oid] = losses.lost(old, new[oid])
    assert wrong == {}


@pytest.mark.skipif(not BUILDINGS.is_file(), reason="needs the sample city model")
def test_whatever_is_taken_out_is_named(imported, tmp_path):
    path = tmp_path / "rich.gml"
    gid, _ = rich_building.write(str(BUILDINGS), str(path),
                                 '<bldg:storeyHeightsAboveGround uom="m">4 3 3 3 3</bldg:storeyHeightsAboveGround>')
    old, text = imported(path)[gid], path.read_text(encoding="utf-8")

    def without(pattern, by="", count=1):
        changed = re.sub(pattern, by, text, count=count, flags=re.S)
        assert changed != text, pattern
        (tmp_path / "less.gml").write_text(changed, encoding="utf-8")
        return losses.lost(old, losses.in_file(str(tmp_path / "less.gml"))[gid])

    assert losses.lost(old, losses.in_file(str(path))[gid]) == []
    assert without(r"<bldg:function>31001_2000</bldg:function>") == ["1 function value"]
    assert without(r"<gml:name>Old name: Rathaus</gml:name>") == ["1 name value"]
    assert without(r' codeSpace="http://example.org/official"') == ["code list of name"]
    assert without(r"<gml:identifier.*?</gml:identifier>") == ["attribute identifier"]
    assert without(r' codeSpace="http://example.org/register"') == ["code list of identifier"]
    assert without(r"<bldg:storeyHeightsAboveGround.*?</bldg:storeyHeightsAboveGround>") == ["attribute storeyHeightsAboveGround"]
    assert without(r"(<gen:name>RoofArea</gen:name><gen:value) uom=\"m2\"", r"\1") == ["unit of RoofArea"]
    assert without(r"<gen:MeasureAttribute>(<gen:name>RoofArea.*?)</gen:MeasureAttribute>",
                   r"<gen:StringAttribute>\1</gen:StringAttribute>") == ["type of RoofArea"]
    assert without(r"<gen:UriAttribute>(.*?)</gen:UriAttribute>", r"<gen:StringAttribute>\1</gen:StringAttribute>") == ["type of Permit"]
    assert without(r' codeSpace="http://example.org/codes"') == ["code list of Protection"]
    assert without(r"<gen:genericAttribute><gen:IntAttribute><gen:name>Points.*?</gen:genericAttribute>") == ["attribute Survey/Points"]
    assert without(r"<relatedTo><CityObjectRelation>.*?</CityObjectRelation></relatedTo>") == ["attribute relatedTo"]
    assert without(r"<validTo>.*?</validTo>") == ["attribute validTo"]
    assert without(r"<app:theme>heat</app:theme>", "<app:theme>Default</app:theme>") == ["appearance theme name heat"]
    assert without(r"<multiPoint>.*?</multiPoint>") == ["address multi point"]
    # another value is an edit
    assert without(r"<gen:value uom=\"m2\">123.5", '<gen:value uom="m2">99') == []
