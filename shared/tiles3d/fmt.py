"""OGC 3D Tiles structure and content decoding (3DT-1). numpy only, no bpy, no pyproj.

What is read (anything else is reported as ``Unsupported`` with a code, never skipped silently):

- tilesets 1.0 / 1.1 with explicit tiling: external tilesets, ``transform`` chains, ``content`` and
  ``contents``, REPLACE / ADD refinement; bounding volumes ``region`` (exact test), ``box`` and
  ``sphere`` (conservative horizontal test)
- content b3dm (v1), glb (glTF 2.0 binary) and cmpt holding those
- glTF triangles (indexed or not), node matrices / TRS, ``CESIUM_RTC``; feature ids from
  ``_BATCHID`` / ``BATCHID`` (b3dm) or ``EXT_mesh_features`` vertex attributes
- optional texture data: ``TEXCOORD_n`` of the base-colour texture, embedded or relative images,
  ``EXT_texture_webp``, ``KHR_texture_transform``

Positions come out as float64 ECEF (EPSG:4978 axes; the source config says which datum).
"""
from __future__ import annotations

import base64
import json
import math
import posixpath
import struct
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

import numpy as np

from .net import Unsupported

# -------------------------------------------------------------------- errors / notes


@dataclass
class Notes:
    """Unsupported / skipped things of one load, grouped by code (shown to the user)."""
    items: dict = field(default_factory=dict)

    def add(self, code: str, where: str = "") -> None:
        bucket = self.items.setdefault(code, [])
        if where and len(bucket) < 20 and where not in bucket:
            bucket.append(where)
        self.items.setdefault(code + "#count", [0])[0] += 1

    def counts(self) -> dict:
        return {k[:-6]: v[0] for k, v in self.items.items() if k.endswith("#count")}

    def examples(self, code: str) -> list:
        return list(self.items.get(code, []))


# glTF extensions we either implement or that are harmless to ignore
GLTF_EXT_HANDLED = {"CESIUM_RTC", "KHR_texture_transform", "EXT_texture_webp", "EXT_mesh_features",
                    "EXT_structural_metadata", "KHR_materials_unlit"}
TILESET_EXT_HANDLED: set = set()

# ------------------------------------------------------------------ bounding volumes

WGS84_A = 6378137.0
WGS84_E2 = 6.69437999014e-3


def ecef_to_geodetic(p) -> tuple:
    """(lon, lat, h) in radians / metres of one ECEF point (Bowring, sub-mm near the surface)."""
    x, y, z = (float(v) for v in p)
    a, e2 = WGS84_A, WGS84_E2
    b = a * math.sqrt(1 - e2)
    ep2 = (a * a - b * b) / (b * b)
    r = math.hypot(x, y)
    if r < 1e-9:
        return 0.0, math.copysign(math.pi / 2, z), abs(z) - b
    th = math.atan2(a * z, b * r)
    lat = math.atan2(z + ep2 * b * math.sin(th) ** 3, r - e2 * a * math.cos(th) ** 3)
    n = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
    return math.atan2(y, x), lat, r / math.cos(lat) - n


@dataclass
class GeoRect:
    """Area of interest as a geographic rectangle (radians), the frame of ``region`` volumes."""
    west: float
    south: float
    east: float
    north: float

    def hits_region(self, region) -> bool:
        w, s, e, n = (float(v) for v in region[:4])
        if e < w:  # crosses the antimeridian
            return self.hits_region([w, s, math.pi, n]) or self.hits_region([-math.pi, s, e, n])
        return not (e < self.west or w > self.east or n < self.south or s > self.north)

    def hits_sphere(self, center_ecef, radius: float) -> bool:
        """Conservative: the sphere's centre, projected to the ground, lies within ``radius`` of the
        rectangle (heights ignored; a 3D Tiles volume always covers its content)."""
        lon, lat, _ = ecef_to_geodetic(center_ecef)
        cl = max(math.cos(lat), 1e-6)
        dlon = 0.0 if self.west <= lon <= self.east else min(abs(lon - self.west), abs(lon - self.east))
        dlat = 0.0 if self.south <= lat <= self.north else min(abs(lat - self.south), abs(lat - self.north))
        return math.hypot(dlon * WGS84_A * cl, dlat * WGS84_A) <= radius


def _mat4(values) -> np.ndarray:
    return np.array(values, float).reshape(4, 4, order="F")  # glTF / 3D Tiles: column-major


