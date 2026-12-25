# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
"""What a save to the real local 3DCityDB v5 says and what it does, compared with SQL: textures kept, what the new
version does not have, attribute types, edits a load would throw away, copies with the same id, another CRS, an
upload with a filter, an upload over what somebody else changed. Own schema ``db_truth``, dropped at the end; skips like test_db_live.py."""
import json
import os
import re
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tests"))
import rich_building  # noqa: E402
import test_db_live as live  # noqa: E402
from test_db_live import (HOST, PORT, ROOT, SMALL, USER, NOTES, buildings, check, checksum, go, key, kinds,  # noqa: E402
                          lift, main, new_file, pick, pick_model, press, psql, root_of, rows, view)

S = "db_truth"
KW = dict(db_host=HOST, db_port=str(PORT), db_user=USER)
TREE = ("WITH RECURSIVE t(id) AS (SELECT {fid}::bigint UNION SELECT p.val_feature_id FROM t JOIN {s}.property p ON p.feature_id = t.id "
        "WHERE p.val_feature_id IS NOT NULL AND p.val_relation_type = 1) ")


def textured_file(n=3):
    """Buildings with a texture each, in the extent of the city model."""
    src = Path(ROOT) / "test_files" / "Building"
    out = Path(tempfile.mkdtemp())
    shutil.copy2(src / "SemanticHierarchy_Appearance_facade.png", out)
    text = (src / "SemanticHierarchy_Appearance_FullAppearance_LoD3_CityGML3.gml").read_text(encoding="utf-8")
    member = re.search(r"<cityObjectMember>.*?</cityObjectMember>", text, re.S)[0]
    data = re.search(r"<app:surfaceData>.*</app:surfaceData>", text, re.S)[0]

    def copy(part, i):
        def moved(m):
            return m[1] + " ".join(str(float(v) + (565000 + 10 * i, 5934000, 0)[k % 3]) for k, v in enumerate(m[2].split()))
        return re.sub(r"(<gml:posList[^>]*>)([^<]+)", moved, part.replace("SEMHIER_APP_FULL", f"B{i}"))
    one = "<appearanceMember><app:Appearance><app:theme>t</app:theme>{}</app:Appearance></appearanceMember>"
    (out / "tex.gml").write_text(text[:text.index("<cityObjectMember>")] + "".join(copy(member, i) for i in range(n))
                                 + "".join(one.format(copy(data, i)) for i in range(n)) + "</CityModel>", encoding="utf-8")
    return str(out / "tex.gml")


def current(objectid):
    return [i for i, ended in rows(objectid, S) if not ended]


def textured(fid):
    """Textured rings of a version whose image is in the database."""
    return int(psql(TREE.format(s=S, fid=fid) + f"SELECT coalesce(sum((SELECT count(*) FROM jsonb_object_keys(m.texture_mapping))), 0) "
                    f"FROM t JOIN {S}.geometry_data g ON g.feature_id = t.id JOIN {S}.surface_data_mapping m ON m.geometry_data_id = g.id "
                    f"JOIN {S}.surface_data d ON d.id = m.surface_data_id JOIN {S}.tex_image i ON i.id = d.tex_image_id "
                    "WHERE length(i.image_data) > 0"))


def names(fid):
    """{property name: how many} of a version itself."""
    return {a: int(b) for a, b in (r.split("|") for r in psql(
        f"SELECT name, count(*) FROM {S}.property WHERE feature_id = {fid} AND parent_id IS NULL GROUP BY 1").splitlines())}


def find(schema=S):
    yield from go("Connect", "cgml3.db_discover")
    pick_model(schema)
    # B0.. of textured_file are a little west of the sample buildings
    yield from go("Find", "cgml3.db_browse_view", use_extent=True, extent=(560000.0, 5930000.0, 570000.0, 5940000.0))


def wait_dialog():
    """The button; its job ends with a dialog."""
    while live.bj.running() is not None:
        yield 0.05
    yield 0.4


