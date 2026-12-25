# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Author: Virtual City Systems
# Year: 2026
"""
Shared Blender builder: scene from the CityGML IR (T11d, part 1).

``shared/citygml_reader.py`` reads a file into the IR, ``shared/builder_payload.py``
turns the IR into per-object payloads (pure Python), and this module is the only
part that touches ``bpy``: collections, meshes, materials, custom properties and
parenting. Materials and UVs still come from ``apply_materials_uvs`` of the
reader the file belongs to, and the semantic split of a Building into surface
objects from ``explode_building_into_semantic_objects``.

This is the only importer. Content outside the add-on's scope (interior spaces, Tunnel,
WaterBody, Relief, ... see ``builder_payload.skipped_features``) is skipped and reported with
``builder_payload.scope_notice``; a file above ``LOAD_ALL_MAX_MB`` is not imported at all (Browse
first, or 3DCityDB v5, does that job).

A load is ``build_steps`` of a job inside ``with SceneBuild() as build:``, then ``build.commit()``: the XML work runs in a
thread, each building is a step, and the scene does not change before the commit.
"""

from __future__ import annotations

import itertools
import os
import traceback
from pathlib import Path

import bpy

from ..shared import builder_payload as bp
from ..shared import georef as gr
from .background_job import Job, in_thread, last_step, progress, run
from .builder_support.scene_build import SceneBuild
from .builder_support.v3.importer import _safe_store_json_chunks
from ..shared.citygml_reader import read_document
from ..shared.load_limits import (  # noqa: F401  (re-exported for callers)
    LOAD_ALL_MAX_FEATURES, LOAD_ALL_MAX_MB, ImportNotSupported, ImportTooLarge, check_feature_count, damaged_text,
    size_notice,
)
from ..shared.semantic_appearance import (
    AppearanceDiagnosticsCounters,
    DeduplicatedWarnings,
    new_unknown_subtype_summary,
)

# The builder reads a feature the way the IR holds it, like Bonsai reads an IFC entity:
# a feature's own values only, an LoD filter that really filters, the 2.0 address read.


def import_filters(v, opts) -> bp.ImportFilters:
    """The scene's import filters, read the way the old importer reads them."""
    from .filter_utils import resolve_scene_bbox_filter
    gml_ids = None
    if getattr(opts, "use_gmlid_filter", False):
        text = str(opts.gmlid_filter).strip()
        if text.startswith("[") and text.endswith("]"):
            text = text[1:-1]
        gml_ids = v.imp._parse_gml_id_filter(text)
    bbox = resolve_scene_bbox_filter(opts)
    return bp.ImportFilters(gml_ids=gml_ids, feature_types=bp.feature_type_set(opts, v.schema),
                            lods=bp.lod_set(opts), bbox=tuple(bbox) if bbox else None)


def shell_polygon_ids(root) -> set:
    """gml:ids of the polygons below a ``gml:Solid`` whose ``gml:exterior`` holds a ``gml:Shell``;
    the CityGML 3 importer flags their materials ``in_shell``."""
    ids = set()
    for ns in ("http://www.opengis.net/gml/3.2", "http://www.opengis.net/gml"):
        for solid in root.iter(f"{{{ns}}}Solid"):
            if solid.find(f".//{{{ns}}}exterior//{{{ns}}}Shell") is None:
                continue
            for member in solid.iter(f"{{{ns}}}surfaceMember"):
                for el in member.iter():
                    if isinstance(el.tag, str) and el.tag.rpartition("}")[2] in ("Polygon", "Triangle", "Rectangle"):
                        gid = el.get(f"{{{ns}}}id")
                        if gid:
                            ids.add(gid)
    return ids


