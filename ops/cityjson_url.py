# Blender Plugin: City Modeler
# Year: 2026
# ops/cityjson_url.py
"""CityJSON from a web service (OGC API Features, e.g. 3DBAG) around the same area as the 3D Tiles source.

Background job: bbox query -> CityJSONFeature pages -> one CityJSON document, written as
``<cache>/cityjson_url/<source>_<bbox>.city.json``; then the main thread opens that file like any
CityJSON file (``import_cityjson_with_builder``): real city objects with surfaces and attributes, not
plain meshes. The area (Selection / 3D Cursor / Lon-Lat, buffer) is the 3D Tiles panel's.
"""
from __future__ import annotations

import json
import os

import bpy
from bpy.props import EnumProperty, IntProperty, StringProperty
from bpy.types import Operator, PropertyGroup

from ..common import background_job
from ..shared import cityjson_api as ca
from ..shared import georef as gr
from ..shared.tiles3d import geo, net
from . import tiles3d


def _items():
    srcs = sorted(ca.SOURCES.values(), key=lambda s: s.label.lower())
    return ([(s.key, s.label, s.url, s.number) for s in srcs]
            + [("CUSTOM", "Custom endpoint", "An OGC API Features /items URL that answers with CityJSON",
                ca.CUSTOM_NUMBER)])


_ITEMS = _items()


def _source_changed(self, context=None):
    src = ca.SOURCES.get(self.source)
    if src is None:
        return
    self.url, self.bbox_crs, self.lod = src.url, src.bbox_crs, (src.lods[0] if src.lods else "")
    if src.lon is not None and src.lat is not None:   # the shared area point (3D Tiles panel): where we load
        t3 = self.id_data.cgml3_tiles3d
        t3.lon, t3.lat, t3.aoi_mode = src.lon, src.lat, 'COORDINATE'


_DEFAULT = ca.SOURCES[ca.DEFAULT_SOURCE]


def default_point_reason(context, area, src):
    """Why Load falls back to the source's own point (e.g. Amsterdam for 3DBAG), or "" when the
    user's area is usable: no point given yet (Selection with nothing selected) or one outside the source."""
    if src is None or src.lon is None or src.lat is None:
        return ""
    if area.aoi_mode == 'SELECTION' and not context.selected_objects:
        return "No area given (nothing selected)"
    if area.aoi_mode == 'COORDINATE' and not src.covers(area.lon, area.lat):
        return f"Lat/Lon {area.lat:.5f}, {area.lon:.5f} is outside {src.country or src.name}"
    return ""


def _source_get(self):
    return self.get("source", _DEFAULT.number)


def _source_set(self, value):
    # get/set instead of update: choosing the source already shown (3DBAG is the default) brings its point too
    self["source"] = value
    _source_changed(self)


class CGML3_CityJSONURLProps(PropertyGroup):
    """Scene settings of the CityJSON web source. No secret is stored here."""
    source: EnumProperty(name="Source", items=_ITEMS, get=_source_get, set=_source_set,
                         description="Choosing a source sets its URL and moves the area point (Lon/Lat) to it")
    url: StringProperty(name="Items URL", default=_DEFAULT.url,
                        description="OGC API Features /items URL of a collection that answers with CityJSON")
    bbox_crs: StringProperty(name="Bbox CRS", default=_DEFAULT.bbox_crs,
                             description="CRS of the bbox the service expects, e.g. EPSG:28992")
    lod: StringProperty(name="LoD", default=_DEFAULT.lods[0],
                        description="LoD to build (e.g. 2.2); empty = the highest in each building")
    max_features: IntProperty(name="Max buildings", default=ca.DEFAULT_MAX_FEATURES, min=1, max=5000,
                              description="Stop before loading more buildings than this")


def props(context):
    return context.scene.cgml3_cityjson_url


def cache_dir() -> str:
    from ..shared.browse.index_cache import default_cache_dir
    return os.path.join(os.path.dirname(default_cache_dir()), "cityjson_url")