def textures():
    live.schema(S, textured_file())
    new_file()
    yield 0.4
    yield from find()
    ids = sorted(r.objectid for r in live.bc.active_session(bpy.context).rows)
    a, b, c = ids
    old = current(a)[0]
    n = textured(old)
    pick(ids)
    yield from go("Load textured", "cgml3.db_browse_load", mode='HIGHEST', words=["Imported 3 features"])
    images = [i for i in bpy.data.images if i.source == 'FILE']
    check("images are in the .blend", images and all(i.packed_file for i in images), [i.filepath for i in images])
    lift(a, 0.2)
    yield from go("Commit textured", "cgml3.db_commit", limit=0.35, words=["1 updated"])
    check("... with all its textures (SQL)", n > 0 and textured(current(a)[0]) == n and textured(old) == n, (n, textured(current(a)[0])))
    check("... nothing said about them", "texture" not in NOTES[-1][1], NOTES)

    path = os.path.join(tempfile.mkdtemp(), "saved.blend")
    with view():
        bpy.ops.wm.save_as_mainfile(filepath=path, copy=True)
        size = os.path.getsize(path)
        for i in images:
            i.unpack(method='REMOVE') if i.packed_file else None
        bpy.ops.wm.save_as_mainfile(filepath=path + "2", copy=True)
        print("NOTE .blend with images", size, "without", os.path.getsize(path + "2"))
        bpy.ops.wm.open_mainfile(filepath=path, load_ui=False)
    yield 0.5
    live.creds._session[f"{USER}@{HOST}:{PORT}"] = live.SECRET
    lift(b, 0.2)
    yield from go("Commit after save and reopen", "cgml3.db_commit", limit=0.4, words=["1 updated"])
    check("... with all its textures (SQL)", textured(current(b)[0]) == n, textured(current(b)[0]))

    # an image that is gone
    for i in bpy.data.images:
        if i.source == 'FILE' and i.packed_file:
            i.unpack(method='REMOVE')
            i.filepath = "C:\\nowhere\\gone.png"
    lift(c, 0.2)
    NOTES.clear()
    press("cgml3.db_commit", dialog=True)
    yield from wait_dialog()
    items = [(i.objectid, i.no_image, i.lost) for i in bpy.context.window_manager.cgml3_db_commit_items]
    check("the dialog names the building without its image", [i[:2] for i in items] == [(c, True)] , items)
    yield from key('ESC')
    yield 0.4
    yield from go("Commit without its image", "cgml3.db_commit", level='WARNING', words=["1 building loses a texture, its image file is missing"])
    out = os.path.join(tempfile.mkdtemp(), "x.gml")
    bpy.context.scene.cgml3.export_textures = True
    with view():
        bpy.ops.cgml3.export_gml_file(filepath=out, citygml_version='3.0')
    rec = live.scope.last_export(bpy.context.scene)
    check("a file export says it too", len(rec["no_image"]) == 3 and "lose a texture" in rec["notes"][0], rec.get("notes"))