class _Versioned:
    """What differs between the two importers the builder stands in for."""

    def __init__(self, schema: str):
        self.schema = schema
        if schema == "2.0":
            from .builder_support.v2 import importer as imp
            from .builder_support.v2 import appearance as app
            from .builder_support.v2.materials import apply_materials_uvs
            self.collection_prefix = "CityGML2"
        else:
            from .builder_support.v3 import importer as imp
            from .builder_support.v3 import appearance as app
            from .builder_support.v3.materials import apply_materials_uvs
            self.collection_prefix = "CityGML3"
        self.imp, self.app = imp, app
        self.apply_materials_uvs = apply_materials_uvs


def _plan_world(build: SceneBuild, file_origin, file_crs: str, z_epsg: str = ""):
    """The file CRS/origin for our World keys unless the scene already has them (T01, B31/B32); the commit writes
    them. Returns the reference origin the geometry is placed against."""
    # the georeference lives only in bpy.data.worlds["World"] (every reader uses it), never in the
    # scene's own world or in other add-ons' scene keys; a world-less scene gets "World"
    new = build.world = build.world or {}
    if getattr(bpy.context.scene.cgml3, "import_local", False):
        return tuple(float(c) for c in file_origin)
    if z_epsg:
        new[gr.Z_EPSG] = z_epsg
    world = gr.world()
    keys = {**(dict(world.items()) if world is not None else {}), **new}
    # a CRS without an origin: a building drawn in an empty scene (_ensure_crs) sets only the CRS
    if (not (gr.georef_in_use(world) or build.has_objects()) or keys.get(gr.CRS, "Unknown CRS") == "Unknown CRS"
            or not gr.same_crs(keys[gr.CRS], file_crs)
            or gr.X_ORIGIN not in keys or gr.Y_ORIGIN not in keys):
        new[gr.CRS] = file_crs
        new[gr.X_ORIGIN], new[gr.Y_ORIGIN], new[gr.Z_ORIGIN] = (float(c) for c in file_origin)
    elif gr.Z_ORIGIN not in keys:
        new[gr.Z_ORIGIN] = float(file_origin[2])
    keys.update(new)
    return tuple(float(keys[k]) for k in (gr.X_ORIGIN, gr.Y_ORIGIN, gr.Z_ORIGIN))


