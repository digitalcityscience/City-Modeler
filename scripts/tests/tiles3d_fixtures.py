"""Synthetic OGC 3D Tiles fixtures for the 3DT-1 tests (no third-party data; licence-free).

``write_fixture(folder)`` writes a small tileset around a point in EPSG:25832 and returns the
expected buildings in scene coordinates:

    tileset.json                  root, region volume, REPLACE
      sub/tileset.json            external tileset (box volume) -> b3dm with 2 buildings (RTC + ENU node matrix)
      glb tile                    glTF 2.0 content with EXT_mesh_features ids (no metadata table)
      cmpt tile                   composite holding a b3dm with 1 building
      tex tile                    b3dm with TEXCOORD_0 and an embedded PNG
      pnts tile                   unsupported point cloud (must be reported)
      implicit tile               implicit tiling (must be reported)
      far tile                    region far away (must not be selected)
      add/ tile                   ADD refinement: parent + child content of one building id

Needs numpy and pyproj (Blender has both; the unit tests skip without them).
"""
from __future__ import annotations

import json
import math
import os
import struct
import zlib

import numpy as np

CRS = "EPSG:25832"
CENTER = (564855.0, 5934333.0)          # synthetic place (Hamburg-like coordinates, made-up buildings)
GROUND = 19.0


def _transformers():
    from pyproj import Transformer
    to_geo = Transformer.from_crs(CRS, "EPSG:4937", always_xy=True)
    to_ecef = Transformer.from_crs("EPSG:4937", "EPSG:4936", always_xy=True)
    return to_geo, to_ecef


def box(cx, cy, w, d, h, z0=GROUND):
    """(vertices (8,3) scene CRS, triangles (12,3)) of a closed axis-aligned box."""
    x0, x1, y0, y1, z1 = cx - w / 2, cx + w / 2, cy - d / 2, cy + d / 2, z0 + h
    v = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                  [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]], float)
    q = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    t = []
    for a, b, c, d_ in q:
        t += [(a, b, c), (a, c, d_)]
    return v, np.array(t, np.int64)


def to_ecef(v):
    to_geo, to_ecef_ = _transformers()
    lon, lat, h = to_geo.transform(v[:, 0], v[:, 1], v[:, 2])
    x, y, z = to_ecef_.transform(lon, lat, h)
    return np.column_stack([x, y, z]), np.radians(np.column_stack([lon, lat]))


def enu_rotation(lon, lat):
    """Rotation whose columns are east, north, up at lon/lat (radians)."""
    e = np.array([-math.sin(lon), math.cos(lon), 0.0])
    n = np.array([-math.sin(lat) * math.cos(lon), -math.sin(lat) * math.sin(lon), math.cos(lat)])
    u = np.array([math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat)])
    return np.column_stack([e, n, u])


Z_UP_TO_Y_UP = np.array([[1, 0, 0], [0, 0, 1], [0, -1, 0]], float)   # inverse of 3D Tiles' Y-up -> Z-up


# ------------------------------------------------------------------------------ glTF writer

def _pad(b: bytes, fill=b"\0") -> bytes:
    return b + fill * (-len(b) % 4)