def losses():
    live.schema(S, SMALL)
    new_file()
    yield 0.4
    yield from find()
    ids = sorted(r.objectid for r in live.bc.active_session(bpy.context).rows)
    a, b, c = ids
    old = current(a)[0]
    pick(ids)
    yield from go("Load", "cgml3.db_browse_load", words=["Imported 3 features"])
    lift(a)
    before = checksum(S)
    NOTES.clear()
    press("cgml3.db_commit", dialog=True)
    yield from wait_dialog()
    (item,) = bpy.context.window_manager.cgml3_db_commit_items
    said = live.addon("citydb.losses").lines([(a, json.loads(item.lost))])
    print("NOTE dialog", said)
    check("comparing writes nothing", checksum(S) == before and not NOTES, NOTES)
    yield from key('ESC')
    yield 0.4
    yield from go("Commit", "cgml3.db_commit", words=["1 updated", "not kept from the old version: 2 external references, terrain line"])
    was, now = names(old), names(current(a)[0])
    missing = {k: n - now.get(k, 0) for k, n in was.items() if n > now.get(k, 0)}
    print("NOTE missing by SQL", missing)
    check("the dialog lists what SQL misses, nothing else",
          said == ["Not kept in the new version: 2 external references, terrain line. They stay in the old version (history)."]
          and missing == {"externalReference": 2, "lod2TerrainIntersectionCurve": 1}, (said, missing))

    def kind(fid):
        return psql(f"SELECT datatype_id, val_string, val_timestamp FROM {S}.property WHERE feature_id = {fid} AND name = 'Grundrissaktualitaet'")
    check("a text that looks like a date is a text again", kind(old) == kind(current(a)[0]) == "5|2023-01-26|", kind(current(a)[0]))

    # F13: Ctrl+Z behind one's own commit; the commit after it is no conflict
    with view():
        bpy.ops.ed.undo_push(message="edit")
        lift(b)
        bpy.ops.ed.undo_push(message="edit")
    yield from go("Commit b", "cgml3.db_commit", words=["1 updated"])
    with view():
        bpy.ops.ed.undo()
        bpy.ops.ed.undo()
    yield 0.3
    check("Ctrl+Z: the old state is pending", kinds().get(b) == "changed", kinds())
    yield from go("Commit after Ctrl+Z", "cgml3.db_commit", words=["updated"])
    check("... one current version", len(current(b)) == 1 and not kinds(), rows(b, S))

    # F7: Update follows the rule of Commit
    ok, log = live.tool.import_citygml_to_db(SMALL, **live.conn(S), import_mode="terminate", feature_ids=[c])
    assert ok, log
    lift(c)
    before = checksum(S)
    with view():
        bpy.ops.object.select_all(action='DESELECT')
        root_of(c).select_set(True)
        bpy.context.view_layer.objects.active = root_of(c)
    yield from go("Update of what somebody else changed", "cgml3.db_update_feature", dry_run=False, confirmed=True,
                  expected_ids=str(current(c)[0]), level='ERROR', words=["changed in the database too (see the Save tab). Nothing written"])
    s = live.bc.active_session(bpy.context)
    check("... nothing written, the choices are there", checksum(S) == before and list(s.last_update["conflicts"]) == [c], s.last_update)

    # F5: a load does not throw edits away
    pick([c])
    yield from go("Load an edited building", "cgml3.db_browse_load", level='ERROR',
                  words=["has changes that are not saved to the database. Commit or Unload it first"])
    check("... it is still edited", kinds().get(c) == "changed", kinds())
    yield from go("Unload it", "cgml3.db_browse_unload", all=True, words=["Unloaded"])
    check("... the conflict is over", not s.last_update.get("conflicts"), s.last_update)
    yield from go("Find again", "cgml3.db_browse_view", use_extent=True, extent=(560000.0, 5930000.0, 570000.0, 5940000.0))
    pick(ids)
    # a warning: the outline of the version that ended is still listed, and left out
    yield from go("Load again", "cgml3.db_browse_load", level='WARNING', words=["Imported 3 features"])
    yield from go("Load unchanged ones again", "cgml3.db_browse_load", level='WARNING', words=["Imported 3 features"])
    check("... it is the current version", int(root_of(c)["cgml3_db_feature_id"]) == current(c)[0] and not kinds(), kinds())

    # F5: Shift+D
    src = root_of(a)
    with view():
        bpy.ops.object.select_all(action='DESELECT')
        for o in (src, *src.children_recursive):
            o.select_set(True)
        bpy.context.view_layer.objects.active = src
        bpy.ops.object.duplicate()
    live.reg.mark_dirty()
    before = checksum(S)
    for label, kw in (("Commit", {}), ("Commit button", {"dialog": True})):
        yield from go(f"{label} with a copy", "cgml3.db_commit", level='ERROR', words=[f"Two buildings share the id {a}: ", "Nothing written"], **kw)
    check("... nothing written", checksum(S) == before)
    twin = next(o for o in bpy.context.selected_objects if o.get("gml_id") == a)
    twin["gml_id"] = "COPY_1"
    live.reg.mark_dirty()
    yield 0.6
    check("a new id makes it a new building", kinds() == {"COPY_1": "new"}, kinds())
    with view():
        bpy.data.batch_remove([twin, *twin.children_recursive])
    live.reg.mark_dirty()