def build_feature(payload: bp.FeaturePayload, ctx: "GmlSource"):
    """One city object -> one mesh object (plus the surface objects of a Building), not in the scene yet."""
    geom = payload.geometry
    if not geom.faces:
        if (payload.feature_type in ("Building", *bp.TRANSPORT_TOP_TYPES)
                and payload.gml_id in ctx.part_owners):
            return _build_part_container(payload, ctx)
        return None
    v, build = ctx.v, ctx.build
    feat_id = payload.gml_id

    implicit = payload.implicit
    geom_hash = None
    if ctx.geometry_cache and geom.verts and geom.faces and implicit is None:
        geom_hash = v.imp._compute_geometry_hash(geom.verts, geom.faces)
    target = build.sub_collection(ctx.root, payload.feature_type or "UnknownType")
    if implicit is not None and implicit.fingerprint in ctx.implicit_meshes:
        mesh = ctx.implicit_meshes[implicit.fingerprint]
        obj = build.add(bpy.data.objects.new(feat_id, mesh))
        is_mesh_instance = True
    elif geom_hash and geom_hash in ctx.geometry_cache:
        mesh = ctx.geometry_cache[geom_hash]
        obj = build.add(bpy.data.objects.new(feat_id, mesh))
        is_mesh_instance = True
    else:
        mesh = build.add(bpy.data.meshes.new(feat_id))
        mesh.from_pydata(geom.verts, [], geom.faces)
        obj = build.add(bpy.data.objects.new(mesh.name, mesh))
        is_mesh_instance = False
        if geom_hash and len(geom.faces) > 5:
            ctx.geometry_cache[geom_hash] = mesh
        if implicit is not None:
            ctx.implicit_meshes[implicit.fingerprint] = mesh
            mesh["ImplicitGeometry"] = True
    build.link(target, obj)
    ctx.id_to_obj[feat_id] = obj

    crs = ctx.feature_crs(feat_id)
    if crs and crs != "Unknown CRS":
        obj["CRS"] = crs

    if not is_mesh_instance:
        if v.schema == "2.0":
            try:
                mesh["cgml3_uv_start_by_ring"] = dict(ctx.uv_start_by_ring) \
                    if isinstance(ctx.uv_start_by_ring, dict) else {}
            except Exception:
                pass
        extra = {}
        if v.schema == "3.0":
            extra = dict(poly_also_in_solid={},
                         filling_parent_surface_id_by_poly=geom.filling_parent_surface_id_by_poly)
        counters, warnings = v.apply_materials_uvs(
            obj, mesh, geom.surf_labels, ctx.matcolor_by_surface_id, ctx.ptex_by_ring,
            ctx.gtex_by_poly, ctx.poly_to_image, ctx.path, build.slots_of(mesh), build.materials,
            ptex_by_poly=ctx.ptex_by_poly,
            surface_attrs_by_poly=geom.surf_attrs_by_poly, surface_id_by_poly=geom.surface_id_by_poly,
            multisurface_id_by_poly=geom.multisurface_id_by_poly,
            compositesurface_id_by_poly=geom.compositesurface_id_by_poly,
            installation_semantic_type=payload.installation_type,
            installation_unknown_subtype=payload.installation_unknown_subtype,
            import_appearance_enabled=bool(ctx.import_appearance), **extra,
        )
        ctx.diag_totals.merge(counters)
        for w in warnings:
            ctx.diag_warnings.add(w)
        if payload.installation_unknown_subtype and payload.installation_unknown_value:
            ctx.unknown_subtypes.add(payload.installation_unknown_value)
        if getattr(ctx.options, "mesh_validate", False):
            mesh.validate(verbose=False)

    obj["cgml3_feature"] = payload.feature_type
    obj["gml_id"] = feat_id
    if implicit is not None:
        _place_implicit(obj, implicit, ctx)

    if payload.feature_type in ("Building", "BuildingPart") and not is_mesh_instance:
        if bool(getattr(ctx.options, "use_semantic_objects", False)):
            from .builder_support.semantic_explode import explode_building_into_semantic_objects
            surfaces = explode_building_into_semantic_objects(obj, target, schema_version=v.schema, build=build)
            if v.schema == "3.0":
                _give_openings_depth(surfaces, build)

    _apply_payload_attributes(obj, payload)

    if payload.installation_type is not None:
        obj["cgml_semantic_type"] = payload.installation_type
        obj["cgml_subtype_origin"] = payload.installation_origin
        obj["cgml_schema_version"] = v.schema
        obj["cgml_source_role"] = payload.source_role
        obj["cgml_source_element"] = payload.source_element
    return obj


def _apply_payload_attributes(obj, payload):
    if payload.display_name:
        obj.name = payload.display_name
    for key, value in payload.properties.items():
        try:
            obj[key] = value
        except (TypeError, ValueError):
            obj[key] = str(value)
    if payload.generic_attributes:
        obj["cgml3_generic_attributes"] = dict(payload.generic_attributes)
        _safe_store_json_chunks(obj, "cgml3_generic_attributes_json", payload.generic_attributes)


def _build_part_container(payload, ctx):
    """A Building whose geometry is all in its BuildingParts (B09), or a Road / Railway / Track /
    Square whose geometry is all in its children: an empty object that keeps its id and attributes
    and becomes the children's parent."""
    feat_id = payload.gml_id
    build = ctx.build
    obj = build.add(bpy.data.objects.new(feat_id, build.add(bpy.data.meshes.new(feat_id))))
    build.link(build.sub_collection(ctx.root, payload.feature_type), obj)
    ctx.id_to_obj[feat_id] = obj
    crs = ctx.feature_crs(feat_id)
    if crs and crs != "Unknown CRS":
        obj["CRS"] = crs
    obj["cgml3_feature"] = payload.feature_type
    obj["gml_id"] = feat_id
    _apply_payload_attributes(obj, payload)
    return obj


