# Blender Plugin: City Modeler
# Year: 2026
# ops/tiles3d.py
"""Remote OGC 3D Tiles as a source of context buildings (3DT-1).

Load: an area around the selection, the 3D cursor or a lon/lat point (buffer 100 m by default) ->
background job (``shared.tiles3d.pipeline``: tiles, download, decode, ECEF -> scene CRS) -> one
plain mesh object per source building, built in main-thread steps.

The meshes stay plain Blender objects (no ``gml_id``, no ``cgml3_feature``), so the CityGML /
CityJSON writers skip them (B79), until the user runs Make City Object (``prepare_adoption``).
Each object keeps its source id (``tiles3d_source_id``) and an internal UUID (``tiles3d_uuid``).

Credentials: ``citydb.credentials`` (session, OS keychain on request), per endpoint origin; never in
a property, the .blend, a log or a report.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
import uuid

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, StringProperty
from bpy.types import Operator, PropertyGroup

from ..citydb import credentials
from ..common import background_job
from ..common.unified_builder import next_uid, remove_since
from ..shared import georef as gr
from ..shared.tiles3d import geo
from ..shared.tiles3d import net

SOURCE_ID = "tiles3d_source_id"
UUID_PROP = "tiles3d_uuid"
SOURCE_KEY = "tiles3d_source"
URL_PROP = "tiles3d_url"
ADOPTION_PROP = "tiles3d_adoption"
CHECK_PROP = "tiles3d_geometry_check"
ASKED_PROP = "tiles3d_textures_asked"   # the Textures setting of the load; tiles3d_textures: whether any came
LOADED_PROP = "tiles3d_loaded"          # ``_loaded_state`` after the load: differs once the user edited it
ATTR_PREFIX = "tiles3d:"
PROVENANCE = {"source_3dtiles_id": SOURCE_ID, "source_3dtiles_url": URL_PROP,
              "source_3dtiles_attribution": "tiles3d_attribution"}   # written with an adopted building
SOURCE_KIND_VALUE = "3dtiles"
LAST_LOAD_KEY = "cgml3_tiles3d_last"
STEP_INTERVAL_S = 0.02
BUILDINGS_PER_STEP = 8

_HEIGHT_ITEMS = [
    (geo.HEIGHT_AS_DELIVERED, "As delivered",
     "Heights are already in the vertical datum below (some producers, e.g. Hamburg, write them into "
     "the ellipsoidal slot)"),
    (geo.HEIGHT_ELLIPSOIDAL, "Ellipsoidal (keep)", "Keep ellipsoidal heights as Z (no vertical datum)"),
    (geo.HEIGHT_TO_VERTICAL, "Ellipsoidal to vertical datum",
     "Convert ellipsoidal heights with a PROJ geoid grid into the vertical CRS below"),
]


# coplanar triangles merge up to this dihedral angle: measured on Hamburg LoD3 (12 buildings), 0.1° halves the
# faces with no new finding, 0.5° already makes non-planar polygons (> 1 cm)
PLANAR_ANGLE_DEG = 0.1


def _source_items():
    """Presets sorted by country and place ('Germany › Hamburg — ...'), then Custom. Fixed numbers from
    catalog.json: a .blend stores the number, so a new preset must not shift the old ones."""
    presets = sorted(geo.PRESETS.values(), key=lambda c: c.label.lower())
    return ([(c.key, c.label, f"{c.lod} {'textured' if c.textured else 'untextured'} · {c.url}", c.number)
             for c in presets]
            + [("CUSTOM", "Custom endpoint", "Any 3D Tiles tileset.json URL", geo.CUSTOM_NUMBER)])


_SOURCE_ITEMS = _source_items()


def _source_changed(self, context):
    cfg = geo.PRESETS.get(self.source)
    if cfg is not None:   # a preset brings its own URL, texture default and a point with buildings
        self.url, self.with_textures = cfg.url, cfg.textured
        if cfg.lon is not None and cfg.lat is not None:
            self.lon, self.lat = cfg.lon, cfg.lat


def _area_mode(self, stored, _is_set):
    """The one "Where" rule: without a scene CRS only a Lon / Lat point says where to load."""
    return stored if scene_georef(bpy.context)[0] else 2   # 2 = 'COORDINATE'


class CGML3_Tiles3DProps(PropertyGroup):
    """Scene settings of the 3D Tiles source. No secret is ever stored here."""
    source: EnumProperty(name="Source", items=_SOURCE_ITEMS, default=geo.DEFAULT_PRESET, update=_source_changed)
    url: StringProperty(name="Tileset URL", default=geo.PRESETS[geo.DEFAULT_PRESET].url,
                        description="URL of the root tileset.json (https://, http:// or file://)")
    custom_name: StringProperty(name="Name", default="")
    geocentric_crs: StringProperty(name="ECEF CRS", default="EPSG:4978",
                                   description="How the tiles' earth-centred coordinates are meant "
                                               "(EPSG:4978 WGS 84; EPSG:4936 ETRS89)")
    geographic_crs: StringProperty(name="Geographic CRS", default="EPSG:4979",
                                   description="3D geographic CRS of the same datum (EPSG:4979 / EPSG:4937)")
    height_mode: EnumProperty(name="Heights", items=_HEIGHT_ITEMS, default=geo.HEIGHT_ELLIPSOIDAL)
    vertical_crs: StringProperty(name="Vertical CRS", default="", description="e.g. EPSG:7837 (DHHN2016)")
    default_scene_crs: StringProperty(name="Scene CRS", default="",
                                      description="Projected CRS for a scene that has none yet, e.g. EPSG:25832")
    id_property: StringProperty(name="ID property", default="id",
                                description="Batch-table property that holds the building id")
    attribution: StringProperty(name="Attribution", default="")

    aoi_mode: EnumProperty(name="Where", items=[
        ('SELECTION', "Selection", "Around the selected objects (the scene needs a CRS)", 0),
        ('CURSOR', "3D Cursor", "Around the 3D cursor (the scene needs a CRS)", 1),
        ('COORDINATE', "Lon / Lat", "Around a WGS 84 point (works in an empty scene)", 2),
    ], default='SELECTION', get_transform=_area_mode)
    place: StringProperty(name="Place", default="",
                          description="A place name or address; Find sets Lon / Lat (OpenStreetMap Nominatim)")
    lon: FloatProperty(name="Lon", default=9.9937, min=-180, max=180, precision=6)
    lat: FloatProperty(name="Lat", default=53.5511, min=-90, max=90, precision=6)
    buffer_m: FloatProperty(name="Buffer", default=geo.DEFAULT_BUFFER_M, min=0.0, max=geo.MAX_BUFFER_M,
                            subtype='DISTANCE', description="Distance around the area; buildings touching "
                                                            "the buffered area are loaded whole (never clipped)")
    with_textures: BoolProperty(name="Textures", default=False,
                                description="Also load UVs and images (only for textured tilesets)")
    check_geometry: BoolProperty(name="Check geometry", default=True,
                                 description="Run the add-on's geometry checks on each loaded building")
    weld: BoolProperty(name="Weld vertices", default=False,
                       description="Merge coincident vertices (1 mm); off keeps the source triangles as they are")
    planar: BoolProperty(name="Merge coplanar triangles", default=False,
                         description="Dissolve triangles of one plane into polygons (0.1 degree); implies Weld")
    max_tiles: IntProperty(name="Max tiles", default=40, min=1, max=500,
                           description="Stop before downloading more content tiles than this")

    auth_kind: EnumProperty(name="Authentication", items=[
        (net.AUTH_NONE, "None", "Public endpoint"),
        (net.AUTH_BASIC, "Basic", "User name and password"),
        (net.AUTH_BEARER, "Bearer token", "Authorization: Bearer <token>"),
        (net.AUTH_HEADERS, "Custom header", "A header such as X-API-Key"),
    ], default=net.AUTH_NONE)
    auth_header_name: StringProperty(name="Header", default="X-API-Key")

    adopt_identity: EnumProperty(name="Identity", items=[
        ('SAME', "Same real-world building", "Keep the source building ID as gml:id (e.g. to update it in 3DCityDB)"),
        ('NEW', "New independent feature", "Generate a new gml:id; the source ID stays only as a reference"),
    ], default='SAME')


def props(context):
    return context.scene.cgml3_tiles3d


# ----------------------------------------------------------------------- configuration

def source_config(p) -> geo.SourceConfig:
    if p.source in geo.PRESETS:
        cfg = geo.PRESETS[p.source]
        return geo.with_url(cfg, p.url) if p.url.strip() and p.url.strip() != cfg.url else cfg
    return geo.custom_source(p.url, name=p.custom_name, geocentric_crs=p.geocentric_crs.strip(),
                             geographic_crs=p.geographic_crs.strip(), height_mode=p.height_mode,
                             vertical_crs=p.vertical_crs.strip(), default_scene_crs=p.default_scene_crs.strip(),
                             id_property=p.id_property.strip() or "id", attribution=p.attribution)


_SECRET_QUERY_KEYS = {"key", "apikey", "api_key", "token", "access_token", "auth", "password", "secret",
                      "signature", "sig", "session"}


def _check_url(url: str) -> None:
    """The URL is kept in the scene (.blend): it must not carry credentials."""
    from urllib.parse import parse_qsl, urlparse
    u = urlparse(url)
    if u.username or u.password:
        raise ValueError("put credentials in Authentication, not in the URL")
    if any(k.lower().replace("-", "_") in _SECRET_QUERY_KEYS for k, _ in parse_qsl(u.query)):
        raise ValueError("the URL carries a key or token as a query parameter: use Authentication > "
                         "Custom header or Bearer instead (the URL is saved in the .blend)")


def strip_queries(text: str) -> str:
    """Report / log text without URL query strings (child URIs may carry session tokens)."""
    import re
    return re.sub(r"(\w+://[^\s?#,;()]+)\?[^\s,;()]*", r"\1", str(text))


def plain_url(url: str) -> str:
    """URL without query or fragment: what may be kept on objects and in reports."""
    from urllib.parse import urlparse, urlunparse
    u = urlparse(url)
    return urlunparse((u.scheme, u.netloc, u.path, "", "", ""))


def credential_key(p) -> str:
    return net.credential_key(source_config(p).url, p.auth_kind, p.auth_header_name)


def current_auth(p) -> net.Auth | None:
    """The stored credentials for the endpoint, or None (also for 'None')."""
    if p.auth_kind == net.AUTH_NONE:
        return None
    secret, _ = credentials.lookup(credential_key(p))
    if not secret:
        return None
    try:
        return net.Auth.from_secret(p.auth_kind, secret)
    except (ValueError, TypeError):
        return None


_state_cache: dict = {}


def credential_state(p) -> str | None:
    """Where the endpoint's credentials are (session / keychain / None); cached for the panel's redraws."""
    if p.auth_kind == net.AUTH_NONE:
        return None
    key = credential_key(p)
    if key not in _state_cache:
        _state_cache[key] = credentials.has_password(key)
    return _state_cache[key]


class CGML3_OT_Tiles3DSearchSource(Operator):
    """Find a 3D Tiles source by country, city or LoD ("germany", "zurich", "lod2")"""
    bl_idname = "cgml3.tiles3d_search_source"
    bl_label = "Search 3D Tiles Sources"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}
    bl_property = "source"

    source: EnumProperty(name="Source", items=_SOURCE_ITEMS)

    def invoke(self, context, event):
        context.window_manager.invoke_search_popup(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        props(context).source = self.source   # the update brings URL, textures and the Lon/Lat point
        return {'FINISHED'}


class CGML3_OT_FindPlace(Operator):
    """Find the place name with OpenStreetMap (Nominatim) and set Lon / Lat to it"""
    bl_idname = "cgml3.find_place"
    bl_label = "Find Place"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    def execute(self, context):
        from ..shared import geocode
        p = props(context)
        try:
            lon, lat, name = geocode.search(p.place)
        except ValueError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        p.lon, p.lat, p.aoi_mode = lon, lat, 'COORDINATE'
        self.report({'INFO'}, f"{name}: {lat:.6f}, {lon:.6f} ({geocode.ATTRIBUTION})")
        return {'FINISHED'}


# ------------------------------------------------------------------------ credentials ops

class CGML3_OT_Tiles3DSetCredentials(Operator):
    bl_idname = "cgml3.tiles3d_set_credentials"
    bl_label = "3D Tiles Credentials"
    bl_description = ("Enter the credentials for this endpoint. They are sent only to its own host over HTTPS "
                      "and never saved in the .blend file")

    username: StringProperty(name="User", options={'SKIP_SAVE', 'HIDDEN'})
    password: StringProperty(name="Password", subtype='PASSWORD', options={'SKIP_SAVE', 'HIDDEN'})
    token: StringProperty(name="Token", subtype='PASSWORD', options={'SKIP_SAVE', 'HIDDEN'})
    header_value: StringProperty(name="Value", subtype='PASSWORD', options={'SKIP_SAVE', 'HIDDEN'})
    remember: BoolProperty(name="Remember in system keychain", default=False, options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return props(context).auth_kind != net.AUTH_NONE

    def invoke(self, context, event):
        self.username = self.password = self.token = self.header_value = ""
        self.remember = credential_state(props(context)) == credentials.SOURCE_KEYCHAIN
        return context.window_manager.invoke_props_dialog(self, width=380)

    def draw(self, context):
        p = props(context)
        layout = self.layout
        layout.label(text=net.origin(source_config(p).url) or "local files", icon='URL')
        if p.auth_kind == net.AUTH_BASIC:
            layout.prop(self, "username")
            layout.prop(self, "password")
        elif p.auth_kind == net.AUTH_BEARER:
            layout.prop(self, "token")
        else:
            layout.label(text=f"Header: {p.auth_header_name}")
            layout.prop(self, "header_value")
        usable, backend = credentials.keychain_status()
        row = layout.row()
        row.enabled = usable
        row.prop(self, "remember")
        if not usable:
            layout.label(text=f"Keychain unavailable ({backend}) - kept for this session", icon='INFO')

    def execute(self, context):
        p = props(context)
        auth = net.Auth(p.auth_kind, username=self.username, password=self.password, token=self.token,
                        headers={p.auth_header_name.strip(): self.header_value} if p.auth_kind == net.AUTH_HEADERS else {})
        self.username = self.password = self.token = self.header_value = ""
        try:
            auth.validate()
        except ValueError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        where = credentials.store(credential_key(p), auth.to_secret(), remember=self.remember)
        _state_cache.clear()
        self.report({'INFO'}, "Credentials stored in the system keychain" if where == credentials.SOURCE_KEYCHAIN
                    else "Credentials kept for this session")
        return {'FINISHED'}


class CGML3_OT_Tiles3DForgetCredentials(Operator):
    bl_idname = "cgml3.tiles3d_forget_credentials"
    bl_label = "Forget Credentials"
    bl_description = "Remove this endpoint's credentials from the session and the system keychain"

    @classmethod
    def poll(cls, context):
        return props(context).auth_kind != net.AUTH_NONE

    def execute(self, context):
        credentials.forget(credential_key(props(context)))
        _state_cache.clear()
        self.report({'INFO'}, "Credentials forgotten")
        return {'FINISHED'}


# ------------------------------------------------------------------------------- area

def scene_georef(context):
    """``(crs, origin)`` of the scene when it is georeferenced and in use, else ``(None, None)``."""
    w = gr.world()
    if w is None or not gr.georef_in_use(w) or gr.X_ORIGIN not in w or gr.Y_ORIGIN not in w:
        return None, None
    crs = gr.epsg(w.get(gr.CRS))
    if crs == "Unknown CRS":
        return None, None
    return crs, (float(w[gr.X_ORIGIN]), float(w[gr.Y_ORIGIN]), float(w.get(gr.Z_ORIGIN, 0.0)))


def area_of_interest(context, p, scene_crs, origin) -> tuple:
    """Unbuffered ``(xmin, ymin, xmax, ymax)`` in the scene CRS. Raises ``ValueError``."""
    if p.aoi_mode == 'COORDINATE':
        from pyproj import Transformer
        x, y = Transformer.from_crs("EPSG:4326", scene_crs.split("+")[0], always_xy=True).transform(p.lon, p.lat)
        return x, y, x, y
    ox, oy, _ = origin
    if p.aoi_mode == 'CURSOR':
        c = context.scene.cursor.location
        return c.x + ox, c.y + oy, c.x + ox, c.y + oy
    pts = []
    for o in context.selected_objects:
        if o.type in ('MESH', 'CURVE', 'EMPTY'):
            pts += [o.matrix_world @ v for v in _corners(o)]
    if not pts:
        raise ValueError("select a building (or use the 3D cursor / a lon/lat point)")
    xs, ys = [v.x for v in pts], [v.y for v in pts]
    return min(xs) + ox, min(ys) + oy, max(xs) + ox, max(ys) + oy


def _corners(o):
    from mathutils import Vector
    return [Vector(c) for c in o.bound_box] if o.type != 'EMPTY' else [Vector((0, 0, 0))]


def existing_source_ids(scene) -> frozenset:
    """Ids not to load again: buildings of any 3D Tiles source, and CityGML features by gml_id."""
    ids = set()
    for o in scene.objects:
        if o.get(SOURCE_ID):
            ids.add(str(o[SOURCE_ID]))
        if o.get("cgml3_feature") and o.get("gml_id"):
            ids.add(str(o["gml_id"]))
    return frozenset(ids)


def _loaded_state(obj) -> str:
    """Hash of what a load made and a user can edit: mesh, UVs, materials, transform, attributes."""
    import numpy as np
    me, h = obj.data, hashlib.sha1()
    for blocks, attr, width, kind in ((me.vertices, "co", 3, np.float32), (me.loops, "vertex_index", 1, np.int32),
                                      (me.polygons, "loop_total", 1, np.int32),
                                      (me.polygons, "material_index", 1, np.int32),
                                      *((layer.data, "uv", 2, np.float32) for layer in me.uv_layers)):
        a = np.empty(len(blocks) * width, dtype=kind)
        blocks.foreach_get(attr, a)
        h.update(a.tobytes())
    h.update(repr(([m and m.name for m in me.materials], [tuple(row) for row in obj.matrix_basis],
                   len(obj.modifiers), obj.get("tiles3d_attributes_json"),
                   sorted((k, str(v)) for k, v in obj.items() if k.startswith(ATTR_PREFIX)))).encode())
    return h.hexdigest()


def texture_changes(scene, textures: bool) -> tuple:
    """Buildings of the scene loaded with another Textures setting than ``textures``: ``({source id: [objects to
    replace]}, {source id: why it is kept})``. Kept: work a new download would throw away."""
    replace, kept = {}, {}
    parents = {o.parent for o in scene.objects}
    features = {str(o["gml_id"]) for o in scene.objects if o.get("cgml3_feature") and o.get("gml_id")}
    for o in scene.objects:
        sid = str(o.get(SOURCE_ID) or "")
        if not sid or o.type != 'MESH' or bool(o.get(ASKED_PROP, o.get("tiles3d_textures"))) == textures:
            continue
        if o.get("cgml3_feature") or sid in features:
            kept[sid] = "a city object now"
        elif not o.get(LOADED_PROP):
            kept[sid] = "loaded by an older version, edits cannot be told"
        elif o.mode == 'EDIT' or o in parents or o.parent or _loaded_state(o) != o[LOADED_PROP]:
            kept[sid] = "edited since loading"
        else:
            replace.setdefault(sid, []).append(o)
    return {sid: objs for sid, objs in replace.items() if sid not in kept}, kept


# ------------------------------------------------------------------------------- load

class CGML3_OT_Tiles3DLoad(Operator):
    bl_idname = "cgml3.tiles3d_load"
    bl_label = "Load 3D Tiles"
    bl_description = ("Load the buildings of a 3D Tiles endpoint around the selection, the 3D cursor or a point "
                      "(whole buildings, plain meshes; Make City Object turns one into a CityGML building)")

    @classmethod
    def poll(cls, context):
        if background_job.is_running() or _run is not None and not _run.done:
            cls.poll_message_set("Another load is running")
            return False
        return True

    def execute(self, context):
        p = props(context)
        try:
            cfg = source_config(p)
            _check_url(cfg.url)
            cfg.validate()
            crs, origin = scene_georef(context)
            p.aoi_mode = p.aoi_mode   # keep Lon / Lat chosen once this load has given the scene its CRS
            scene_crs = crs or geo.scene_crs_for(cfg.default_scene_crs, p.lon, p.lat)
            if not scene_crs:
                raise ValueError("the scene has no CRS: set it with Set Origin Before Opening, or give "
                                 "this source a scene CRS")
            aoi = geo.buffered(*area_of_interest(context, p, scene_crs, origin), p.buffer_m)
            auth = current_auth(p)
            if p.auth_kind != net.AUTH_NONE and auth is None:
                raise ValueError("no credentials stored for this endpoint: press 'Credentials...'")
            fetcher = net.Fetcher(cfg.url, auth)
        except (ValueError, ImportError) as exc:
            msg = str(exc)
            if "query parameter" in msg:   # do not keep the key in the .blend
                p.url = plain_url(p.url)
                msg += "; the query was removed from the URL field"
            self.report({'ERROR'}, msg)
            return {'CANCELLED'}
        from ..shared.tiles3d import pipeline
        req = pipeline.LoadRequest(cfg, scene_crs, aoi, origin=origin, with_textures=p.with_textures,
                                   skip_ids=existing_source_ids(context.scene)
                                   - set(texture_changes(context.scene, p.with_textures)[0]),
                                   max_contents=p.max_tiles,
                                   check_geometry=p.check_geometry)
        options = {"weld": p.weld or p.planar, "planar": p.planar, "set_world": crs is None}
        scene_name = context.scene.name
        report = self.report if bpy.app.background else None

        def worker(job):
            return pipeline.run(req, fetcher, progress=job.set_progress, cancelled=job.cancelled)

        def on_done(result, error, cancelled):
            say = report or _notify
            if cancelled:
                say({'WARNING'}, "3D Tiles load cancelled")
                return
            if error is not None:
                say({'ERROR'}, strip_queries(net.redact(f"3D Tiles load failed: {_error_text(error)}", auth)))
                return
            run = LoadRun(bpy.data.scenes.get(scene_name), result, req, options, say)
            run.start()

        job = background_job.Job("tiles3d", worker, on_done=on_done, label="3D Tiles")
        if background_job.start(job, context) is None:
            self.report({'ERROR'}, "Another background job is running")
            return {'CANCELLED'}
        return {'FINISHED'}


def _error_text(error) -> str:
    from ..shared.tiles3d.fmt import Unsupported
    if isinstance(error, Unsupported):
        return f"{_NOTE_TEXT.get(error.code, error.code)} ({error.detail})" if error.detail else _NOTE_TEXT.get(error.code, error.code)
    return f"{error.__class__.__name__}: {error}"


_NOTE_TEXT = {
    "BOUNDING_VOLUME": "unsupported bounding volume",
    "IMPLICIT_TILING": "implicit tiling is not supported yet; that part of the tileset was skipped",
    "TILESET_EXTENSION_REQUIRED": "the tileset requires an extension this reader does not know",
    "TILESET_VERSION": "unsupported 3D Tiles version",
    "TOO_MANY_TILES": "the area needs more content tiles than 'Max tiles' allows; use a smaller buffer",
    "CONTENT_GLTF_JSON": "glTF JSON content (.gltf) is not supported",
    "CONTENT_I3DM": "instanced models (i3dm) are not supported",
    "CONTENT_PNTS": "point clouds (pnts) are not supported",
    "CONTENT_VCTR": "vector tiles are not supported",
    "CONTENT_GEOM": "geometry tiles are not supported",
    "CONTENT_UNKNOWN": "unknown content format",
    "GLTF_EXTENSION_REQUIRED": "compressed or extended glTF (e.g. Draco, meshopt) is not supported",
    "GLTF_EXTENSION_IGNORED": "glTF extension ignored",
    "GLTF_PRIMITIVE_MODE": "non-triangle glTF primitives skipped",
    "GLTF_SPARSE_ACCESSOR": "sparse glTF accessors are not supported",
    "GLTF_NORMALIZED_ATTRIBUTE": "quantized positions are not supported",
    "GLTF_EXTERNAL_BUFFER": "glTF with external buffers is not supported",
    "B3DM_LEGACY_HEADER": "pre-1.0 b3dm header is not supported",
    "BATCH_TABLE_BINARY_PROPERTY": "binary batch-table property not read",
    "BATCH_TABLE_HIERARCHY": "batch table hierarchy not read",
    "NO_FEATURE_IDS": "content without feature ids: one object per tile",
    "FEATURE_METADATA_NOT_READ": "EXT_structural_metadata not read (feature ids only)",
    "TRIANGLE_SPANS_FEATURES": "triangles spanning two features (kept with the first)",
    "TEXTURE_KTX2": "KTX2 / Basis textures are not supported; geometry loaded without them",
    "TEXTURE_FORMAT": "unsupported image format",
    "TEXTURE_WITHOUT_UV": "texture without UV coordinates",
    "BUILDING_IN_SEVERAL_TILES": "building parts from several tiles joined",
    "COARSER_LEVEL_DROPPED": "coarser level of a building dropped (ADD refinement)",
    "AUTH_REQUIRED": "the endpoint needs authentication",
    "AUTH_REJECTED": "the endpoint rejected the credentials",
    "HTTP_ERROR": "HTTP error",
    "FETCH_FAILED": "download failed",
    "TILESET_NOT_JSON": "not a tileset JSON",
    "TILESET_NO_ROOT": "tileset without root tile",
    "URL_SCHEME": "unsupported URL scheme",
}

_run = None


def _notify(level, message):
    from .browse_gml import _notify as notify
    notify(message, next(iter(level)))


class LoadRun:
    """Builds the loaded buildings a few per main-thread step (all at once in background mode)."""

    def __init__(self, scene, result, req, options, say):
        self.scene, self.result, self.req, self.options, self.say = scene, result, req, options, say
        self.queue = list(result.buildings)
        self.done = False
        self.created, self.failed = [], {}
        self.replaced = 0
        self.materials = {}
        self.images = {}

    def start(self):
        global _run
        _run = self
        if self.scene is None:
            self.done = True
            return
        if self.options["set_world"] and self.result.buildings:
            w = gr.georef_world(self.scene)
            w[gr.CRS] = self.req.scene_crs
            for key, v in zip((gr.X_ORIGIN, gr.Y_ORIGIN, gr.Z_ORIGIN), self.result.origin):
                gr.set_world_float(w, key, v)
        # again, not from execute: the user may have edited a building during the download
        self.replace, self.kept = texture_changes(self.scene, self.req.with_textures)
        name = f"3D Tiles: {self.req.source.name}"
        self.coll = bpy.data.collections.get(name) or bpy.data.collections.new(name)
        if self.coll.name not in self.scene.collection.children:
            self.scene.collection.children.link(self.coll)
        if bpy.app.background:
            while self.step():
                pass
            self.finish()
            return
        bpy.app.timers.register(self._timer, first_interval=0.0)

    def _timer(self):
        try:
            more = self.step()
        except Exception:
            import traceback
            traceback.print_exc()
            more = False
        if more:
            return STEP_INTERVAL_S
        self.finish()
        return None

    def step(self) -> bool:
        for _ in range(BUILDINGS_PER_STEP):
            if not self.queue:
                return False
            b = self.queue.pop(0)
            if b.key in self.kept:
                self.result.skipped.add(b.key)
                continue
            start = next_uid()
            try:
                self.created.append(build_object(self, b))
            except Exception as exc:
                print(f"[3D Tiles] building {b.key} failed: {exc}")
                self.failed[b.key] = str(exc) or type(exc).__name__
                self.materials = {k: m for k, m in self.materials.items() if m.session_uid < start}
                remove_since(start)
                continue
            if b.key in self.replace:   # only now: a building that failed keeps its old version
                take_place(self.created[-1], self.replace[b.key])
                self.replaced += 1
        return bool(self.queue)

    def finish(self):
        self.done = True
        for d in self.images.values():
            try:
                os.remove(d)
            except OSError:
                pass
        res, stats = self.result, self.result.stats
        checked = [b.geometry_check for b in res.buildings if b.geometry_check]
        codes = {}
        for c in checked:
            for k, v in c["codes"].items():
                codes[k] = codes.get(k, 0) + v
        rec = {"source": self.req.source.key, "url": plain_url(self.req.source.url),
               "placement": res.placement, "origin": list(res.origin), "aoi": list(self.req.aoi),
               "textures": self.req.with_textures, "stats": stats, "notes": res.notes.counts(),
               "examples": {k: [strip_queries(e) for e in res.notes.examples(k)[:3]] for k in res.notes.counts()},
               "geometry_check": {"buildings_checked": len(checked), "codes": codes},
               "objects": [o.name for o in self.created], "attribution": self.req.source.attribution,
               "time": time.strftime("%Y-%m-%dT%H:%M:%S")}
        if self.scene is not None:
            self.scene[LAST_LOAD_KEY] = json.dumps(rec, default=str)
        try:
            from ..shared.export_helpers import log_text_to_blender
            log_text_to_blender("tiles3d_load", json.dumps(rec, indent=1, default=str))
        except Exception:
            pass
        mb = stats.get("bytes_downloaded", 0) / 2 ** 20
        text = (f"3D Tiles: {len(self.created)} building(s), {stats.get('triangles', 0)} triangles from "
                f"{stats.get('contents_selected', 0)} tile(s), {mb:.1f} MB downloaded"
                f" ({stats.get('cache_hits', 0)} from cache)")
        if stats.get("buildings_already_in_scene"):
            text += f"; {stats['buildings_already_in_scene']} already in the scene, not loaded again"
        if self.replaced:
            text += f"; {self.replaced} replaced, now {'with' if self.req.with_textures else 'without'} textures"
        level = 'INFO'
        kept = [f"{sid} ({self.kept[sid]})" for sid in sorted(res.skipped) if sid in self.kept]
        if kept:
            text += (f"; {len(kept)} kept with the other Textures setting: " + ", ".join(kept[:5])
                     + (" ..." if len(kept) > 5 else "") + "; delete them and load again to replace them")
            level = 'WARNING'
        if self.failed:
            text += (f"; {len(self.failed)} could not be built and were removed again: "
                     + ", ".join(f"{sid} ({why})" for sid, why in list(self.failed.items())[:5])
                     + (" ..." if len(self.failed) > 5 else ""))
            level = 'WARNING'
        notes = res.notes.counts()
        if notes:
            text += "; " + "; ".join(f"{_NOTE_TEXT.get(k, k)} ({v})" for k, v in sorted(notes.items()))
            if any(k not in ("BUILDING_IN_SEVERAL_TILES", "COARSER_LEVEL_DROPPED") for k in notes):
                level = 'WARNING'
        if codes:
            text += "; geometry: " + ", ".join(f"{k} {v}" for k, v in sorted(codes.items()))
        if self.req.source.attribution:
            text += f". Data: {self.req.source.attribution}"
        self.say({level}, strip_queries(text))


def _material_for(run, spec, with_texture: bool):
    """Untextured: one shared material per colour (reused across loads). Textured: one per image."""
    textured = with_texture and spec.image is not None
    key = spec.image_key if textured else tuple(round(c, 3) for c in spec.base_color)
    mat = run.materials.get(key)
    if mat is not None:
        return mat
    if textured:
        mat = bpy.data.materials.new(f"3D Tiles {spec.name}")
        _principled(mat, spec.base_color, _image(run, spec))
    else:
        name = "3D Tiles %02X%02X%02X" % tuple(int(max(0.0, min(1.0, c)) * 255) for c in spec.base_color[:3])
        mat = bpy.data.materials.get(name)
        if mat is None or not mat.get("tiles3d_material"):
            mat = bpy.data.materials.new(name)
            _principled(mat, spec.base_color, None)
    mat["tiles3d_material"] = True
    mat.diffuse_color = spec.base_color
    run.materials[key] = mat
    return mat


def _image(run, spec):
    fd, path = tempfile.mkstemp(suffix="." + spec.image_ext, prefix="cm3dt_")
    with os.fdopen(fd, "wb") as fh:
        fh.write(spec.image)
    run.images[spec.image_key] = path
    img = bpy.data.images.load(path)
    img.name = f"3D Tiles {os.path.basename(spec.image_key.split('#')[0])}"
    img.pack()   # the .blend keeps the texture; the temporary file goes in finish()
    return img


def _principled(mat, color, image):
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = next((n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED'), None)
    if bsdf is None:
        return
    bsdf.inputs["Base Color"].default_value = color
    if image is not None:
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image = image
        tex.location = (bsdf.location.x - 320, bsdf.location.y)
        nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])


def take_place(new, old_objects) -> None:
    """``new`` gets the name, collections and selection of the objects it replaces; they go, with their mesh and
    what only they used."""
    layer = bpy.context.view_layer
    meshes, mats = set(), set()
    for old in old_objects:
        for coll in old.users_collection:
            if new.name not in coll.objects:
                coll.objects.link(new)
        if old.select_get(view_layer=layer) and new.name in layer.objects:
            new.select_set(True, view_layer=layer)
            if layer.objects.active == old:
                layer.objects.active = new
        meshes.add(old.data)
        mats |= {m for m in old.data.materials if m and m.get("tiles3d_material")}
    name = old_objects[0].name
    images = {i for m in mats if (i := _image_of(m))}
    bpy.data.batch_remove(old_objects)
    for items in (meshes, mats, images):   # a material counts as a user of its image until it is gone
        bpy.data.batch_remove([i for i in items if not i.users])
    new.name = name


def _image_of(mat):
    nodes = mat.node_tree.nodes if mat and mat.node_tree else ()
    return next((n.image for n in nodes if n.type == 'TEX_IMAGE' and n.image), None)


def build_object(run, b):
    """One plain mesh object for one source building (vertices local to the World origin)."""
    import numpy as np
    origin = np.asarray(run.result.origin, float)
    v = (b.vertices - origin)
    me = bpy.data.meshes.new(b.key)
    me.from_pydata(v.tolist(), [], b.triangles.tolist())
    # per triangle: a part without UVs gets the plain material (fmt.join_uvs)
    textured = (~np.isnan(b.uvs[b.triangles]).any(axis=(1, 2)) if b.uvs is not None and run.req.with_textures
                else np.zeros(len(b.triangles), bool))
    tri_slot = [(int(mi), bool(t)) for mi, t in zip(b.tri_material, textured)]
    slot = {}
    for mi, tex in sorted(set(tri_slot)):
        spec = b.materials[mi] if mi < len(b.materials) else None
        if spec is None:
            continue
        slot[mi, tex] = len(me.materials)
        me.materials.append(_material_for(run, spec, tex))
    if slot:
        me.polygons.foreach_set("material_index", [slot.get(k, 0) for k in tri_slot])
    if b.uvs is not None and run.req.with_textures:
        layer = me.uv_layers.new(name="UVMap")
        uv = b.uvs[b.triangles.ravel()].astype(float)
        uv[:, 1] = 1.0 - uv[:, 1]   # glTF: v down from the top
        layer.data.foreach_set("uv", np.nan_to_num(uv).ravel().tolist())
    me.update()
    if run.options["weld"]:
        _clean(me, run.options["planar"])
    obj = bpy.data.objects.new(b.key, me)
    obj[SOURCE_ID] = b.key
    obj[UUID_PROP] = str(uuid.uuid4())
    obj[SOURCE_KEY] = run.req.source.key
    obj["tiles3d_source_name"] = run.req.source.name
    obj[URL_PROP] = plain_url(run.req.source.url)
    obj["tiles3d_content"] = plain_url(b.content_url)
    obj["tiles3d_persistent_id"] = bool(b.persistent_id)
    obj["tiles3d_crs"] = run.req.scene_crs
    obj["tiles3d_placement"] = run.result.placement
    obj["tiles3d_height_mode"] = run.req.source.height_mode
    obj["tiles3d_textures"] = bool(run.req.with_textures and b.uvs is not None)
    if run.req.source.attribution:
        obj["tiles3d_attribution"] = run.req.source.attribution
    obj["cgml3_source_kind"] = SOURCE_KIND_VALUE
    attrs = clean_attributes(b.attributes)
    obj["tiles3d_attributes_json"] = json.dumps(attrs, ensure_ascii=False, default=str)
    for k, val in attrs.items():
        if isinstance(val, (str, int, float, bool)) and len(ATTR_PREFIX + k) <= 63:
            obj[ATTR_PREFIX + k] = val
    if b.geometry_check is not None:
        obj[CHECK_PROP] = json.dumps({"codes": b.geometry_check["codes"], "closed": b.geometry_check["closed"]})
    obj[ASKED_PROP] = bool(run.req.with_textures)
    obj[LOADED_PROP] = _loaded_state(obj)
    run.coll.objects.link(obj)
    return obj


def clean_attributes(attrs: dict) -> dict:
    """Keys as the producer meant them: UTF-8 read as Latin-1 ('GrundhÃ¶he') is repaired."""
    out = {}
    for k, v in attrs.items():
        key = str(k)
        if "Ã" in key or "Â" in key:
            try:
                key = key.encode("latin-1").decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
        out.setdefault(key, v)
    return out


SLIVER_M = 0.001   # same as the weld distance


def _drop_slivers(bm, faces) -> None:
    """Delete faces thinner than SLIVER_M (height = 2·area / longest edge for a triangle): three nearly collinear
    corners keep long edges, so dissolve_degenerate leaves them; the writers refuse zero area and CityDoctor
    calls the rest GE_R_SELF_INTERSECTION ("point touches edge"). A removed sliver leaves a gap < 1 mm."""
    import bmesh
    thin = [f for f in faces if f.is_valid and (
        f.calc_area() <= 1e-5 or 2 * f.calc_area() / max(e.calc_length() for e in f.edges) < SLIVER_M)]
    if thin:
        bmesh.ops.delete(bm, geom=thin, context='FACES_ONLY')


def _ring_touches_itself(pts, tol=SLIVER_M) -> bool:
    """A corner closer than ``tol`` to an edge it is not on, or two edges crossing (CityDoctor
    GE_R_SELF_INTERSECTION; the add-on's own check has no tolerance)."""
    import numpy as np
    from ..shared.geometry_checks import ring_self_intersects
    p = np.asarray(pts, float)
    a, b = p, np.roll(p, -1, axis=0)
    ab = b - a
    t = np.clip(np.einsum("ijk,jk->ij", p[:, None] - a[None], ab) / np.maximum((ab * ab).sum(1), 1e-18), 0, 1)
    d = np.linalg.norm(p[:, None] - (a[None] + t[..., None] * ab[None]), axis=2)
    n = len(p)
    idx = np.arange(n)
    d[idx, idx] = d[(idx + 1) % n, idx] = np.inf   # a corner lies on its own two edges
    return bool((d < tol).any()) or ring_self_intersects([tuple(q) for q in p])


def _clean(me, planar: bool) -> None:
    import bmesh
    import math
    bm = bmesh.new()
    bm.from_mesh(me)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=SLIVER_M)
    # zero-area triangles (slivers, collapsed corners) of the source: the GML/CityJSON writers refuse them
    bmesh.ops.dissolve_degenerate(bm, edges=bm.edges, dist=SLIVER_M)
    _drop_slivers(bm, list(bm.faces))
    if planar:
        # a textured triangle must not merge with an untextured one beside it: that one has no UVs
        part_plain = me.uv_layers and any(_image_of(m) is None for m in me.materials)
        bmesh.ops.dissolve_limit(bm, angle_limit=math.radians(PLANAR_ANGLE_DEG), verts=bm.verts, edges=bm.edges,
                                 delimit={'MATERIAL'} if part_plain else set())
    bm.to_mesh(me)
    bm.free()