def glb(meshes, *, node_matrix=None, extensions_used=(), extensions_required=(), feature_ext=False,
        image_png=None, cesium_rtc=None, property_table=None) -> bytes:
    """meshes: list of dict(positions (N,3) float, triangles (M,3), batch (N,) int, uv (N,2) or None).
    ``property_table``: {name: [string per feature id]} written as an EXT_structural_metadata table
    (implies ``feature_ext``; the pg2b3dm / basemap.de layout)."""
    feature_ext = feature_ext or property_table is not None
    blob, views, accs, prims = bytearray(), [], [], []

    def add(arr, ctype, typ, target=None, minmax=False):
        data = arr.tobytes()
        v = {"buffer": 0, "byteOffset": len(blob), "byteLength": len(data)}
        if target:
            v["target"] = target
        views.append(v)
        blob.extend(_pad(data))
        a = {"bufferView": len(views) - 1, "componentType": ctype, "count": int(arr.shape[0]), "type": typ}
        if minmax:
            a["min"], a["max"] = arr.min(0).tolist(), arr.max(0).tolist()
        accs.append(a)
        return len(accs) - 1

    for m in meshes:
        attrs = {"POSITION": add(np.asarray(m["positions"], np.float32), 5126, "VEC3", 34962, True)}
        ids = np.asarray(m["batch"], np.float32).reshape(-1, 1)
        prim = {"attributes": attrs, "indices": add(np.asarray(m["triangles"], np.uint32).reshape(-1, 1), 5125,
                                                    "SCALAR", 34963), "mode": 4, "material": 0}
        if feature_ext:
            attrs["_FEATURE_ID_0"] = add(ids, 5126, "SCALAR", 34962)
            fid = {"featureCount": int(ids.max()) + 1, "attribute": 0}
            if property_table is not None:
                fid["propertyTable"] = 0
            prim["extensions"] = {"EXT_mesh_features": {"featureIds": [fid]}}
        else:
            attrs["_BATCHID"] = add(ids, 5126, "SCALAR", 34962)
        if m.get("uv") is not None:
            attrs["TEXCOORD_0"] = add(np.asarray(m["uv"], np.float32), 5126, "VEC2", 34962)
        prims.append(prim)
    mat = {"name": "M_0", "pbrMetallicRoughness": {"baseColorFactor": [0.8, 0.7, 0.6, 1.0]}}
    js = {"asset": {"version": "2.0", "generator": "city-modeler synthetic fixture"},
          "scene": 0, "scenes": [{"nodes": [0]}], "meshes": [{"primitives": prims}], "materials": [mat],
          "accessors": accs, "bufferViews": views, "buffers": [{"byteLength": 0}]}
    node = {"mesh": 0, "name": "FIXTURE"}
    if node_matrix is not None:
        node["matrix"] = np.asarray(node_matrix, float).reshape(4, 4).ravel(order="F").tolist()
    js["nodes"] = [node]
    if image_png is not None:
        views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": len(image_png)})
        blob.extend(_pad(image_png))
        js["images"] = [{"bufferView": len(views) - 1, "mimeType": "image/png"}]
        js["textures"] = [{"source": 0}]
        mat["pbrMetallicRoughness"]["baseColorTexture"] = {"index": 0}
    if cesium_rtc is not None:
        js["extensions"] = {"CESIUM_RTC": {"center": list(cesium_rtc)}}
        extensions_used = tuple(extensions_used) + ("CESIUM_RTC",)
    if feature_ext:
        extensions_used = tuple(extensions_used) + ("EXT_mesh_features",)
    if property_table is not None:
        cols, count = {}, len(next(iter(property_table.values())))
        for name, vals in property_table.items():
            raw = [str(v).encode() for v in vals]
            offs = np.cumsum([0] + [len(r) for r in raw]).astype(np.uint32)
            col = {}
            for key, data in (("values", b"".join(raw)), ("stringOffsets", offs.tobytes())):
                views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": len(data)})
                blob.extend(_pad(data))
                col[key] = len(views) - 1
            cols[name] = col
        js.setdefault("extensions", {})["EXT_structural_metadata"] = {
            "schema": {"id": "schema", "classes": {"building": {"properties": {
                n: {"type": "STRING"} for n in property_table}}}},
            "propertyTables": [{"class": "building", "count": count, "properties": cols}]}
        extensions_used = tuple(extensions_used) + ("EXT_structural_metadata",)
    if extensions_used:
        js["extensionsUsed"] = sorted(set(extensions_used))
    if extensions_required:
        js["extensionsRequired"] = list(extensions_required)
    js["buffers"][0]["byteLength"] = len(blob)
    jb = _pad(json.dumps(js).encode(), b" ")
    total = 12 + 8 + len(jb) + 8 + len(blob)
    return (struct.pack("<4sII", b"glTF", 2, total) + struct.pack("<II", len(jb), 0x4E4F534A) + jb
            + struct.pack("<II", len(blob), 0x004E4942) + bytes(blob))


def b3dm(glb_bytes, feature_table: dict, batch_table: dict | None) -> bytes:
    ft = _pad(json.dumps(feature_table).encode(), b" ")
    bt = _pad(json.dumps(batch_table, ensure_ascii=False).encode(), b" ") if batch_table else b""
    total = 28 + len(ft) + len(bt) + len(glb_bytes)
    return struct.pack("<4s6I", b"b3dm", 1, total, len(ft), 0, len(bt), 0) + ft + bt + glb_bytes


def cmpt(*tiles) -> bytes:
    body = b"".join(_pad(t) for t in tiles)
    return struct.pack("<4sIII", b"cmpt", 1, 16 + len(body), len(tiles)) + body


def png_rgb(w=2, h=2, rgb=(200, 60, 40)) -> bytes:
    raw = b"".join(b"\0" + bytes(rgb) * w for _ in range(h))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


# ------------------------------------------------------------------------------ fixture

def _region(lonlat_rad, hmin=0.0, hmax=80.0, pad=1e-6):
    w, s = lonlat_rad.min(0) - pad
    e, n = lonlat_rad.max(0) + pad
    return [float(w), float(s), float(e), float(n), hmin, hmax]