def upload():
    kw = dict(KW, db_name="citydb", db_schema=S)
    n = buildings(S)
    yield from go("Upload one of three", "cgml3.export_to_db", import_feature_ids=current_ids()[0], limit=0.35,
                  words=["Uploaded to the database: 1 building written, 1 old version ended (kept as history); the area and other "
                         "filters left out 2 of 3"], **kw)
    check("... SQL says the same", buildings(S) == n and len([1 for _i, t in rows(current_ids()[0], S) if t]) >= 1, buildings(S))
    if "citydb_demo" not in [m.database for m in bpy.context.window_manager.cgml3_db_models]:
        return
    lift(current_ids()[0])
    demo = 'SELECT count(*) FROM citydb.feature'
    before = live.subprocess.run(["docker", "exec", live.CONTAINER, "psql", "-qtA", "-U", USER, "-d", "citydb_demo", "-c", demo],
                                 capture_output=True, text=True).stdout
    words = ["The scene is in EPSG:25832, the city model in EPSG:3857. Nothing written"]
    yield from go("Upload to another CRS", "cgml3.export_to_db", level='ERROR', words=words, **dict(kw, db_name="citydb_demo", db_schema="citydb"))
    wm = bpy.context.window_manager
    wm.cgml3_db_models_index = [f"{i.database}/{i.schema}" for i in wm.cgml3_db_models].index("citydb_demo/citydb")
    yield 0.4
    yield from go("Commit to another CRS", "cgml3.db_commit", level='ERROR', words=words)
    yield from go("Commit button, another CRS", "cgml3.db_commit", dialog=True, level='ERROR', words=words)
    after = live.subprocess.run(["docker", "exec", live.CONTAINER, "psql", "-qtA", "-U", USER, "-d", "citydb_demo", "-c", demo],
                                capture_output=True, text=True).stdout
    check("... nothing written", before == after, after)


def facts(fid):
    """Every property of a version and what belongs to it: (class, name, type, value, unit, code list)."""
    own = "', '".join(("creationDate", "terminationDate", "boundary", "address", "appearance", "lod2Solid", "lod2MultiSurface"))
    return Counter(psql(
        TREE.format(s=S, fid=fid) + f"SELECT CASE WHEN f.id = {fid} THEN '' ELSE c.classname END, concat_ws('/', pp.name, p.name), d.typename, "
        "coalesce(p.val_string, p.val_int::text, p.val_double::text, p.val_timestamp::text, p.val_uri, p.val_array::text), p.val_uom, "
        f"p.val_codespace FROM t JOIN {S}.feature f ON f.id = t.id JOIN {S}.objectclass c ON c.id = f.objectclass_id JOIN {S}.property p "
        f"ON p.feature_id = f.id LEFT JOIN {S}.property pp ON pp.id = p.parent_id LEFT JOIN {S}.datatype d ON d.id = p.datatype_id "
        f"WHERE p.name NOT IN ('{own}') UNION ALL SELECT '', 'identifier', '', identifier, '', identifier_codespace FROM {S}.feature "
        f"WHERE id = {fid} UNION ALL SELECT '', 'validTo', '', valid_to::text, '', '' FROM {S}.feature WHERE id = {fid}").splitlines())


def dialog():
    """What the dialog of Commit says is lost; it is closed again."""
    NOTES.clear()
    press("cgml3.db_commit", dialog=True)
    yield from wait_dialog()
    lines = live.addon("citydb.losses").lines(
        [(i.objectid, json.loads(i.lost)) for i in bpy.context.window_manager.cgml3_db_commit_items])
    yield from key('ESC')
    yield 0.4
    print("NOTE dialog", lines)
    return lines