def group_surfaces(obj, dist_m=0.005, prefilter_deg=0.5) -> int:
    """One boundary surface per plane of one class, as official LoD2/LoD3 data has it (a facade is one
    WallSurface even where windows or T-junctions split it), instead of one per polygon: the writers mint
    a surface per polygon without ``con_surface_id``. A face joins a plane when every corner lies within
    ``dist_m`` of it and its normal is within ``prefilter_deg`` (CityDoctor SE_BS_UNFRAGMENTED: polygons of one
    surface more than ~1° apart); faces whose noisy normal fails that stay a surface of their own. Each group gets a copy of its
    class material carrying ``con_surface_id`` + a MultiSurface id; then the edges inside a group are
    dissolved, so its triangles become polygons that stay planar within ``dist_m``.
    Returns the number of surfaces."""
    import bmesh
    import math
    from ..shared.authoring_core.domain.ids import mint_gml_id
    from ..modeltyper.core.materials import cleanup_unused_materials
    import numpy as np
    me = obj.data
    co = np.empty(len(me.vertices) * 3)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    cos_pre = math.cos(math.radians(prefilter_deg))
    nf = len(me.polygons)

    def per_face(attr, width, dtype=float):
        a = np.empty(nf * width, dtype=dtype)
        me.polygons.foreach_get(attr, a)
        return a.reshape(nf, width) if width > 1 else a

    normal, center, area = per_face("normal", 3), per_face("center", 3), per_face("area", 1)
    mat, start, total = per_face("material_index", 1, int), per_face("loop_start", 1, int), per_face("loop_total", 1, int)
    loop_vert = np.empty(len(me.loops), dtype=int)
    me.loops.foreach_get("vertex_index", loop_vert)
    gn, gd, gm = np.empty((nf, 3)), np.empty(nf), np.empty(nf, dtype=int)
    groups = []   # [material index, face indices]
    for i in np.argsort(-area, kind="stable"):   # the largest face of a plane sets the plane
        k, n, mi = len(groups), normal[i], mat[i]
        cand = np.nonzero((gm[:k] == mi) & (gn[:k] @ n >= cos_pre))[0]
        if len(cand):
            corners = co[loop_vert[start[i]:start[i] + total[i]]]
            on = np.all(np.abs(corners @ gn[cand].T - gd[cand]) <= dist_m, axis=0)
            if on.any():
                groups[cand[np.argmax(on)]][1].append(int(i))
                continue
        gn[k], gd[k], gm[k] = n, n @ center[i], mi
        groups.append([int(mi), [int(i)]])
    mats = list(me.materials)
    index = mat.tolist()
    for mi, members in groups:
        if not 0 <= mi < len(mats) or mats[mi] is None:
            continue
        m = mats[mi].copy()
        m["con_surface_id"] = mint_gml_id("ID")
        m["gml_multisurface_id"] = mint_gml_id("ID")
        m["is_multisurface_member"] = True   # the writers group polygons into one surface only then
        me.materials.append(m)
        for i in members:
            index[i] = len(me.materials) - 1
    me.polygons.foreach_set("material_index", index)
    bm = bmesh.new()
    bm.from_mesh(me)
    inner = [e for e in bm.edges if len(e.link_faces) == 2
             and e.link_faces[0].material_index == e.link_faces[1].material_index]
    if inner:   # verts stay: dissolving a corner would also bend the neighbouring polygon
        bmesh.ops.dissolve_edges(bm, edges=inner, use_verts=False, use_face_split=False)
    # a merged ring (here or by the 0.1° merge before) that runs back over itself around a notch, or whose
    # corner touches another of its edges, is not a valid polygon: it becomes triangles again
    bad = [f for f in bm.faces if len(f.verts) > 3 and _ring_touches_itself([tuple(v.co) for v in f.verts])]
    if bad:
        bmesh.ops.triangulate(bm, faces=bad)   # a spike leaves slivers: dropped below
    _drop_slivers(bm, list(bm.faces))
    bm.to_mesh(me)
    bm.free()
    cleanup_unused_materials(obj)
    return len(groups)