def _encode_tile(buildings, *, rtc=True, enu=True, uv=False, feature_ext=False, png=None, cesium_rtc=False, split=None):
    """buildings: list of (id, verts scene CRS, tris). Returns (positions etc. for glb, rtc, region).
    ``split``: the triangles from this one on are a second part without UVs."""
    allv = np.vstack([b[1] for b in buildings])
    ecef_all, ll = to_ecef(allv)
    center = ecef_all.mean(0) if (rtc or cesium_rtc) else np.zeros(3)
    lon, lat = ll.mean(0)
    rot = enu_rotation(lon, lat) if enu else np.eye(3)
    m4 = np.eye(4)
    m4[:3, :3] = rot
    pos, tris, batch, uvs, n = [], [], [], [], 0
    for bi, (_, v, t) in enumerate(buildings):
        e, _ = to_ecef(v)
        # ecef = rtc + YupToZup @ R @ p  (3D Tiles: tile * RTC * Y-up->Z-up * node), so undo in reverse
        local = ((e - center) @ Z_UP_TO_Y_UP.T) @ rot
        pos.append(local)
        tris.append(t + n)
        batch.append(np.full(len(v), bi))
        uvs.append(np.column_stack([(v[:, 0] - v[:, 0].min()) / 10.0, (v[:, 2] - v[:, 2].min()) / 10.0]))
        n += len(v)
    mesh = {"positions": np.vstack(pos), "triangles": np.vstack(tris), "batch": np.concatenate(batch),
            "uv": np.vstack(uvs) if uv else None}
    parts = [mesh] if split is None else [dict(mesh, triangles=mesh["triangles"][:split]),
                                          dict(mesh, triangles=mesh["triangles"][split:], uv=None)]
    g = glb(parts, node_matrix=m4, feature_ext=feature_ext, image_png=png,
            cesium_rtc=center if cesium_rtc else None)
    return g, center, _region(ll)