def volume_hits(bv: dict, tf: np.ndarray, aoi: GeoRect) -> bool:
    if "region" in bv:
        return aoi.hits_region(bv["region"])
    if "box" in bv:
        b = np.array(bv["box"], float)
        c = tf @ np.r_[b[:3], 1.0]
        axes = (tf[:3, :3] @ b[3:].reshape(3, 3).T).T
        return aoi.hits_sphere(c[:3], float(np.sqrt((axes ** 2).sum())))
    if "sphere" in bv:
        s = np.array(bv["sphere"], float)
        c = tf @ np.r_[s[:3], 1.0]
        scale = max(np.linalg.norm(tf[:3, :3], axis=0).max(), 1e-12)
        return aoi.hits_sphere(c[:3], float(s[3]) * scale)
    raise Unsupported("BOUNDING_VOLUME", ",".join(bv) or "empty")


# ------------------------------------------------------------------------ traversal


@dataclass
class SelectedContent:
    url: str
    transform: np.ndarray
    depth: int          # tree depth (external tilesets continue the count)
    geometric_error: float


def resolve(base_url: str, uri: str) -> str:
    """``uri`` relative to ``base_url`` (http(s) or file); query strings of the base are kept off."""
    if urlparse(uri).scheme:
        return uri
    return urljoin(base_url, uri)


def _content_uris(tile: dict) -> list:
    out = []
    for c in ([tile["content"]] if "content" in tile else []) + list(tile.get("contents") or []):
        u = c.get("uri") or c.get("url")
        if u:
            out.append(u)
    return out


def select_contents(root_json: dict, root_url: str, aoi: GeoRect, load_json, notes: Notes,
                    max_contents: int = 0, cancelled=lambda: False) -> tuple:
    """``(contents, stats)``: the finest-level content of every tile whose volume meets ``aoi``.

    ``load_json(url) -> dict`` fetches external tilesets. Editing wants full detail, so screen-space
    error is ignored: REPLACE keeps only the deepest content of a branch, ADD keeps every level.
    """
    stats = {"tiles_visited": 0, "tiles_intersecting": 0, "external_tilesets": 0}
    out: list = []
    req = set(root_json.get("extensionsRequired") or []) - TILESET_EXT_HANDLED
    if req:
        raise Unsupported("TILESET_EXTENSION_REQUIRED", ", ".join(sorted(req)))
    version = str((root_json.get("asset") or {}).get("version", ""))
    if version and version.split(".")[0] not in ("0", "1"):
        raise Unsupported("TILESET_VERSION", version)

    def walk(tile, base_url, refine, parent_tf, depth):
        if cancelled():
            return
        stats["tiles_visited"] += 1
        tf = parent_tf @ (_mat4(tile["transform"]) if "transform" in tile else np.eye(4))
        if "implicitTiling" in tile or "3DTILES_implicit_tiling" in (tile.get("extensions") or {}):
            notes.add("IMPLICIT_TILING", base_url)
            return
        try:
            if not volume_hits(tile.get("boundingVolume") or {}, tf, aoi):
                return
        except Unsupported as exc:
            notes.add(exc.code, exc.detail)
            return
        stats["tiles_intersecting"] += 1
        refine = str(tile.get("refine") or refine or "REPLACE").upper()
        kids = tile.get("children") or []
        for uri in _content_uris(tile):
            url = resolve(base_url, uri)
            if _is_tileset_uri(url):
                stats["external_tilesets"] += 1
                try:
                    sub = load_json(url)
                except Unsupported as exc:
                    notes.add(exc.code, url)
                    continue
                sub_req = set(sub.get("extensionsRequired") or []) - TILESET_EXT_HANDLED
                if sub_req:
                    notes.add("TILESET_EXTENSION_REQUIRED", f"{url}: {', '.join(sorted(sub_req))}")
                    continue
                walk(sub["root"], url, refine, tf, depth + 1)
            elif refine == "ADD" or not kids:
                out.append(SelectedContent(url, tf, depth, float(tile.get("geometricError") or 0.0)))
                if max_contents and len(out) > max_contents:
                    raise Unsupported("TOO_MANY_TILES", f"more than {max_contents} content tiles")
        for k in kids:
            walk(k, base_url, refine, tf, depth + 1)

    walk(root_json["root"], root_url, str(root_json["root"].get("refine") or "REPLACE"), np.eye(4), 0)
    return out, stats