def _place_implicit(obj, implicit: bp.ImplicitPlacement, ctx):
    """An implicit instance shares its template's mesh and carries the transform on the object."""
    from mathutils import Matrix
    obj["cgml3_transformationMatrix"] = implicit.matrix_text
    if ctx.v.schema == "3.0" and implicit.lod is not None:
        obj["cgml3_implicit_lod"] = implicit.lod
    obj.matrix_world = Matrix(implicit.matrix)
    obj["cgml3_implicit_template_id"] = implicit.template_id


def _parent_keep_world(build, child_obj, parent_obj):
    """``child.parent = parent`` keeps the child's local matrix, so a child placed with ``matrix_world``
    (an implicit instance) would move if the parent has a matrix of its own."""
    parent_world = parent_obj.matrix_world
    build.parent(child_obj, parent_obj,
                 parent_world.inverted_safe() if parent_world != parent_world.Identity(4) else None)


def _give_openings_depth(surface_objs, build):
    """CityGML 3 importer: every flat opening the semantic split produced gets a 4 cm depth."""
    from ..shared.facade_placement import apply_synthetic_opening_depth
    for opening in surface_objs:   # not children_recursive: it walks every object of the file
        if opening.type != 'MESH' or opening.get("structure_part") != "opening":
            continue
        mesh = opening.data
        if mesh is None or not mesh.polygons:
            continue
        normal = (opening.matrix_world.to_3x3() @ mesh.polygons[0].normal).normalized()
        slots = build.slots_of(mesh)
        before = set(slots)
        try:
            apply_synthetic_opening_depth(opening, normal, str(opening.get("cgml3_feature") or ""), slots)
        finally:   # it refuses a degenerate opening after the first new material
            build.created += [m for m in slots if m not in before]