def write_fixture(folder: str, tex_split=None) -> dict:
    """Write the fixture tileset; returns {'url', 'center', 'buildings': {id: (verts, tris)}, ...}."""
    os.makedirs(os.path.join(folder, "sub"), exist_ok=True)
    os.makedirs(os.path.join(folder, "add"), exist_ok=True)
    cx, cy = CENTER
    bl = {
        "BLDG_A": box(cx - 20, cy, 10, 8, 6),
        "BLDG_B": box(cx + 20, cy, 12, 9, 9),
        "BLDG_GLB": box(cx, cy + 40, 8, 8, 12),
        "BLDG_CMPT": box(cx, cy - 40, 9, 7, 5),
        "BLDG_TEX": box(cx + 60, cy + 60, 6, 6, 6),
        "BLDG_FAR_IN_TILE": box(cx + 600, cy, 6, 6, 6),    # same tile as A/B but outside a 100 m AOI
        "BLDG_ADD": box(cx - 60, cy + 60, 6, 6, 6),
    }
    attrs = {"BLDG_A": {"Gebaeudefunktion": "Wohnhaus", "GrundhÃ¶he NN": GROUND, "Adresse": "Musterweg 1"},
             "BLDG_B": {"Gebaeudefunktion": "Garage", "Grundhöhe NN": GROUND},
             "BLDG_FAR_IN_TILE": {"Gebaeudefunktion": "Schuppen"}}

    def bt(ids):
        return {"id": list(ids), "attributes": [attrs.get(i, {}) for i in ids], "classId": [26] * len(ids)}

    # external tileset with a box volume: A, B, FAR (one b3dm, RTC + ENU matrix)
    ids = ["BLDG_A", "BLDG_B", "BLDG_FAR_IN_TILE"]
    g, c, reg = _encode_tile([(i, *bl[i]) for i in ids])
    with open(os.path.join(folder, "sub", "ab.b3dm"), "wb") as fh:
        fh.write(b3dm(g, {"BATCH_LENGTH": 3, "RTC_CENTER": c.tolist()}, bt(ids)))
    centre_ecef = to_ecef(np.array([[cx, cy, GROUND]]))[0][0]
    half = 800.0
    sub = {"asset": {"version": "1.0"}, "geometricError": 0,
           "root": {"boundingVolume": {"box": [*centre_ecef.tolist(), half, 0, 0, 0, half, 0, 0, 0, half]},
                    "geometricError": 0, "refine": "REPLACE", "content": {"uri": "ab.b3dm"}}}
    with open(os.path.join(folder, "sub", "tileset.json"), "w") as fh:
        json.dump(sub, fh)

    # glb content (3D Tiles 1.1 style) with EXT_mesh_features ids, CESIUM_RTC
    g, _, reg_glb = _encode_tile([("BLDG_GLB", *bl["BLDG_GLB"])], rtc=False, feature_ext=True, cesium_rtc=True)
    with open(os.path.join(folder, "glbtile.glb"), "wb") as fh:
        fh.write(g)
    # cmpt holding one b3dm
    g, c, reg_cmpt = _encode_tile([("BLDG_CMPT", *bl["BLDG_CMPT"])], enu=False)
    with open(os.path.join(folder, "comp.cmpt"), "wb") as fh:
        fh.write(cmpt(b3dm(g, {"BATCH_LENGTH": 1, "RTC_CENTER": c.tolist()}, bt(["BLDG_CMPT"]))))
    # textured b3dm
    g, c, reg_tex = _encode_tile([("BLDG_TEX", *bl["BLDG_TEX"])], uv=True, png=png_rgb(), split=tex_split)
    with open(os.path.join(folder, "tex.b3dm"), "wb") as fh:
        fh.write(b3dm(g, {"BATCH_LENGTH": 1, "RTC_CENTER": c.tolist()}, bt(["BLDG_TEX"])))
    # ADD refinement: parent and child both hold BLDG_ADD (child is finer: one more vertex row)
    g, c, reg_add = _encode_tile([("BLDG_ADD", *bl["BLDG_ADD"])])
    for name in ("parent.b3dm", "child.b3dm"):
        with open(os.path.join(folder, "add", name), "wb") as fh:
            fh.write(b3dm(g, {"BATCH_LENGTH": 1, "RTC_CENTER": c.tolist()}, bt(["BLDG_ADD"])))
    with open(os.path.join(folder, "points.pnts"), "wb") as fh:
        fh.write(struct.pack("<4s6I", b"pnts", 1, 28, 0, 0, 0, 0))

    _, ll_all = to_ecef(np.vstack([v for v, _ in bl.values()]))
    root_region = _region(ll_all, pad=1e-4)
    far = [root_region[2] + 0.01, root_region[1], root_region[2] + 0.02, root_region[3], 0, 50]
    near = _region(to_ecef(np.array([[cx, cy, GROUND]]))[1], pad=2e-5)
    root = {
        "asset": {"version": "1.0", "tilesetVersion": "fixture-1"}, "geometricError": 100,
        "root": {"boundingVolume": {"region": root_region}, "geometricError": 50, "refine": "REPLACE",
                 "children": [
                     {"boundingVolume": {"region": root_region}, "geometricError": 0,
                      "content": {"uri": "sub/tileset.json"}},
                     {"boundingVolume": {"region": reg_glb}, "geometricError": 0, "content": {"uri": "glbtile.glb"}},
                     {"boundingVolume": {"region": reg_cmpt}, "geometricError": 0, "content": {"uri": "comp.cmpt"}},
                     {"boundingVolume": {"region": reg_tex}, "geometricError": 0, "content": {"uri": "tex.b3dm"}},
                     {"boundingVolume": {"region": near}, "geometricError": 0, "content": {"uri": "points.pnts"}},
                     {"boundingVolume": {"region": near}, "geometricError": 0,
                      "implicitTiling": {"subdivisionScheme": "QUADTREE", "subtreeLevels": 2,
                                         "availableLevels": 2, "subtrees": {"uri": "s/{level}.subtree"}},
                      "content": {"uri": "imp/{level}/{x}/{y}.glb"}},
                     {"boundingVolume": {"region": far}, "geometricError": 0, "content": {"uri": "missing.b3dm"}},
                     {"boundingVolume": {"region": reg_add}, "geometricError": 10, "refine": "ADD",
                      "content": {"uri": "add/parent.b3dm"},
                      "children": [{"boundingVolume": {"region": reg_add}, "geometricError": 0,
                                    "content": {"uri": "add/child.b3dm"}}]},
                 ]},
    }
    path = os.path.join(folder, "tileset.json")
    with open(path, "w") as fh:
        json.dump(root, fh)
    url = "file:///" + os.path.abspath(path).replace("\\", "/").lstrip("/")
    return {"url": url, "path": path, "center": CENTER, "buildings": bl,
            "inside_100m": {"BLDG_A", "BLDG_B", "BLDG_GLB", "BLDG_CMPT", "BLDG_TEX", "BLDG_ADD"}}


def source_kwargs() -> dict:
    """SourceConfig fields matching how the fixture was written (ETRS89 ECEF, heights as delivered)."""
    return dict(geocentric_crs="EPSG:4936", geographic_crs="EPSG:4937", height_mode="AS_DELIVERED",
                vertical_crs="EPSG:7837", default_scene_crs=CRS, id_property="id",
                attribution="synthetic test fixture")
