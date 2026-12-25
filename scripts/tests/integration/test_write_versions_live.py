"""A write that breaks leaves no row behind, in any table of the schema (round 4 of the job design).

The file fills every table a CityGML import can write: 60 textured buildings with an address and installations that
share one global appearance and one texture image, and 60 pieces of city furniture that share one template. Runs like
test_t02_citydb_live.py, in a schema of its own that is dropped at the end (needs docker for create-schema.sql).
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from test_t02_citydb_live import HOST, PASSWORD, USER, _java, citydb_tool, server  # noqa: F401

pytestmark = pytest.mark.skipif(not HOST or not _java() or not shutil.which("docker"),
                                reason="needs CGML3_TEST_DB_HOST, Java and docker")

from citydb import client, update  # noqa: E402

FILES = Path(__file__).resolve().parents[3] / "test_files"
CONTAINER = os.environ.get("CGML3_TEST_DB_CONTAINER", "citydb-v5-dev")
SCHEMA = "write_versions"
N = 60
FILLED = ("address", "appear_to_surface_data", "appearance", "feature", "geometry_data", "implicit_geometry",
          "property", "surface_data", "surface_data_mapping", "tex_image")
ADDRESS = ('<bldg:address><Address><xalAddress><xAL:Address xmlns:xAL="urn:oasis:names:tc:ciq:xal:3"><xAL:Country>'
           '<xAL:NameElement>Germany</xAL:NameElement></xAL:Country></xAL:Address></xalAddress></Address></bldg:address>')


def script(name):
    p = subprocess.run(["docker", "exec", "-w", "/3dcitydb", CONTAINER, "psql", "-q", "-U", USER, "-d", "citydb",
                        "-v", f"schema_name={SCHEMA}", "-f", name], capture_output=True, text=True)
    assert p.returncode == 0 and "ERROR" not in p.stderr, p.stderr


@pytest.fixture
def connect(server):  # noqa: F811
    script("create-schema.sql")
    try:
        yield lambda: client.connect(server, "citydb", PASSWORD)
    finally:
        script("drop-schema.sql")


@pytest.fixture
def gml(tmp_path):
    """``gml(global_appearance)`` -> path."""
    name = "SemanticHierarchy_Appearance_FullAppearance_LoD3_CityGML3.gml"
    shutil.copy2(FILES / "Building" / "SemanticHierarchy_Appearance_facade.png", tmp_path)
    text = (FILES / "Building" / name).read_text(encoding="utf-8")
    head = text[:text.index("<cityObjectMember>")]
    member = re.search(r"<cityObjectMember>.*?</cityObjectMember>", text, re.S)[0].replace(
        "</bldg:Building>", ADDRESS + "</bldg:Building>")
    data = re.search(r"<app:surfaceData>.*</app:surfaceData>", text, re.S)[0]
    furniture = (FILES / "CityFurniture" / "Implicit_CityGML3.gml").read_text(encoding="utf-8")
    first, second = re.findall(r"<core:cityObjectMember>.*?</core:cityObjectMember>", furniture, re.S)[:2]

    def copy(part, i):
        return part.replace("SEMHIER_APP_FULL", f"B{i}")

    def write(shared):
        one = "<appearanceMember><app:Appearance><app:theme>t</app:theme>{}</app:Appearance></appearanceMember>"
        parts = [copy(member, i) for i in range(N)] + [first] + [second.replace("F_B", f"F_{i}") for i in range(N - 1)]
        parts += ([one.format("".join(copy(data, i) for i in range(N)))] if shared
                  else [one.format(copy(data, i)) for i in range(N)])
        head_ = head.replace("<CityModel", '<CityModel xmlns:core="http://www.opengis.net/citygml/3.0" '
                             'xmlns:frn="http://www.opengis.net/citygml/cityfurniture/3.0"')
        path = tmp_path / f"city_{shared}.gml"
        path.write_text(head_ + "".join(parts) + "</CityModel>", encoding="utf-8")
        return str(path)
    return write


def tables(connect):
    """``{table: (rows, checksum)}`` of every table of the schema."""
    with connect() as conn:
        names = [r[0] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = %s ORDER BY 1", [SCHEMA])]
        return {n: conn.execute(f"SELECT count(*), md5(string_agg(t::text, '|' ORDER BY t::text)) FROM {SCHEMA}.{n} t")
                .fetchone() for n in names}


def refuse(connect, table, when):
    """The database refuses a row that comes late, as with a full disk in the middle."""
    with connect() as conn:
        conn.read_only = False
        conn.execute(f"CREATE FUNCTION {SCHEMA}.stop_here() RETURNS trigger LANGUAGE plpgsql AS "
                     "$$ BEGIN RAISE EXCEPTION 'stopped by the test'; END $$")
        conn.execute(f"CREATE TRIGGER stop_here BEFORE INSERT ON {SCHEMA}.{table} FOR EACH ROW WHEN ({when}) "
                     f"EXECUTE FUNCTION {SCHEMA}.stop_here()")


def accept(connect):
    with connect() as conn:
        conn.read_only = False
        conn.execute(f"DROP FUNCTION {SCHEMA}.stop_here() CASCADE")


@pytest.mark.parametrize("shared", [True, False], ids=["one appearance", "an appearance each"])
def test_a_broken_write_leaves_no_row_in_any_table(server, connect, gml, shared):  # noqa: F811
    path, tool = gml(shared), citydb_tool()
    kw = dict(host=server.host, port=str(server.port), db="citydb", user=server.user, password=PASSWORD, db_schema=SCHEMA)

    def write(end="terminate", ends=None):
        return update.write_versions(tool, path, kw, connect, SCHEMA, {}, end=end, ends=ends)

    def broken(table, when, before):
        refuse(connect, table, when)
        problem, log, _n = write()
        accept(connect)
        assert problem, (table, log[-500:])
        now = tables(connect)
        assert now == before, (table, {n: (before[n][0], now[n][0]) for n in before if now[n] != before[n]})

    empty = tables(connect)
    # the template is written once and shared by later versions: its roll-back shows in an empty schema only
    broken("feature", f"NEW.objectid = 'F_{N - 2}'", empty)
    broken("feature", f"NEW.objectid = 'B{N - 1}_BUILDING_V3'", empty)
    problem, log, done = write()
    assert done == {"written": 2 * N, "ended": 0}
    assert not problem, log[-800:]
    full = tables(connect)
    filled = {n for n in full if full[n] != empty[n]}
    print({n: full[n][0] for n in sorted(filled)})
    assert filled == set(FILLED)

    for table, when in (("feature", f"NEW.objectid = 'B{N - 1}_BUILDING_V3'"), ("feature", "NEW.objectid = 'F_40'"),
                        ("surface_data_mapping", "NEW.geometry_data_id % 100 = 0"),
                        ("address", "NEW.id % 50 = 0"), ("tex_image", "true")):
        broken(table, when, full)

    # current versions the user was not told about: nothing is written
    assert write(ends=[1])[0].startswith("Somebody else changed these buildings")
    assert tables(connect) == full

    # the swap: every old row ended, or gone with all it had
    assert write()[::2] == ("", {"written": 2 * N, "ended": 2 * N})
    with connect() as conn:
        assert conn.execute(f"SELECT count(*), count(DISTINCT f.objectid) FROM {SCHEMA}.feature f JOIN {SCHEMA}.objectclass c "
                            "ON c.id = f.objectclass_id AND c.is_toplevel = 1 WHERE termination_date IS NULL").fetchone() == (2 * N, 2 * N)
    with connect() as conn:
        conn.read_only = False
        old = [r[0] for r in conn.execute(f"SELECT id FROM {SCHEMA}.feature WHERE termination_date IS NOT NULL")]
        conn.execute("SELECT count(*) FROM citydb_pkg.delete_feature(%s::bigint[], %s::text)", [old, SCHEMA])
    assert write("delete")[0] == ""
    assert {n: c for n, (c, _m) in tables(connect).items()} == {n: c for n, (c, _m) in full.items()}