class GmlSource:
    """One CityGML document of a load and what ``build_feature`` looks up while its features are built.
    ``data``: the content of ``path`` when the caller already holds it (a Browse fragment); the file is not opened then.
    ``root``: the collection the features go into, default one named after ``path``. ``schema``: default from the file."""

    def __init__(self, path: str, *, data: bytes | None = None, schema: str = "", import_appearance: bool = True,
                 filters: bp.ImportFilters | None = None, root=None, max_mb: float | None = None,
                 max_features: int | None = None):
        self.path, self.data, self.schema, self.import_appearance = path, data, schema, import_appearance
        self.filters, self.root = filters, root
        self.max_mb = LOAD_ALL_MAX_MB if max_mb is None else max_mb
        self.max_features = LOAD_ALL_MAX_FEATURES if max_features is None else max_features
        self.notices, self.groups, self.error = [], [], None
        self.geometry_cache, self.implicit_meshes, self.id_to_obj = {}, {}, {}
        self.matcolor_by_surface_id, self.ptex_by_ring, self.poly_to_image = {}, {}, {}
        self.ptex_by_poly, self.uv_start_by_ring, self.gtex_by_poly = {}, {}, {}
        self.diag_totals, self.diag_warnings = AppearanceDiagnosticsCounters(), DeduplicatedWarnings()
        self.unknown_subtypes = new_unknown_subtype_summary()

    # --- the four parts of build_steps: main thread, worker thread, main thread, worker thread
    def start(self, build: SceneBuild) -> None:
        self.build, self.options = build, bpy.context.scene.cgml3
        self.v = _Versioned(self.schema or _schema_of(self.path, self.data))
        if self.filters is None:
            self.filters = import_filters(self.v, self.options)
        size = len(self.data) if self.data is not None else os.path.getsize(self.path)
        text = size_notice(size / (1024 * 1024), float(self.options.import_streaming_threshold_mb), self.max_mb)
        if text:
            print("[CityGML Builder] " + text)
            self.notices.append(text)

    def read(self) -> None:
        self.read_roots()
        gr.horizontal_epsg(self.crs)   # imports pyproj (0.2 s the first time) here and not on the main thread
        self.skip, self.reasons = bp.skipped_features(self.roots, self.v.schema, self.filters)
        # a child kept below a filtered-out root is not counted
        check_feature_count(sum(1 for r in self.roots if id(r) not in self.skip and self.filters.passes(r)),
                            self.max_features)
        if self.reasons:
            self.notices.append(bp.scope_notice(self.reasons))
            print("[CityGML Builder] " + self.notices[-1])

    def read_roots(self) -> None:
        from lxml import etree as ET
        parser = ET.XMLParser(huge_tree=True, remove_blank_text=False)
        self.xml = (ET.fromstring(self.data, parser=parser) if self.data is not None
                    else ET.parse(self.path, parser=parser).getroot())
        self.data = None
        self.roots = read_document(self.xml, warnings=[], report=[], upgrade=False, envelopes=bool(self.filters.bbox))
        imp = self.v.imp
        self.default_srs = self.xml.get("srsName") or ""
        envelope_srs, _lower = imp._get_envelope_srs_and_corners(self.xml)
        self.z_epsg = _vertical_epsg(imp, envelope_srs or self.default_srs)
        self.origin, self.crs = imp._determine_file_origin_and_crs(self.xml)
        self.shell_ids = shell_polygon_ids(self.xml) if self.v.schema == "3.0" else None
        if self.import_appearance:
            self._read_appearance(self.v.app)

    def _read_appearance(self, app) -> None:
        if any(isinstance(el.tag, str) and el.tag.endswith("Appearance") for el in self.xml.iter()):
            self.matcolor_by_surface_id = app.parse_x3d_materials(self.xml)
            textures = app.parse_parameterized_textures(self.xml, self.path)
            self.ptex_by_ring, self.poly_to_image, self.ptex_by_poly = textures[:3]
            self.uv_start_by_ring = textures[3] if len(textures) > 3 else {}
            self.gtex_by_poly = app.parse_georeferenced_textures(self.xml, self.path)
        try:
            (Path(self.path).parent / "Appearance").mkdir(parents=True, exist_ok=True)
        except Exception:
            pass

    def place(self) -> None:
        if not getattr(self.options, "import_local", False):
            gr.check_crs(self.crs)
        self.ref_origin = _plan_world(self.build, self.origin, self.crs, self.z_epsg)

    def plan(self) -> None:
        plan = bp.plan_document(self.roots, self.ref_origin, self.default_srs, schema=self.v.schema,
                                filters=self.filters, shell_ids=self.shell_ids, skip=self.skip)
        self.edges, self.total, self.planned = plan.edges, plan.total, len(plan.features)
        types = {p.gml_id: p.feature_type for p in plan.features}
        # an empty owner object keeps the id of a Building made of parts and of a Road (Railway, ...) whose
        # geometry is all in its TrafficAreas / Sections (CityGML 2.0, CityJSON)
        self.part_owners = {parent for parent, child, _kind in plan.edges
                            if types.get(child) == "BuildingPart" or types.get(parent) in bp.TRANSPORT_TOP_TYPES}
        self.owner_of = {child_id: parent_id for parent_id, child_id, _kind in plan.edges}
        self.crs_by_id = self.feature_crs_ids([p.gml_id for p in plan.features])
        self.groups = [(top, list(group)) for top, group in
                       itertools.groupby(plan.features, key=lambda p: self.top_of(p.gml_id))]

    def feature_crs_ids(self, ids) -> dict:
        from ..shared.citygml_reader import document_ids
        elements, out = document_ids(self.xml), {}
        for feat_id in ids:
            try:
                out[feat_id] = self.v.imp._infer_feature_crs(elements[feat_id])
            except Exception:
                pass
        return out

    def feature_crs(self, feat_id: str) -> str:
        return self.crs_by_id.get(feat_id, "Unknown CRS")

    def top_of(self, feat_id: str) -> str:
        seen = set()
        while feat_id in self.owner_of and feat_id not in seen:   # a file with repeated ids can hold a loop
            seen.add(feat_id)
            feat_id = self.owner_of[feat_id]
        return feat_id

    # --- main thread, one step per top-level feature
    def features(self):
        """Build the features; yields after each top-level one."""
        from ..shared.facade_placement import DegenerateOpening
        if self.root is None:
            name = f"{self.v.collection_prefix}:{Path(self.path).stem}"
            self.root = (bpy.data.collections.get(name)
                         or self.build.collection(name, bpy.context.scene.collection))
        # a feature that fails goes with its whole building: a half-built one would be exported as if complete
        built, failed = 0, {}
        for top, payloads in self.groups:
            mark, n = self.build.mark(), 0
            if top not in failed:
                try:
                    for payload in payloads:
                        n += build_feature(payload, self) is not None
                    built += n
                except Exception as exc:
                    if not failed and not isinstance(exc, DegenerateOpening):   # a refusal, not a bug
                        traceback.print_exc()
                    failed[top] = str(exc) or type(exc).__name__
                    gone = self.build.roll_back(mark)
                    for name in ("id_to_obj", "geometry_cache", "implicit_meshes"):   # what later features look up
                        setattr(self, name, {k: b for k, b in getattr(self, name).items() if b not in gone})
            yield
        if failed:
            self.notices.append(f"{len(failed)} feature(s) could not be built and were removed again, with their parts: "
                                + "; ".join(f"{gid} ({why})" for gid, why in list(failed.items())[:5])
                                + (" ..." if len(failed) > 5 else ""))
            if not built:
                raise ImportNotSupported(self.notices.pop())
        if not built and self.skip:
            raise ImportNotSupported(bp.scope_notice(self.reasons))

        # a feature without geometry (a Section, a TrafficSpace) builds no object: its children hang below
        # the nearest ancestor that has one (the old importer leaves them unparented)
        for parent_id, child_id, _kind in self.edges:
            if self.top_of(parent_id) in failed:
                continue
            while parent_id not in self.id_to_obj and parent_id in self.owner_of:
                parent_id = self.owner_of[parent_id]
            parent_obj, child_obj = self.id_to_obj.get(parent_id), self.id_to_obj.get(child_id)
            if parent_obj is None or child_obj is None or parent_obj is child_obj:
                continue
            _parent_keep_world(self.build, child_obj, parent_obj)
            child_obj["cgml_parent_id"] = parent_id
        self.build.at_commit.append(lambda: self._committed(built))
        self.v.imp._finalize_appearance_diagnostics(
            self.diag_totals, self.diag_warnings, self.unknown_subtypes, label=f"CityGML{self.v.schema[0]}")
        print(f"[CityGML Builder] built {built} feature(s) from the IR")

    def _committed(self, built: int) -> None:
        if self.build.created:   # else ``commit_build`` removed the collection
            self.v.imp._disable_inline_subfeature_collections(self.root)
        scene = bpy.context.scene.cgml3
        scene.last_import_total = self.total
        scene.last_import_imported = built
        scene.last_import_filtered = self.total - self.planned

    def landed(self):
        """Steps after the commit; returns the texts of what was not loaded (``ImportSummary.not_loaded``)."""
        return ()
        yield