# ------------------------------------------------------------------------ geometry check

def check_object(obj) -> dict:
    from ..shared.tiles3d.geo import check_mesh
    mw = obj.matrix_world
    verts = [tuple(mw @ v.co) for v in obj.data.vertices]
    faces = [tuple(p.vertices) for p in obj.data.polygons]
    return check_mesh(verts, faces)


class CGML3_OT_Tiles3DCheckGeometry(Operator):
    bl_idname = "cgml3.tiles3d_check_geometry"
    bl_label = "Check Loaded Geometry"
    bl_description = ("Run the add-on's geometry checks (open shell, self-intersecting or non-planar faces) "
                      "on the selected 3D Tiles buildings")

    @classmethod
    def poll(cls, context):
        return any(o.type == 'MESH' and o.get(SOURCE_ID) for o in context.selected_objects)

    def execute(self, context):
        from .validation import _report_findings
        buildings, total = {}, {}
        for o in context.selected_objects:
            if o.type != 'MESH' or not o.get(SOURCE_ID):
                continue
            res = check_object(o)
            o[CHECK_PROP] = json.dumps({"codes": res["codes"], "closed": res["closed"]})
            buildings[o.name] = {"checks": res["codes"], "citydoctor": None, "details": res["details"]}
            for k, v in res["codes"].items():
                total[k] = total.get(k, 0) + v
        _report_findings(self.report, buildings, total, None)
        return {'FINISHED'}


