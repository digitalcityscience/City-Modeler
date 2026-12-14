"""X1, X2, X4, X7: the agent API gaps a headless caller needs closed.

- X1: export(..., keep_solid_refs=True) writes the building's lodNSolid as XLinks that all resolve to polygons of
  the file; the argument reaches the export operator (False is accepted)
- X2: delete_feature on a Window whose hole is already gone fails with HOLE_NOT_CLOSED and deletes nothing;
  a normal delete closes the hole (the wall loses one interior ring)
- X4: add_opening's source / model / version / confidence / extras are written to the 3.0 file as generic
  attributes of the WindowSurface; set_attributes adds one; a wall and a cgml* name are refused
- X7: add_opening(kind="Door", role="entrance") is a ground notch with the building's address in 3.0 and 2.0;
  a Window with a role, a floating entrance and an unknown role are refused; the layout document passes the
  role too

Old code: add_opening(role=...) and set_attributes do not exist (TypeError / AttributeError); delete_feature
deletes the filling and returns ok with the hole left open; no provenance in the file.

Usage (normal start; a factory start removes the extension wheels on some machines):
  blender -b --python-use-system-env --python-exit-code 1 \\
      --python scripts/headless/test_agent_api_headless.py -- <out_dir>
"""
import os
import sys
import tempfile
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))
sys.path.insert(0, HERE)

import bmesh  # noqa: E402
import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled, footprint  # noqa: E402
from test_b24_header_tool_strip import check, FAILURES  # noqa: E402
from test_b49_opening_filling import element_blocks, front_wall  # noqa: E402

GML = "{http://www.opengis.net/gml/3.2}id"
XL = "{http://www.w3.org/1999/xlink}href"


def new_building(address=True):
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    bpy.ops.cgml.building_new(points=footprint())  # 10 x 8, 9 m
    b = bpy.context.active_object
    if address:
        b["bldg:address:street"] = "Teststrasse"
        b["bldg:address:streetNumber"] = "1"
        b["bldg:address:locality"] = "Hamburg"
    bpy.ops.cgml.roof_add(roof_type="3100")
    return b


def wall_face(api, wall):
    info = api.inspect(str(wall.parent.get("gml_id") if wall.parent else ""))
    gid = str(wall.get("gml_id"))
    for b in info["buildings"]:
        for s in b["surfaces"]:
            if s["gml_id"] == gid:
                f = next(f for f in s["faces"] if f["can_host"])
                return gid, f["index"], f["frame"]
    raise AssertionError("front wall has no host face")