def _vertical_epsg(imp, srs) -> str:
    try:
        return imp._extract_vertical_epsg(srs or "")
    except Exception:
        return ""


def _schema_of(path: str, data: bytes | None) -> str:
    """The builder schema of a CityGML file (a 1.0 file is read like 2.0)."""
    from ..ops.validate_auto import detect_version_from_file
    from ..shared.citygml_sniff import HEADER_BYTES, version_from_bytes
    if data is None:
        version, text = detect_version_from_file(path)
    else:
        version, text = version_from_bytes(data[:HEADER_BYTES]), "no CityGML version found"
    schema = {'2.0': '2.0', '3.0': '3.0', '1.0': '2.0'}.get(version)
    if schema is None:
        raise ImportNotSupported(f"Not a CityGML 2.0 or 3.0 file ({text})")
    print(f"[CityGML Import] CityGML {version} - shared builder, schema {schema}")
    return schema


class CityJsonSource(GmlSource):
    """A CityJSON 2.0/1.1 file (CJ-02): ``cityjson_reader`` -> IR (a CityGML 3.0 document) -> the same builder as GML.
    ``lod``: the LoD text to load ("2.2"); a building without it is left out and counted. ``doc`` (CJ-05, Browse first):
    the document to build, already in memory; ``path`` then only names the collection. ``origin``: the session origin
    of the whole file instead of one computed from ``doc``."""

    def __init__(self, path: str, *, lod: str | None = None, doc: dict | None = None, origin=None, **kw):
        super().__init__(path, schema="3.0", import_appearance=False, data=None if doc is None else b"", **kw)
        self.lod, self.doc, self.fixed_origin = lod, doc, origin
        self.browsed = doc is not None   # Browse first hands over the picked part of the file

    def read_roots(self) -> None:
        import json
        from ..shared import cityjson_open as co
        from ..shared import cityjson_reader as cj
        try:
            if self.doc is None:
                self.doc = cj.load(self.path)
            warnings, skipped = [], []
            roots = cj.read_document(self.doc, warnings, skipped, lod=self.lod)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ImportNotSupported(damaged_text(exc)) from exc
        except cj.CityJSONError as exc:
            raise ImportNotSupported(f"Not a readable CityJSON file: {exc}") from exc
        for w in warnings:
            print("[CityJSON Reader] " + w)
        self.roots, self.missing = co.with_geometry(roots)
        if self.missing:
            self.notices.append(co.missing_lod_notice(self.lod, self.missing))
        self.counts = co.skipped_counts(skipped)
        if self.counts:
            self.notices.append(bp.scope_notice([f"{n} {kind}" for kind, n in self.counts.items()]))
        reference_system, origin = co.georeference(self.doc)
        self.origin = origin if self.fixed_origin is None else tuple(float(c) for c in self.fixed_origin)
        self.crs = self.v.imp._normalize_epsg(reference_system) if reference_system else "Unknown CRS"
        self.z_epsg = _vertical_epsg(self.v.imp, reference_system)
        self.default_srs, self.shell_ids = "", None

    def feature_crs_ids(self, ids) -> dict:
        return {}   # CityJSON has no per-feature CRS: the World holds it (a GML feature without srsName gets none either)

    def landed(self):
        """Tag the top-level buildings with their source file and fingerprint (CJ-06: save into the source finds the
        changed ones); buildings only: roads and furniture, CJ-07, are not merged into the source file."""
        from ..ops.commit_citydb import cityjson_fingerprint
        from ..shared import cityjson_open as co
        from ..shared import cityjson_reader as cj
        from ..shared.cityjson_merge import file_stat
        from ..shared.export_scope import top_level_feature_objects
        from ..shared.object_helpers import children_map
        unloaded = co.unloaded_lods(self.doc, self.lod)
        not_loaded = co.not_loaded_items(self.counts, unloaded, self.lod, self.missing)
        if not self.build.created:
            return not_loaded
        world = gr.georef_world()
        world[co.SOURCE_FORMAT_KEY] = "CityJSON"
        ids = {r.gml_id: str(r.extra.get("cgml3_cityjson_id") or r.gml_id) for r in self.roots
               if r.feature_type in cj.BUILDING_TYPES}
        path, mine, loaded, kids = os.path.abspath(self.path), set(self.build.created), {}, children_map()
        bpy.context.view_layer.update()   # matrix_world of the new objects
        for gid, obj in top_level_feature_objects(bpy.context.scene).items():
            if gid in ids and obj in mine:
                obj[co.SOURCE_PROP] = path
                obj[co.FINGERPRINT_PROP] = cityjson_fingerprint(obj, kids)
                loaded[gid] = ids[gid]
                yield progress(len(loaded), len(ids), "buildings checked in")
        # CJ-03: a CityJSON export never overwrites its source; it notes when only part of it was loaded
        co.remember_source(world, self.path, partial=self.browsed or bool(unloaded or self.missing or self.counts),
                           loaded=loaded, stat=file_stat(self.path))
        return not_loaded