# ------------------------------------------------------------------------------ adoption

def store_source_attributes(obj) -> None:
    """The source's attributes go into the store the CityGML import fills: the attribute card shows them and every
    export writes them under their own names. Our bookkeeping (``tiles3d_*``) stays in Blender; only where the
    building came from is written with it (the source ID is the reference when the building got a new gml:id)."""
    from ..common.unified_builder import _safe_store_json_chunks
    attrs = {k: v if isinstance(v, (str, int, float, bool)) else json.dumps(v, ensure_ascii=False)
             for k, v in json.loads(obj.get("tiles3d_attributes_json") or "{}").items() if v not in (None, "", [], {})}
    if date := re.match(r"\d{4}-\d{2}-\d{2}", str(attrs.get("creationDate", ""))):   # CityGML's own creationDate
        obj["creationDate"] = date.group()
        del attrs["creationDate"]
    for name, prop in PROVENANCE.items():
        if obj.get(prop):
            attrs[name] = obj[prop]
    _safe_store_json_chunks(obj, "cgml3_generic_attributes_json", attrs)


def prepare_adoption(context, identity: str) -> tuple:
    """Before Make City Object: give selected 3D Tiles meshes their gml:id by the identity policy.

    SAME: the source id becomes the gml:id (it is the same real-world building), unless it is not a
    persistent id, not a valid gml:id, or another city object already has it (then that mesh is
    deselected and not adopted: an identity conflict). NEW: no gml:id here, Make City Object mints one.
    Returns ``(adopted, refused_messages)``."""
    from ..shared.authoring_core.domain.ids import is_ncname
    taken = {}
    for o in context.scene.objects:
        if o.get("gml_id") and o.get("cgml3_feature"):
            taken.setdefault(str(o["gml_id"]), o.name)
    adopted, refused = [], []
    for o in list(context.selected_objects):
        if o.type != 'MESH' or not o.get(SOURCE_ID) or o.get("cgml3_feature"):
            continue
        sid = str(o[SOURCE_ID])
        mode = identity
        if mode == 'SAME' and (not o.get("tiles3d_persistent_id", True) or not is_ncname(sid)):
            mode = 'NEW'   # a made-up or non-NCName id cannot stand for the real building
        if mode == 'SAME':
            if sid in taken and taken[sid] != o.name:
                o.select_set(False)
                refused.append(f"{o.name}: {sid} is already the gml:id of '{taken[sid]}'")
                continue
            o["gml_id"] = sid
            taken[sid] = o.name
        elif o.get("gml_id") == sid:
            del o["gml_id"]
        _clean(o.data, planar=True)   # the context mesh stays as delivered; a city object must be exportable
        o[ADOPTION_PROP] = mode
        store_source_attributes(o)
        adopted.append(o)
    return adopted, refused


# ------------------------------------------------------------------------------ register

classes = (CGML3_Tiles3DProps, CGML3_OT_Tiles3DSearchSource, CGML3_OT_FindPlace, CGML3_OT_Tiles3DSetCredentials, CGML3_OT_Tiles3DForgetCredentials,
           CGML3_OT_Tiles3DLoad, CGML3_OT_Tiles3DCheckGeometry)


def register():
    bpy.types.Scene.cgml3_tiles3d = bpy.props.PointerProperty(type=CGML3_Tiles3DProps)


def unregister():
    try:
        del bpy.types.Scene.cgml3_tiles3d
    except AttributeError:
        pass