def _is_tileset_uri(url: str) -> bool:
    return posixpath.splitext(urlparse(url).path)[1].lower() == ".json"


# --------------------------------------------------------------------------- content


@dataclass
class MaterialSpec:
    name: str
    base_color: tuple = (0.8, 0.8, 0.8, 1.0)
    image: bytes | None = None       # encoded image (png / jpeg / webp), only with textures
    image_ext: str = ""
    image_key: str = ""              # stable name for reuse (content url + image index)
    double_sided: bool = False


@dataclass
class Feature:
    key: str                         # source building / feature id (or a per-tile fallback)
    positions: np.ndarray            # (N, 3) float64 ECEF
    triangles: np.ndarray            # (M, 3) int64 into positions
    tri_material: np.ndarray         # (M,) int: index into Content.materials
    uvs: np.ndarray | None           # (N, 2) float64, only with textures; NaN: a part without UVs
    attributes: dict
    persistent_id: bool              # False: id made up from tile + feature index


def join_uvs(parts):
    """UVs of ``[(uvs or None, vertex count)]`` one below the other; NaN for a part without, None when none has any."""
    if all(uv is None for uv, _n in parts):
        return None
    return np.vstack([np.full((n, 2), np.nan) if uv is None else uv for uv, n in parts])


@dataclass
class Content:
    url: str
    features: list
    materials: list
    batch_length: int = 0
    triangles: int = 0


_COMP = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
_NCOMP = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}
_NORM = {5120: 127.0, 5121: 255.0, 5122: 32767.0, 5123: 65535.0}
Y_UP_TO_Z_UP = np.array([[1, 0, 0, 0], [0, 0, -1, 0], [0, 1, 0, 0], [0, 0, 0, 1]], float)


def sniff(data: bytes) -> str:
    head = data[:4]
    if head in (b"b3dm", b"glTF", b"cmpt", b"i3dm", b"pnts", b"vctr", b"geom"):
        return head.decode()
    if data[:1] in (b"{", b"[") or data[:3] == b"\xef\xbb\xbf":
        return "json"
    return "unknown"


def decode_content(data: bytes, url: str, *, with_textures: bool, id_property: str = "id",
                   fetch=None, notes: Notes | None = None) -> Content:
    """Decode one content file. ``fetch(url) -> bytes`` loads external images (textures only)."""
    notes = notes if notes is not None else Notes()
    kind = sniff(data)
    if kind == "b3dm":
        return _decode_b3dm(data, url, with_textures, id_property, fetch, notes)
    if kind == "glTF":
        return _decode_glb(data, url, None, None, with_textures, id_property, fetch, notes)
    if kind == "cmpt":
        return _decode_cmpt(data, url, with_textures, id_property, fetch, notes)
    if kind == "json":
        raise Unsupported("CONTENT_GLTF_JSON", "glTF JSON (.gltf) content; only binary glb is read")
    if kind in ("i3dm", "pnts", "vctr", "geom"):
        raise Unsupported(f"CONTENT_{kind.upper()}", url)
    raise Unsupported("CONTENT_UNKNOWN", url)


def _decode_cmpt(data, url, with_textures, id_property, fetch, notes) -> Content:
    magic, version, length, count = struct.unpack_from("<4sIII", data, 0)
    if version != 1:
        raise Unsupported("CMPT_VERSION", str(version))
    o, merged = 16, Content(url, [], [])
    for i in range(count):
        inner_len = struct.unpack_from("<I", data, o + 8)[0]
        inner = data[o:o + inner_len]
        o += inner_len
        try:
            c = decode_content(inner, f"{url}#{i}", with_textures=with_textures, id_property=id_property,
                               fetch=fetch, notes=notes)
        except Unsupported as exc:
            notes.add(exc.code, f"{url}#{i}")
            continue
        base = len(merged.materials)
        for f in c.features:
            f.tri_material = f.tri_material + base
        merged.features += c.features
        merged.materials += c.materials
        merged.batch_length += c.batch_length
        merged.triangles += c.triangles
    return merged