def rich():
    """Whatever a building says beyond what the scene holds is in the new version, or named."""
    path = os.path.join(tempfile.mkdtemp(), "rich.gml")
    a, _b = rich_building.write(SMALL, path, '<bldg:storeyHeightsAboveGround uom="m">4 3 3 3 3</bldg:storeyHeightsAboveGround>')
    live.schema(S, path)
    new_file()
    yield 0.4
    yield from find()
    pick([a])
    yield from go("Load a rich building", "cgml3.db_browse_load", mode='HIGHEST', words=["Imported 1 feature"])
    was = facts(current(a)[0])
    lift(a, 0.5)
    said = " ".join((yield from dialog()))
    yield from go("Commit it", "cgml3.db_commit", limit=0.6, words=["1 updated"])
    now = facts(current(a)[0])
    gone = [line.split("|") for line in was - now]
    missing = {name for _cls, name, *_ in gone}
    print("NOTE missing by SQL", sorted((was - now).elements()), "| new", sorted((now - was).elements()))
    kept = {"function", "name", "identifier", "RoofArea", "Protection", "Permit", "storeyHeightsAboveGround", "class", "usage", "Inspected"}
    check("names, codes, units and lists are kept (SQL)", not kept & {name for cls, name, *_ in gone if not cls}, gone)
    check("the dialog names what SQL misses", missing and all(
        any(w in said for w in (m, m.split("/")[0], {"externalReference": "external reference"}.get(m, m))) for m in missing
        if "Terrain" not in m), (missing, said))
    check("... and the name of the appearance", "appearance theme name heat" in said, said)
    lift(a, 0.5)
    was = facts(current(a)[0])
    said = yield from dialog()
    yield from go("Commit it again", "cgml3.db_commit", limit=0.6, words=["1 updated"])
    check("the second time nothing is lost, and nothing said", not was - facts(current(a)[0]) and not said, (was - facts(current(a)[0]), said))

    # the check itself fails
    root_of(a)["bldg:storeyHeightsAboveGround"] = "<bpy id property array [5]>"
    lift(a, 0.5)
    yield from go("Commit when the check fails", "cgml3.db_commit", limit=0.6, level='ERROR',
                  words=[f"Checking the changes failed for {a}; nothing written. Details: Text Editor > citydb_"])
    check("... no Java", "java" not in str(NOTES).lower() and "Exception" not in str(NOTES), NOTES)


def whole_model():
    """An LoD3 building loaded as LoD2 loses its LoD3 model: said first, with the numbers of the database."""
    live.schema(S, textured_file(1))
    new_file()
    yield 0.4
    yield from find()
    (b,) = [r.objectid for r in live.bc.active_session(bpy.context).rows]
    pick([b])
    yield from go("Load LoD3 as LoD2", "cgml3.db_browse_load", words=["Imported 1 feature"])

    def count(classes):
        return int(psql(TREE.format(s=S, fid=current(b)[0]) + f"SELECT count(DISTINCT t.id) FROM t JOIN {S}.feature f ON f.id = t.id JOIN "
                        f"{S}.objectclass c ON c.id = f.objectclass_id JOIN {S}.property p ON p.feature_id = t.id "
                        f"WHERE c.classname ~ '{classes}' AND p.name ~ '^lod3'"))
    surfaces, openings = count("(Roof|Wall|Ground)Surface"), count("Window|Door")
    meshes = [o for o in root_of(b).children_recursive if o.type == 'MESH']
    meshes[0].data.vertices[0].co.z += 0.3
    meshes[0].data.update()
    live.reg.mark_dirty()
    lines = yield from dialog()
    check("the lost model is named first, as SQL counts it", lines and surfaces and lines[0].startswith(
        f"Not kept in the new version: LoD3 model: {surfaces} surfaces, {openings} opening"), (surfaces, openings, lines))