class CGML3_OT_CityJSONURLLoad(Operator):
    bl_idname = "cgml3.cityjson_url_load"
    bl_label = "Load CityJSON"
    bl_description = ("Load the buildings of a CityJSON web service (e.g. 3DBAG) around the selection, the 3D "
                      "cursor or a point, as city objects with surfaces and attributes")

    @classmethod
    def poll(cls, context):
        if background_job.is_running():
            cls.poll_message_set("Another load is running")
            return False
        return True

    def execute(self, context):
        p, area = props(context), tiles3d.props(context)
        src = ca.SOURCES.get(p.source)
        why = default_point_reason(context, area, src)
        if why:
            # e.g. the point of a 3D Tiles source in Germany: 3DBAG has nothing there; load at the source's point
            _source_changed(p)
            self.report({'WARNING'}, f"{why}: loading at {area.lat:.5f}, {area.lon:.5f} "
                                     f"({src.point_note or src.label})")
        try:
            url = p.url.strip()
            tiles3d._check_url(url)
            if not url.startswith(("https://", "http://")):
                raise ValueError("the items URL must start with https:// or http://")
            bbox_crs = gr.epsg(p.bbox_crs)
            if bbox_crs == "Unknown CRS":
                raise ValueError(f"not an EPSG code: '{p.bbox_crs}' (write e.g. EPSG:28992)")
            conflict = gr.crs_conflict(bbox_crs, gr.scene_crs_lock())
            if conflict:   # say it before downloading, not after
                raise ValueError(conflict)
            area.aoi_mode = area.aoi_mode   # keep Lon / Lat chosen once this load has given the scene its CRS
            crs, origin = tiles3d.scene_georef(context)
            scene_crs = crs or bbox_crs
            box = geo.buffered(*tiles3d.area_of_interest(context, area, scene_crs, origin), area.buffer_m)
            if gr.same_crs(scene_crs, bbox_crs):
                bbox = box
            else:
                from pyproj import Transformer
                bbox = Transformer.from_crs(scene_crs.split("+")[0], bbox_crs.split("+")[0],
                                            always_xy=True).transform_bounds(*box, densify_pts=21)
            fetcher = net.Fetcher(url, use_cache=False)
        except (ValueError, ImportError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        key = p.source if p.source != "CUSTOM" else "cityjson"
        path = os.path.join(cache_dir(), f"{key}_{bbox[0]:.0f}_{bbox[1]:.0f}_{bbox[2]:.0f}_{bbox[3]:.0f}.city.json")
        lod, max_features, scene_name = p.lod.strip() or None, p.max_features, context.scene.name
        report = self.report if bpy.app.background else None

        def worker(job):
            doc, stats = ca.fetch_document(url, bbox, fetcher, max_features=max_features,
                                           progress=job.set_progress, cancelled=job.cancelled)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(doc, fh, separators=(",", ":"))
            return stats

        def on_done(stats, error, cancelled):
            say = report or tiles3d._notify
            if cancelled:
                say({'WARNING'}, "CityJSON load cancelled")
                return
            if error is not None:
                say({'ERROR'}, tiles3d.strip_queries(f"CityJSON load failed: {error}"))
                return
            say(*_open(bpy.data.scenes.get(scene_name), path, lod, stats))

        job = background_job.Job("cityjson_url", worker, on_done=on_done, label="CityJSON")
        if background_job.start(job, context) is None:
            self.report({'ERROR'}, "Another background job is running")
            return {'CANCELLED'}
        return {'FINISHED'}


def _open(scene, path, lod, stats):
    """Build the downloaded file like Open does; ``(level set, message)``."""
    from ..common.import_landing import ImportSnapshot, finish_import
    from ..common.unified_builder import import_cityjson_with_builder
    if scene is None:
        return {'ERROR'}, "CityJSON load: the scene is gone"
    ctx = bpy.context
    if ctx.scene != scene:
        return {'ERROR'}, "CityJSON load: switch back to the scene the load started in and load again"
    snapshot = ImportSnapshot()
    try:
        notices, not_loaded = import_cityjson_with_builder(path, ctx, lod=lod)
    except Exception as exc:   # CRS conflict, unreadable document, ...
        return {'ERROR'}, f"CityJSON load failed: {exc}"
    level, message, _summary = finish_import(ctx, snapshot, frame=not bpy.app.background, warnings=notices,
                                             not_loaded=not_loaded)
    return {level}, f"{message} ({stats['buildings']} from the service, {stats['pages']} page(s))"


classes = (CGML3_CityJSONURLProps, CGML3_OT_CityJSONURLLoad)


def register():
    bpy.types.Scene.cgml3_cityjson_url = bpy.props.PointerProperty(type=CGML3_CityJSONURLProps)


def unregister():
    try:
        del bpy.types.Scene.cgml3_cityjson_url
    except AttributeError:
        pass