def _decode_b3dm(data, url, with_textures, id_property, fetch, notes) -> Content:
    magic, version, length, ftj, ftb, btj, btb = struct.unpack_from("<4s6I", data, 0)
    if version != 1:
        raise Unsupported("B3DM_VERSION", str(version))
    if ftj >= 570425344 or btj >= 570425344:  # legacy 20/24-byte headers (pre-1.0)
        raise Unsupported("B3DM_LEGACY_HEADER", url)
    o = 28
    ft = json.loads(data[o:o + ftj] or b"{}")
    o += ftj + ftb
    bt_json = json.loads(data[o:o + btj]) if btj else {}
    bt_bin = data[o + btj:o + btj + btb]
    o += btj + btb
    if isinstance(ft.get("RTC_CENTER"), dict):
        raise Unsupported("RTC_CENTER_BINARY", url)
    batch_length = int(ft.get("BATCH_LENGTH") or 0)
    table = _batch_table(bt_json, bt_bin, batch_length, notes, url)
    rtc = ft.get("RTC_CENTER")
    return _decode_glb(data[o:length], url, rtc, table, with_textures, id_property, fetch, notes,
                       batch_length=batch_length)


def _batch_table(js: dict, binary: bytes, n: int, notes: Notes, url: str) -> dict:
    """``{property: [value per batch id]}``; binary numeric properties decoded, the rest noted."""
    out = {}
    for k, v in js.items():
        if k == "extensions" or k == "extras":
            continue
        if isinstance(v, list):
            out[k] = v
        elif isinstance(v, dict) and "byteOffset" in v:
            ct, typ = v.get("componentType"), v.get("type")
            dt = {"BYTE": np.int8, "UNSIGNED_BYTE": np.uint8, "SHORT": np.int16, "UNSIGNED_SHORT": np.uint16,
                  "INT": np.int32, "UNSIGNED_INT": np.uint32, "FLOAT": np.float32, "DOUBLE": np.float64}.get(ct)
            nc = _NCOMP.get(typ)
            if dt is None or nc is None:
                notes.add("BATCH_TABLE_BINARY_PROPERTY", f"{url}: {k}")
                continue
            arr = np.frombuffer(binary, dt, n * nc, int(v["byteOffset"])).reshape(n, nc)
            out[k] = [a[0].item() if nc == 1 else a.tolist() for a in arr]
        elif "3DTILES_batch_table_hierarchy" == k:
            notes.add("BATCH_TABLE_HIERARCHY", url)
    return out


_META_SCALAR = {"INT8": np.int8, "UINT8": np.uint8, "INT16": np.int16, "UINT16": np.uint16, "INT32": np.int32,
                "UINT32": np.uint32, "INT64": np.int64, "UINT64": np.uint64, "FLOAT32": np.float32,
                "FLOAT64": np.float64}


def _property_table(js, binc, index: int, notes: Notes, url: str) -> dict | None:
    """EXT_structural_metadata property table ``index`` as ``{property: [value per feature id]}``:
    STRING, SCALAR and ENUM columns; arrays, vectors, booleans and offset/scale columns are noted and left out.
    None when the table cannot be read (external schema, missing table)."""
    meta = (js.get("extensions") or {}).get("EXT_structural_metadata") or {}
    tables, schema = meta.get("propertyTables") or [], meta.get("schema")
    if not isinstance(schema, dict) or not 0 <= index < len(tables):
        notes.add("FEATURE_METADATA_NOT_READ", f"{url}: {'external schema' if meta.get('schemaUri') else 'no table'}")
        return None
    t = tables[index]
    n = int(t.get("count") or 0)
    cls = ((schema.get("classes") or {}).get(t.get("class")) or {}).get("properties") or {}

    def view(i):
        bv = js["bufferViews"][i]
        o = bv.get("byteOffset", 0)
        return binc[o:o + bv["byteLength"]]

    out = {}
    for name, col in (t.get("properties") or {}).items():
        spec = cls.get(name) or {}
        typ = spec.get("type")
        if spec.get("array") or any(k in col for k in ("arrayOffsets", "offset", "scale")) or spec.get("normalized"):
            notes.add("METADATA_PROPERTY_NOT_READ", f"{url}: {name}")
            continue
        try:
            if typ == "STRING":
                ot = _META_SCALAR[col.get("stringOffsetType", "UINT32")]
                offs = np.frombuffer(view(col["stringOffsets"]), ot, n + 1)
                raw = view(col["values"])
                out[name] = [raw[int(offs[i]):int(offs[i + 1])].decode("utf-8", "replace") for i in range(n)]
            elif typ == "SCALAR":
                out[name] = np.frombuffer(view(col["values"]), _META_SCALAR[spec["componentType"]], n).tolist()
            elif typ == "ENUM":
                enum = (schema.get("enums") or {}).get(spec.get("enumType")) or {}
                names = {v["value"]: v["name"] for v in enum.get("values") or []}
                vals = np.frombuffer(view(col["values"]), _META_SCALAR[enum.get("valueType", "UINT16")], n)
                out[name] = [names.get(int(v), int(v)) for v in vals]
            else:
                notes.add("METADATA_PROPERTY_NOT_READ", f"{url}: {name} ({typ})")
        except (KeyError, ValueError, IndexError):
            notes.add("METADATA_PROPERTY_NOT_READ", f"{url}: {name} (unreadable)")
    return out