def rings_of(api, wall_id):
    from_mod = import_module(api.__name__.rsplit(".", 1)[0] + ".ring_opening_sync")
    return len(list(from_mod.wall_interior_ring_faces(api.find_object(wall_id))))


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    out = argv[0] if argv else tempfile.mkdtemp(prefix="x_api_")
    os.makedirs(out, exist_ok=True)
    ok, addon = ensure_addon_enabled()
    check("add-on enabled", ok, addon)
    api = import_module(addon + ".shared.agent_api")
    from lxml import etree

    # ---------------------------------------------------------------- X4 + X1
    b = new_building()
    wid, face, fr = wall_face(api, front_wall(b))
    r = api.add_opening(wid, face, 0.7, 0.6, 1.0, 1.2, source="detector", model_name="det", model_version="2",
                        confidence=0.75, extras={"derived_source": "detector", "derived_channels": ["a", "b"]})
    check("X4: window placed", r["ok"], r["message"])
    win = r["created"][0]
    s = api.set_attributes(win, {"derived_review_status": "unreviewed_draft", "derived_size_uncertainty_m": 0.05})
    check("X4: set_attributes on the window", s["ok"] and s["materials"], s["message"])
    bad_wall = api.set_attributes(wid, {"x": "1"})
    bad_name = api.set_attributes(win, {"cgml_source": "x"})
    check("X4: set_attributes refuses a wall and a cgml* name",
          bad_wall["error_code"] == "BAD_ARGUMENT" and bad_name["error_code"] == "BAD_ARGUMENT",
          f"{bad_wall['error_code']} {bad_name['error_code']}")
    p30 = os.path.join(out, "x4_x1_v30.gml")
    e = api.export(p30, version="3.0", keep_solid_refs=True)
    check("X1: export with keep_solid_refs=True", e["ok"] and e["export"].get("xsd") == "valid", e["message"])
    text = open(p30, encoding="utf-8").read()
    blk = [t for g, t in element_blocks(text, "WindowSurface") if g == win or win in t]
    blk = blk[0] if blk else (element_blocks(text, "WindowSurface") or [("", "")])[0][1]
    want = {"placement_source": "detector", "placement_model_name": "det", "placement_model_version": "2",
            "placement_confidence": "0.75", "derived_source": "detector", "derived_channels": '["a", "b"]',
            "derived_review_status": "unreviewed_draft", "derived_size_uncertainty_m": "0.05"}
    tree = etree.parse(p30)
    found = {}
    for ws in tree.iter("{*}WindowSurface"):
        for ga in ws.iter("{*}genericAttribute"):
            for a in ga:
                n = a.find("{*}name")
                v = a.find("{*}value")
                if n is not None and v is not None:
                    found[n.text] = v.text
    missing = {k: v for k, v in want.items() if found.get(k) != v}
    check("X4: provenance and extras written as generic attributes of the WindowSurface", not missing,
          f"missing/different {missing}; found {found}")
    check("X4: no cgml_* key leaks into the file", "cgml_" not in text.replace("cgml-", ""), "")
    polys = {p.get(GML) for p in tree.iter("{*}Polygon")}
    solids = [s_ for s_ in tree.iter("{*}Solid")]
    hrefs = [h.get(XL).lstrip("#") for s_ in solids for h in s_.iter() if h.get(XL)]
    check("X1: the building has a lodNSolid of XLinks that all resolve",
          bool(solids) and bool(hrefs) and all(h in polys for h in hrefs), f"{len(solids)} solid(s), {len(hrefs)} href(s)")
    e2 = api.export(os.path.join(out, "x1_false_v30.gml"), version="3.0", keep_solid_refs=False)
    check("X1: keep_solid_refs=False is accepted (authored buildings keep their solid, B48)", e2["ok"], e2["message"])
    p20 = os.path.join(out, "x4_v20.gml")
    e3 = api.export(p20, version="2.0")
    t20 = open(p20, encoding="utf-8").read() if e3["ok"] else ""
    print("  X4 in 2.0 (recorded, not required by phase 1):",
          "placement_source" in t20 and "derived_source" in t20)

    # ---------------------------------------------------------------- X2
    n_before = rings_of(api, wid)
    d = api.delete_feature(win)
    check("X2: normal delete closes the hole", d["ok"] and rings_of(api, wid) == n_before - 1,
          f"{d['message']} rings {n_before} -> {rings_of(api, wid)}")
    r = api.add_opening(wid, face, 0.3, 0.6, 1.0, 1.2)
    w2 = r["created"][0]
    wall = api.find_object(wid)
    ring_faces = list(import_module(addon + ".shared.ring_opening_sync").wall_interior_ring_faces(wall))
    bm = bmesh.new()
    bm.from_mesh(wall.data)
    bm.faces.ensure_lookup_table()
    bmesh.ops.delete(bm, geom=[bm.faces[i] for i, _p, _l in ring_faces], context='FACES')
    bm.to_mesh(wall.data)
    bm.free()
    n_obj = len(bpy.data.objects)
    d = api.delete_feature(w2)
    check("X2: hole already gone -> HOLE_NOT_CLOSED, nothing deleted",
          not d["ok"] and d["error_code"] == "HOLE_NOT_CLOSED" and api.find_object(w2) is not None
          and len(bpy.data.objects) == n_obj, f"{d['error_code']} {d['message']}")

    # ---------------------------------------------------------------- X7
    b = new_building(address=True)
    wid, face, fr = wall_face(api, front_wall(b))
    H = fr["height"]
    r = api.add_opening(wid, face, 0.3, 1.45 / H, 1.1, 2.1, kind="Door", role="entrance")
    check("X7: entrance placed", r["ok"] and r.get("role") == "entrance", r["message"])
    ent = api.find_object(r["created"][0])
    check("X7: entrance is a ground notch, flagged", ent.get("cgml_authoring_topology") == "ground_notch"
          and bool(ent.get("cgml_entrance_door")), str(ent.get("cgml_authoring_topology")))
    r = api.add_opening(wid, face, 0.7, 4.05 / H, 0.9, 2.1, kind="Door", topology="FLOATING")
    check("X7: other door floats, no role", r["ok"] and r.get("role") is None
          and api.find_object(r["created"][0]).get("cgml_authoring_topology") == "floating_ring", r["message"])
    for v, tag in (("3.0", "DoorSurface"), ("2.0", "Door")):
        pth = os.path.join(out, f"x7_v{v.replace('.', '')}.gml")
        e = api.export(pth, version=v)
        t = open(pth, encoding="utf-8").read()
        blocks = element_blocks(t, tag)
        with_addr = [g for g, bb in blocks if "address" in bb]
        check(f"X7 {v}: one {tag} with the address (the entrance), XSD valid",
              e["ok"] and e["export"].get("xsd") == "valid" and len(blocks) == 2 and len(with_addr) == 1,
              f"{len(blocks)} {tag}, with address {len(with_addr)}, xsd {e['export'].get('xsd')}")
    refused = [api.add_opening(wid, face, 0.5, 0.5, 1, 1.2, kind="Window", role="entrance")["error_code"],
               api.add_opening(wid, face, 0.5, 0.2, 1, 2, kind="Door", role="entrance",
                               topology="FLOATING")["error_code"],
               api.add_opening(wid, face, 0.5, 0.2, 1, 2, kind="Door", role="garage")["error_code"]]
    check("X7: window role, floating entrance and unknown role refused", refused == ["BAD_ARGUMENT"] * 3,
          str(refused))

    b = new_building(address=True)
    wid, face, fr = wall_face(api, front_wall(b))
    layout = {"schema": "cgml-facade-layout/1", "building_gml_id": str(b.get("gml_id")), "wall_gml_id": wid,
              "face_index": face, "units": "m",
              "openings": [{"kind": "Door", "role": "entrance", "u": 0.3, "v": 1.45 / fr["height"],
                            "width": 1.1, "height": 2.1}]}
    r = api.apply_facade_layout(layout)
    door = api.find_object(r["created"][0]) if r.get("created") else None
    check("X7: layout role 'entrance' gives a flagged ground notch", r["ok"] and door is not None
          and door.get("cgml_authoring_topology") == "ground_notch" and bool(door.get("cgml_entrance_door")),
          r["message"])
    bad = api.validate_layout(dict(layout, openings=[dict(layout["openings"][0], kind="Window")]))
    check("X7: validate_layout refuses a window with a role", any("role" in p for p in bad), str(bad))

    # ---------------------------------------------------------------- X2 + B55 on a multi-face wall
    # An imported WallSurface object can hold faces of several facades. A ground-notch door on a face that is not
    # the object's first face must still be closed by delete_feature (the notch was projected onto face 0's plane
    # before, nothing was dissolved, and with X2 the delete is refused).
    bd = os.environ.get("CITY_MODELER_SAMPLES") or os.path.expanduser("~/Desktop/blender_test_files/buildings")
    sample = os.path.join(bd, "buildings_lod3_citygml_3_0.gml")
    if not os.path.isfile(sample):
        check("multi-face wall sample present", False, sample)
    else:
        bpy.ops.wm.read_homefile(use_empty=True)
        bpy.ops.cgml3.import_gml_file(filepath=sample)
        cand = None
        for b in api.inspect()["buildings"]:
            for s in b["surfaces"]:
                faces = [f for f in s["faces"] if f.get("role") == "polygon"]
                n0 = faces[0].get("normal") if faces else None
                for f in faces[1:]:
                    fr = f.get("frame")
                    if f["can_host"] and fr and fr["width"] >= 3 and fr["height"] >= 3 and n0 and f.get("normal") \
                            and sum(a * c for a, c in zip(n0, f["normal"])) < 0.9:
                        cand = cand or (s["gml_id"], f["index"], fr)
        check("a wall object with a host face that is not parallel to its first face", cand is not None)
        if cand:
            wid, face, fr = cand
            wall = api.find_object(wid)
            before = sorted(tuple(round(c, 4) for c in (wall.matrix_world @ v.co)) for v in wall.data.vertices)
            r = api.add_opening(wid, face, 0.5, 1.2 / fr["height"], 1.0, 2.0, kind="Door", role="entrance")
            check("multi-face wall: entrance notch on a later face", r["ok"] and r.get("topology") == "ground_notch",
                  r["message"])
            d = api.delete_feature(r["created"][0]) if r["ok"] else {"ok": False, "message": "not placed"}
            after = sorted(tuple(round(c, 4) for c in (wall.matrix_world @ v.co)) for v in wall.data.vertices)
            check("multi-face wall: delete closes the notch, the wall's corners are as before",
                  d["ok"] and after == before, f"{d['message']}; corners {len(before)} -> {len(after)}")

    print("ALL PASS" if not FAILURES else f"FAILED: {len(FAILURES)}")
    sys.exit(1 if FAILURES else 0)


main()