def build_steps(job, build: SceneBuild, sources, skip=()):
    """The steps of ``job`` that build ``sources`` into ``build``; the caller commits. A source that fails with one of
    the exception types ``skip`` is left out and keeps it in ``error``; any other failure ends the load. Raises
    ``ImportTooLarge`` (too many MB: nothing is read; too many features: nothing is built) or ``ImportNotSupported``."""
    def each(method, *args):
        for source in sources:
            if source.error is None and not job.cancelled():
                try:
                    getattr(source, method)(*args)
                except skip as exc:
                    source.error = exc

    job.set_progress(0, 0, "reading the file")
    each("start", build)
    yield in_thread(each, "read")
    each("place")
    yield in_thread(each, "plan")
    groups = [g for s in sources for g in s.groups]
    noun = "buildings" if all(g[1][0].feature_type == "Building" for g in groups) else "city objects"
    done = 0
    for source in sources:
        if source.error is not None:
            continue
        mark, before = build.mark(), done
        try:
            for _ in source.features():
                done += 1
                yield progress(done, len(groups), noun)
        except skip as exc:
            source.error = exc
            build.roll_back(mark)
            done = before + len(source.groups)


def commit_build(build: SceneBuild) -> None:
    """``build.commit()``; a load that made no object leaves no empty collection and no World keys."""
    if not build.has_objects():
        build.roll_back()
        build.world = None
    build.commit()