def _parse_glb(g: bytes) -> tuple:
    magic, version, length = struct.unpack_from("<4sII", g, 0)
    if magic != b"glTF" or version != 2:
        raise Unsupported("GLTF_VERSION", str(version))
    o, js, binc = 12, None, b""
    while o + 8 <= length:
        cl, ct = struct.unpack_from("<II", g, o)
        o += 8
        if ct == 0x4E4F534A:
            js = json.loads(g[o:o + cl])
        elif ct == 0x004E4942:
            binc = g[o:o + cl]
        o += cl
    if js is None:
        raise Unsupported("GLTF_NO_JSON")
    return js, binc


def _accessor(js, binc, i, *, allow_normalized=False) -> np.ndarray:
    a = js["accessors"][i]
    if "sparse" in a:
        raise Unsupported("GLTF_SPARSE_ACCESSOR")
    ct, nc = a["componentType"], _NCOMP[a["type"]]
    dt = np.dtype(_COMP[ct])
    if "bufferView" not in a:
        return np.zeros((a["count"], nc), dt)
    bv = js["bufferViews"][a["bufferView"]]
    if bv.get("buffer", 0) != 0:
        raise Unsupported("GLTF_EXTERNAL_BUFFER")
    stride = bv.get("byteStride") or dt.itemsize * nc
    off = bv.get("byteOffset", 0) + a.get("byteOffset", 0)
    arr = np.ndarray((a["count"], nc), dt, binc, off, (stride, dt.itemsize)).copy()
    if a.get("normalized"):
        if not allow_normalized:
            raise Unsupported("GLTF_NORMALIZED_ATTRIBUTE")
        return arr.astype(float) / _NORM[ct]
    return arr