def upload_rules():
    kw = dict(KW, db_name="citydb", db_schema=S)
    live.schema(S, SMALL)
    new_file()
    yield 0.4
    yield from find()
    ids = a, b, c = sorted(r.objectid for r in live.bc.active_session(bpy.context).rows)
    pick(ids)
    yield from go("Load", "cgml3.db_browse_load", words=["Imported 3 features"])
    lift(b)
    yield from go("Upload", "cgml3.export_to_db", limit=0.4, words=["3 buildings written, 3 old versions ended"], **kw)
    check("what was uploaded is the base now", not kinds(), kinds())
    lift(b)
    yield from go("Upload once more", "cgml3.export_to_db", limit=0.4, words=["3 buildings written"], **kw)

    # somebody else
    ok, log = live.tool.import_citygml_to_db(SMALL, **live.conn(S), import_mode="terminate", feature_ids=[a])
    assert ok, log
    yield from go("Commit with nothing changed", "cgml3.db_commit", level='ERROR', words=[
        "Nothing to commit. 1 building is newer in the database than in this scene: load it again"])
    check("... the list knows it", getattr(live.bc.active_session(bpy.context), "newer", None) == {a})
    lift(a)
    before = checksum(S)
    refusal = ["1 of the buildings changed in the database too", "Nothing written"]
    yield from go("Upload over it", "cgml3.export_to_db", limit=0.4, level='ERROR', words=refusal, **kw)
    check("... nothing written (SQL)", checksum(S) == before)
    s = live.bc.active_session(bpy.context)
    check("... with the choices of Commit", list(s.last_update.get("conflicts", {})) == [a], s.last_update)
    s.accepted[a] = current(a)
    yield from go("Upload after Keep My Version", "cgml3.export_to_db", limit=0.4, words=["3 buildings written"], **kw)
    check("... one current version each", [len(current(i)) for i in ids] == [1, 1, 1])

    src = root_of(a)
    with view():
        bpy.ops.object.select_all(action='DESELECT')
        for o in (src, *src.children_recursive):
            o.select_set(True)
        bpy.context.view_layer.objects.active = src
        bpy.ops.object.duplicate()
    live.reg.mark_dirty()
    before = checksum(S)
    yield from go("Upload with a copy", "cgml3.export_to_db", level='ERROR', words=[f"Two buildings share the id {a}: ", "Nothing written"], **kw)
    check("... nothing written (SQL)", checksum(S) == before)

    # from a file: the button keeps its meaning, and says it before
    new_file()
    yield 0.4
    with view():
        bpy.ops.cgml3.import_gml_file(filepath=SMALL, load_mode='ALL')
    yield 0.5
    psql(f"UPDATE {S}.property SET val_string = val_string || 'x', name = 'colleague' WHERE feature_id = {current(b)[0]} AND name = 'roofType'")
    before = checksum(S)
    op, seen = bpy.types.CGML3_OT_export_to_db, []
    invoke = op.invoke

    def confirmed(self, context, event):   # OK in the first dialog; the second one stays open
        if getattr(self, "from_dialog", False):
            seen.extend(getattr(self, "replaces", ()))
            return invoke(self, context, event)
        self.asks = True
        return self.execute(context)
    op.invoke = confirmed
    try:
        NOTES.clear()
        press("cgml3.export_to_db", dialog=True, **kw)
        yield from wait_dialog()
        yield from key('ESC')
        yield 0.4
    finally:
        op.invoke = invoke
    print("NOTE upload dialog", seen)
    check("the dialog says what is ended", seen and seen[0] == "3 current versions in the database will be ended (they stay as history).", seen)
    check("... and what is not kept", any("colleague" in line for line in seen), seen)
    check("... nothing is written before OK (SQL)", checksum(S) == before)
    yield from go("Upload of a file", "cgml3.export_to_db", limit=0.4, words=["3 buildings written, 3 old versions ended"], **kw)


def current_ids():
    return sorted(live.scope.top_level_feature_objects(bpy.context.scene))


def test():
    if not live.setup():
        return
    try:
        yield from textures()
        yield from losses()
        yield from upload()
        yield from rich()
        yield from whole_model()
        yield from upload_rules()
        live.no_password()
    finally:
        psql(f"DROP SCHEMA IF EXISTS {S} CASCADE")


main(test)