def open_steps(job, source, *, frame: bool, warnings=()):
    """The steps of ``job`` that open one whole file and tell its result."""
    from .import_landing import finish_import
    with SceneBuild() as build:
        yield from build_steps(job, build, [source])
        yield last_step("adding to the scene")
        commit_build(build)
        yield progress(0, 0, "adding to the scene")
        not_loaded = yield from source.landed()
        level, message, _summary = finish_import(bpy.context, build, frame=frame,
                                                 warnings=[*warnings, *source.notices], not_loaded=not_loaded,
                                                 file=os.path.basename(source.path),
                                                 filtered=source.filters.active or bool(getattr(source, "missing", None)))
    job.result(level, message)


def _build_now(source):
    """``source`` in the scene when this returns, without the landing of ``open_steps`` (tests, benchmarks)."""
    left = []

    def steps(job):
        with SceneBuild() as build:
            yield from build_steps(job, build, [source])
            build.commit()
            left.extend((yield from source.landed()))
    run(Job(f"Opening {Path(source.path).name}", steps, undo=False))
    return left


def import_with_builder(filepath: str, _context=None, **kw) -> list:
    """Build a CityGML file now (``GmlSource`` takes ``kw``); returns the notices for the user."""
    source = GmlSource(filepath, **kw)
    _build_now(source)
    return source.notices


def import_cityjson_with_builder(filepath: str, _context=None, **kw):
    """Build a CityJSON file now (``CityJsonSource`` takes ``kw``): ``(notices, not_loaded)``."""
    source = CityJsonSource(filepath, **kw)
    return source.notices, _build_now(source)