def _node_matrix(nd) -> np.ndarray:
    if "matrix" in nd:
        return _mat4(nd["matrix"])
    t = nd.get("translation", [0, 0, 0])
    x, y, z, w = nd.get("rotation", [0, 0, 0, 1])
    s = nd.get("scale", [1, 1, 1])
    r = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                  [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                  [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
    m = np.eye(4)
    m[:3, :3] = r * np.asarray(s, float)
    m[:3, 3] = t
    return m


def _materials(js, binc, url, with_textures, fetch, notes) -> list:
    out = []
    for mi, m in enumerate(js.get("materials") or [{}]):
        pbr = m.get("pbrMetallicRoughness") or {}
        spec = MaterialSpec(name=str(m.get("name") or f"M_{mi}"),
                            base_color=tuple(float(v) for v in pbr.get("baseColorFactor", (0.8, 0.8, 0.8, 1.0))),
                            double_sided=bool(m.get("doubleSided")))
        tex = pbr.get("baseColorTexture")
        if with_textures and tex is not None:
            try:
                spec.image, spec.image_ext, idx = _image_of_texture(js, binc, tex["index"], url, fetch)
                spec.image_key = f"{url}#img{idx}"
            except Unsupported as exc:
                notes.add(exc.code, url)
        out.append(spec)
    return out


def _image_of_texture(js, binc, ti, url, fetch) -> tuple:
    t = (js.get("textures") or [])[ti]
    ext = t.get("extensions") or {}
    src = t.get("source")
    if src is None and "EXT_texture_webp" in ext:
        src = ext["EXT_texture_webp"]["source"]
    if src is None:
        if "KHR_texture_basisu" in ext:
            raise Unsupported("TEXTURE_KTX2")
        raise Unsupported("TEXTURE_NO_SOURCE")
    img = js["images"][src]
    mime = img.get("mimeType", "")
    if "bufferView" in img:
        bv = js["bufferViews"][img["bufferView"]]
        o = bv.get("byteOffset", 0)
        data = binc[o:o + bv["byteLength"]]
    elif str(img.get("uri", "")).startswith("data:"):
        head, _, b64 = img["uri"].partition(",")
        mime = mime or head[5:].split(";")[0]
        data = base64.b64decode(b64)
    elif img.get("uri"):
        if fetch is None:
            raise Unsupported("TEXTURE_EXTERNAL_NO_FETCH")
        iu = resolve(url, img["uri"])
        data = fetch(iu)
        mime = mime or {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
                        "webp": "image/webp"}.get(posixpath.splitext(urlparse(iu).path)[1][1:].lower(), "")
    else:
        raise Unsupported("TEXTURE_NO_SOURCE")
    ext_name = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}.get(mime)
    if ext_name is None:
        raise Unsupported("TEXTURE_FORMAT", mime or "unknown")
    return bytes(data), ext_name, src


def _uv_transform(uv: np.ndarray, info: dict) -> np.ndarray:
    tt = (info.get("extensions") or {}).get("KHR_texture_transform")
    if not tt:
        return uv
    sx, sy = tt.get("scale", [1, 1])
    ox, oy = tt.get("offset", [0, 0])
    r = float(tt.get("rotation", 0.0))
    c, s = math.cos(r), math.sin(r)
    u, v = uv[:, 0] * sx, uv[:, 1] * sy
    return np.column_stack([c * u + s * v + ox, -s * u + c * v + oy])


def _decode_glb(glb, url, rtc, table, with_textures, id_property, fetch, notes, batch_length=0) -> Content:
    js, binc = _parse_glb(glb)
    req = set(js.get("extensionsRequired") or []) - GLTF_EXT_HANDLED
    if req:
        raise Unsupported("GLTF_EXTENSION_REQUIRED", ", ".join(sorted(req)))
    for e in set(js.get("extensionsUsed") or []) - GLTF_EXT_HANDLED - req:
        notes.add("GLTF_EXTENSION_IGNORED", e)
    if rtc is None:
        rtc = ((js.get("extensions") or {}).get("CESIUM_RTC") or {}).get("center")
    base = np.eye(4)
    if rtc is not None:
        base[:3, 3] = rtc
    base = base @ Y_UP_TO_Z_UP
    materials = _materials(js, binc, url, with_textures, fetch, notes)
    features: dict = {}
    stem = posixpath.basename(urlparse(url).path) or url
    tri_total = 0
    meta_tables: dict = {}

    def property_table(index: int):
        if index not in meta_tables:
            meta_tables[index] = _property_table(js, binc, index, notes, url)
        return meta_tables[index]

    # ``tbl``: the primitive's EXT_structural_metadata table, else the b3dm batch table
    def feature_key(fid: int, tbl=None) -> tuple:
        tbl = table if tbl is None else tbl
        ids = (tbl or {}).get(id_property) or (tbl or {}).get("id")
        if ids is not None and 0 <= fid < len(ids) and ids[fid] not in (None, ""):
            return str(ids[fid]), True
        return f"{stem}#{fid}", False

    def attributes(fid: int, tbl=None) -> dict:
        tbl = table if tbl is None else tbl
        out = {}
        attrs_list = (tbl or {}).get("attributes")
        if attrs_list is not None and 0 <= fid < len(attrs_list) and isinstance(attrs_list[fid], dict):
            out.update(attrs_list[fid])
        for k, col in (tbl or {}).items():
            if k in ("attributes", id_property) or not isinstance(col, list) or not (0 <= fid < len(col)):
                continue
            out[k] = col[fid]
        return out

    def visit(ni, parent):
        nonlocal tri_total
        nd = js["nodes"][ni]
        m = parent @ _node_matrix(nd)
        if "mesh" in nd:
            for prim in js["meshes"][nd["mesh"]]["primitives"]:
                tri_total += _primitive(js, binc, prim, m, materials, features, feature_key, attributes,
                                        with_textures, url, notes, property_table)
        for c in nd.get("children", []):
            visit(c, m)

    scene_nodes = (js.get("scenes") or [{"nodes": list(range(len(js.get("nodes") or [])))}])[js.get("scene", 0)]
    for root in scene_nodes.get("nodes", []):
        visit(root, base)
    feats = [Feature(k, np.vstack(v["p"]), np.vstack(v["t"]), np.concatenate(v["m"]),
                     join_uvs([(uv, len(p)) for uv, p in zip(v["uv"], v["p"])]),
                     v["attrs"], v["persistent"]) for k, v in features.items()]
    return Content(url, feats, materials, batch_length or len(features), tri_total)


def _primitive(js, binc, prim, m, materials, features, feature_key, attributes, with_textures, url, notes,
               property_table=lambda _i: None) -> int:
    mode = prim.get("mode", 4)
    if mode != 4:
        notes.add("GLTF_PRIMITIVE_MODE", f"{url}: mode {mode}")
        return 0
    if "extensions" in prim and "KHR_draco_mesh_compression" in prim["extensions"]:
        raise Unsupported("GLTF_EXTENSION_REQUIRED", "KHR_draco_mesh_compression")
    attrs = prim["attributes"]
    pos = _accessor(js, binc, attrs["POSITION"]).astype(float)
    n = len(pos)
    idx = (_accessor(js, binc, prim["indices"])[:, 0].astype(np.int64) if "indices" in prim
           else np.arange(n, dtype=np.int64)).reshape(-1, 3)
    fid, tbl = None, None
    for name in ("_BATCHID", "BATCHID"):
        if name in attrs:
            fid = _accessor(js, binc, attrs[name], allow_normalized=True)[:, 0].astype(np.int64)
            break
    if fid is None and "EXT_mesh_features" in (prim.get("extensions") or {}):
        fids = prim["extensions"]["EXT_mesh_features"].get("featureIds") or []
        f_id = next((f for f in fids if f.get("attribute") is not None), None)
        if f_id is not None and f"_FEATURE_ID_{f_id['attribute']}" in attrs:
            fid = _accessor(js, binc, attrs[f"_FEATURE_ID_{f_id['attribute']}"],
                            allow_normalized=True)[:, 0].astype(np.int64)
            if f_id.get("propertyTable") is not None:   # EXT_structural_metadata (basemap.de, pg2b3dm 2)
                tbl = property_table(int(f_id["propertyTable"]))
            else:
                notes.add("FEATURE_METADATA_NOT_READ", url)  # ids without a property table
    if fid is None:
        fid = np.zeros(n, np.int64)
        notes.add("NO_FEATURE_IDS", url)
    uv = None
    mi = prim.get("material", 0) if materials else 0
    if with_textures and materials and mi < len(materials) and materials[mi].image is not None:
        info = ((js["materials"][mi].get("pbrMetallicRoughness") or {}).get("baseColorTexture") or {})
        key = f"TEXCOORD_{int(info.get('texCoord', 0))}"
        if key in attrs:
            uv = _uv_transform(_accessor(js, binc, attrs[key], allow_normalized=True).astype(float), info)
        else:
            notes.add("TEXTURE_WITHOUT_UV", url)
    world = (np.c_[pos, np.ones(n)] @ m.T)[:, :3]
    tri_fid = fid[idx]
    mixed = (tri_fid != tri_fid[:, :1]).any(axis=1)
    if mixed.any():
        notes.add("TRIANGLE_SPANS_FEATURES", f"{url}: {int(mixed.sum())}")
    for f in np.unique(tri_fid[:, 0]):
        t = idx[tri_fid[:, 0] == f]
        used, inv = np.unique(t, return_inverse=True)
        key, persistent = feature_key(int(f), tbl)
        attrs_f = attributes(int(f), tbl)
        rec = features.get(key)
        if rec is None:
            rec = features[key] = {"p": [], "t": [], "m": [], "uv": [], "n": 0, "attrs": attrs_f,
                                   "persistent": persistent}
        else:   # several feature rows of one building (basemap.de: roof row + wall row): keep every value
            for k, v in attrs_f.items():
                old = rec["attrs"].get(k)
                if old != v and str(v) not in str(old).split(", "):
                    rec["attrs"][k] = v if old is None else f"{old}, {v}"
        rec["t"].append(inv.reshape(-1, 3) + rec["n"])
        rec["p"].append(world[used])
        rec["m"].append(np.full(len(t), mi, np.int32))
        rec["uv"].append(uv[used] if uv is not None else None)
        rec["n"] += len(used)
    return len(idx)
