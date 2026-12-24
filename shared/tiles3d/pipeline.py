"""One 3D Tiles load, bpy-free (3DT-1): runs in the background-job worker thread.

select tiles meeting the AOI -> download (cache) -> decode -> ECEF to scene CRS -> keep complete
buildings whose bbox meets the AOI (never clipped) -> optional geometry check.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

from . import fmt, geo
from .net import Fetcher


@dataclass
class LoadRequest:
    source: geo.SourceConfig
    scene_crs: str
    aoi: tuple                      # buffered rectangle in the scene CRS (xmin, ymin, xmax, ymax)
    origin: tuple | None = None     # World origin to keep; None: chosen from the data (T01 rule)
    with_textures: bool = False
    skip_ids: frozenset = frozenset()   # source ids already in the scene (no duplicate import)
    max_contents: int = 40
    check_geometry: bool = False


@dataclass
class Building:
    key: str
    persistent_id: bool
    vertices: np.ndarray            # (N, 3) float64, scene CRS, absolute
    triangles: np.ndarray
    tri_material: np.ndarray
    uvs: np.ndarray | None
    attributes: dict
    content_url: str
    materials: list
    depth: int
    geometry_check: dict | None = None


@dataclass
class LoadResult:
    buildings: list
    origin: tuple
    stats: dict
    notes: fmt.Notes
    placement: str
    root_asset: dict = field(default_factory=dict)
    skipped: set = field(default_factory=set)   # the ``skip_ids`` met in the tiles


def run(req: LoadRequest, fetcher: Fetcher, progress=lambda done, total, text: None,
        cancelled=lambda: False) -> LoadResult:
    t0 = time.perf_counter()
    notes = fmt.Notes()
    req.source.validate()
    placement = geo.Placement(req.source, req.scene_crs)
    root = fetcher.root_tileset()
    rect = placement.aoi_rect(*req.aoi)
    progress(0, 0, "Finding tiles")
    contents, stats = fmt.select_contents(root, req.source.url, rect, fetcher.get_json, notes,
                                          req.max_contents, cancelled)
    stats.update(contents_selected=len(contents), features_decoded=0, buildings_outside_aoi=0,
                 buildings_already_in_scene=0, triangles=0, contents_failed=0)
    t1 = time.perf_counter()
    found: dict = {}
    skipped: set = set()
    for i, sc in enumerate(contents):
        if cancelled():
            raise InterruptedError("cancelled")
        progress(i, len(contents), f"Tile {i + 1} of {len(contents)}")
        try:
            data = fetcher.get(sc.url)
            content = fmt.decode_content(data, sc.url, with_textures=req.with_textures,
                                         id_property=req.source.id_property, fetch=fetcher.get, notes=notes)
        except fmt.Unsupported as exc:
            notes.add(exc.code, exc.detail or sc.url)
            stats["contents_failed"] += 1
            continue
        for f in content.features:
            stats["features_decoded"] += 1
            if f.key in req.skip_ids:
                stats["buildings_already_in_scene"] += 1
                skipped.add(f.key)
                continue
            # the tiles' own 'transform' (accumulated down the tree): basemap.de places every tile with one
            ecef = f.positions if np.array_equal(sc.transform, np.eye(4)) else \
                (np.c_[f.positions, np.ones(len(f.positions))] @ sc.transform.T)[:, :3]
            xyz = placement.ecef_to_scene(ecef)
            if not geo.bbox_hits(xyz.min(0), xyz.max(0), req.aoi):
                stats["buildings_outside_aoi"] += 1
                continue
            _merge(found, f, xyz, content, sc.depth, notes)
    t2 = time.perf_counter()
    buildings = list(found.values())
    if not buildings:
        origin = req.origin or (0.0, 0.0, 0.0)
    elif req.origin is not None:
        origin = tuple(req.origin)
    else:
        from ..import_origin import center_origin
        lo = np.min([b.vertices.min(0) for b in buildings], axis=0)
        hi = np.max([b.vertices.max(0) for b in buildings], axis=0)
        origin = center_origin(lo.tolist(), hi.tolist())
    if req.check_geometry:
        for i, b in enumerate(buildings):
            progress(i, len(buildings), "Checking geometry")
            b.geometry_check = geo.check_mesh(b.vertices, b.triangles)
    stats["buildings"] = len(buildings)
    stats["triangles"] = int(sum(len(b.triangles) for b in buildings))
    stats["timing_s"] = {"select": round(t1 - t0, 2), "download_decode": round(t2 - t1, 2),
                         "total": round(time.perf_counter() - t0, 2)}
    stats.update(fetcher.stats)
    return LoadResult(buildings, origin, stats, notes, placement.describe(), dict(root.get("asset") or {}),
                      skipped)


def _merge(found: dict, f: fmt.Feature, xyz, content: fmt.Content, depth: int, notes: fmt.Notes) -> None:
    """One object per building: parts in several tiles of one level are joined; with ADD refinement
    a coarser level of the same building is dropped for the finer one."""
    old = found.get(f.key)
    new = Building(f.key, f.persistent_id, xyz, f.triangles, f.tri_material, f.uvs, f.attributes,
                   content.url, content.materials, depth)
    if old is None or depth > old.depth:
        if old is not None:
            notes.add("COARSER_LEVEL_DROPPED", f.key)
        found[f.key] = new
        return
    if depth < old.depth:
        notes.add("COARSER_LEVEL_DROPPED", f.key)
        return
    notes.add("BUILDING_IN_SEVERAL_TILES", f.key)
    n, m = len(old.vertices), len(old.materials)
    old.uvs = fmt.join_uvs([(old.uvs, n), (f.uvs, len(xyz))])
    old.vertices = np.vstack([old.vertices, xyz])
    old.triangles = np.vstack([old.triangles, f.triangles + n])
    old.tri_material = np.concatenate([old.tri_material, f.tri_material + m])
    old.materials = list(old.materials) + list(content.materials)
