"""CJ-03: CityJSON 2.0 / CityJSONSeq export of the scene (``cgml3.export_cityjson_file``).

K1 pivot (plan section 3.2): the scene is written by the CityGML 3.0 writer with the GML export's
own rules (``export_gml.write_gml_steps``: scope, export defaults, origin), read back by
``shared/citygml_reader`` (``pivot_steps``) and turned into CityJSON by ``shared/cityjson_writer``.
What only the scene knows (original CityJSON ids, LoD texts) is put back on the IR by gml:id.
Building, Transportation (CityJSON core profile, CJ-07) and CityFurniture; what the core profile
flattens or cannot hold is counted in the export record's notes, other features are counted, never
written. Save into the source file (CJ-06) is Building only.
"""
import json
import os
import re
import shutil
import time

import bpy
from bpy.props import BoolProperty, EnumProperty, IntProperty, StringProperty
from bpy.types import Operator

from ..common import background_job
from ..shared import cityjson_open as co
from ..shared import cityjson_writer as cw
from ..shared import cjval
from ..shared import export_scope
from ..shared import georef as gr
from ..shared.citygml_reader import read_document
from ..shared.cityjson_reader import CityJSONError
from ..shared.object_helpers import children_map
from ..shared.target_file import error_text
from . import export_gml

REFUSE_SOURCE = ("{name} is the CityJSON file this scene was opened from: buildings and LoDs that were "
                 "not loaded would be lost. Use \"Save into Source File\" in the Save tab to write the changes "
                 "back into it, or save to another file.")
PARTIAL_NOTE = "only the loaded geometry was written (the scene holds part of {names})"
FORMATS = (('CITYGML3', "CityGML 3.0", "The current version of the standard; every feature type of the scene"),
           ('CITYGML2', "CityGML 2.0", "For programs that do not read CityGML 3.0 yet"),
           ('CITYJSON', "CityJSON 2.0", "One JSON file: Building, Transportation (core profile) and CityFurniture"),
           ('CITYJSONSEQ', "CityJSONSeq", "CityJSON 2.0 with one line per feature (.city.jsonl), for large files"))


def scene_cityjson_keys(scene):
    """``(ids, lods, raws)`` the CityJSON open stored on the objects: gml_id -> original CityJSON id (K2),
    gml_id -> {"2": "2.2"} (K6), gml_id -> the null / list / object attributes CityGML has no type for."""
    ids, lods, raws = {}, {}, {}
    for o in scene.objects:
        gid = str(o.get("gml_id") or "")
        if not gid:
            continue
        if o.get("cgml3_cityjson_id"):
            ids[gid] = str(o["cgml3_cityjson_id"])
        for key, target in (("cgml3_cityjson_surface_ids", ids), ("cgml3_cityjson_lods", lods),
                            ("cgml3_cityjson_raw_attributes", raws)):
            raw = o.get(key)
            if not raw:
                continue
            try:
                data = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if target is ids:
                ids.update(data)
            else:
                target[gid] = data
    return ids, lods, raws


def pivot_steps(job, scope, gml_ids, ids, textures=None):
    """``(IR roots, GML export record)`` of what the CityGML 3.0 export writes for ``scope`` (K1). ``ids``: from
    ``export_gml.new_ids``. ``textures`` (a dict, or None: without): filled with the pivot's textures by ring id;
    their images go into ``appearance`` of the job's folder. Raises ``ValueError`` for a scope problem."""
    tmp = job.temp_dir()
    os.makedirs(os.path.join(tmp, "pivot"), exist_ok=True)
    path = os.path.join(tmp, "pivot", "pivot.gml")
    opt = export_gml.options(srs_name="", scope=scope, scope_gml_ids=",".join(gml_ids), textures=textures is not None)
    rec = yield from export_gml.write_gml_steps(job, opt, path, ids)
    keys = scene_cityjson_keys(job.scene())

    def read():
        try:
            from lxml import etree as ET
        except ImportError:
            import xml.etree.ElementTree as ET
        root = ET.parse(path).getroot()
        roots = read_document(root, upgrade=False)
        if textures is not None:
            textures.update(cw.gml_textures(root))
            for uri in {t[1] for t in textures.values()}:
                src = os.path.join(tmp, "pivot", uri)
                if os.path.isfile(src):
                    os.makedirs(os.path.dirname(os.path.join(tmp, uri)), exist_ok=True)
                    shutil.copy2(src, os.path.join(tmp, uri))
        cw.annotate(roots, *keys)
        return roots
    job.set_progress(0, 0, "converting to CityJSON")
    return (yield background_job.in_thread(read)), rec


def scene_to_ir(context, scope="SCENE", gml_ids=()):
    def steps(job):
        with export_gml.new_ids() as ids:
            return (yield from pivot_steps(job, scope, gml_ids, ids))
    return export_gml.run_now("Exporting CityJSON", steps)


def _scene_crs() -> str:
    w = gr.world()
    if w is None:
        return ""
    crs, z = str(w.get(gr.CRS) or ""), str(w.get(gr.Z_EPSG) or "")
    return f"{crs} {z}" if z and z not in crs else crs


def export_file(context, path, scope="SCENE", gml_ids=(), seq=False, precision=3, report=None) -> dict:
    """``export_steps`` to its end; ``report(levels, text)`` gets the buildings without a function."""
    rec = export_gml.run_now(f"Exporting {os.path.basename(path)}", lambda job: export_steps(
        job, path, scope, gml_ids, seq, precision, context.scene.cgml3.export_textures))
    if report and rec["no_function"]:
        report({'WARNING'}, export_scope.no_function_text(rec))
    return rec


def export_steps(job, path, scope, gml_ids, seq, precision, with_textures):
    """Write ``scope`` of the scene to ``path`` as CityJSON 2.0 (``seq``: CityJSONSeq). Returns the
    export record (also in ``scene["cgml_last_export"]``). Raises ``ValueError`` when refused (the
    scene's own CityJSON source, scope, no building) and ``CityJSONError`` when the self-check fails;
    the target is not touched then."""
    path = os.path.abspath(path)
    world = gr.world()
    if co.source_conflict(world, path):
        raise ValueError(REFUSE_SOURCE.format(name=os.path.basename(path)))
    export_gml.preflight()
    crs, partial = _scene_crs(), [os.path.basename(p) for p in co.partly_loaded(world)]
    textures = {} if with_textures else None
    with export_gml.new_ids() as ids:
        roots, rec3 = yield from pivot_steps(job, scope, export_scope.parse_ids(gml_ids), ids, textures)
        out = os.path.join(job.temp_dir(), "export" + os.path.splitext(path)[1])   # short: the user's name may be long

        def convert():
            doc, rep = cw.write_document(roots, crs, precision, textures)
            if not rep["written"]:
                raise ValueError("no Building, Road, Railway, Square or CityFurniture in the export scope: nothing "
                                 "written" + (f" (not written: {rep['not_written']})" if rep["not_written"] else ""))
            cw.save(out, doc, seq=seq)
            return rep
        rep = yield background_job.in_thread(convert)
        for w in rep["warnings"]:
            print(f"[CityJSON] {w}")
        job.set_progress(0, 0, "checking the CityJSON file")
        checked = yield background_job.in_thread(cjval.check_file, out, free=True)
        scene = job.scene()
        yield background_job.last_step("writing the file")
        yield background_job.in_thread(export_gml.publish, out, path)
    notes = rec3.get("notes", []) + cw.loss_notes(rep)      # CJ-07: what the core profile flattened, what has no core type
    if partial:
        notes.append(PARTIAL_NOTE.format(names=", ".join(partial)))
    kept = [r for r in roots if r.feature_type in cw.TOP_TYPES]
    skipped = rec3["skipped"] + [r.gml_id for r in roots if r.feature_type not in cw.TOP_TYPES]
    by_type = {}
    for r in kept:
        by_type[r.feature_type] = by_type.get(r.feature_type, 0) + 1
    rec = dict(rec3, path=path, version=f"CityJSON{'Seq' if seq else ''} {cw.VERSION}", format="CityJSON",
               time=time.strftime("%Y-%m-%dT%H:%M:%S"), written=rep["written"], written_count=len(kept),
               written_by_type=by_type, skipped=skipped, skipped_count=len(skipped),
               city_objects=rep["objects"], not_written=rep["not_written"], reduced=rep["reduced"],
               reduced_ids=rep["reduced_ids"], notes=notes,
               writer_warnings=len(rep["warnings"]), self_check="passed", **checked)
    export_scope.store_record(scene, rec)
    return rec


# -- CJ-06: save into the source file ------------------------------------------------------------

def source_changes(context, path) -> dict:
    """B84's classification (``citydb.changes.classify``) against one CityJSON source: ``changed`` /
    ``new`` / ``deleted`` / ``same`` gml_ids, ``ids`` (gml_id -> CityJSON id), ``loaded_lods``
    ({CityJSON id: [LoD texts]}) and ``not_written`` (new buildings when the scene has several sources:
    which file they belong to is not known). A loaded building missing from the scene (or with every
    surface deleted) is deleted; an unloaded one is no longer in the loaded set, so it is not."""
    from ..citydb.changes import CHANGED, DELETED, NEW, SYNCED, classify
    from .browse_gml import SOURCE_KIND_PROP
    from .commit_citydb import _CJ_SKIP_KEYS, fingerprint, is_shell
    srcs = co.sources(gr.world())
    key = co._key(path)
    loaded = dict((srcs.get(key) or {}).get("loaded") or {})
    scene = context.scene
    types = export_scope.top_level_features(scene)
    feats, ids, not_written, kids = {}, dict(loaded), [], children_map()
    for gid, obj in export_scope.top_level_feature_objects(scene).items():
        src = obj.get(co.SOURCE_PROP)
        mine = bool(src) and co._key(str(src)) == key
        if src and not mine:
            continue    # another CityJSON source's building
        if not mine:
            if types.get(gid) not in cw.ROOT_TYPES or obj.get(SOURCE_KIND_PROP) == "citydb":
                continue
            if len(srcs) != 1:
                not_written.append(gid)
                continue
        elif gid not in loaded:
            loaded[gid] = str(obj.get("cgml3_cityjson_id") or gid)
        if is_shell(obj, kids):
            continue    # every surface deleted: a deleted building (as B84)
        feats[gid] = (obj.name, mine and obj.get(co.FINGERPRINT_PROP) == fingerprint(obj, _CJ_SKIP_KEYS, kids))
        ids[gid] = str(obj.get("cgml3_cityjson_id") or gid)
    out = {k: [] for k in ("changed", "new", "deleted", "same")}
    names = {NEW: "new", CHANGED: "changed", DELETED: "deleted", SYNCED: "same"}
    for c in classify(feats, {g: 0 for g in loaded}):
        out[names[c.kind]].append(c.objectid)
    obj_ids, lods, _raws = scene_cityjson_keys(scene)
    out["loaded_lods"] = {obj_ids.get(g, g): sorted(set(m.values())) for g, m in lods.items()}
    # CJ-07: roads and furniture are opened and exported, but not merged into a source file
    other = sum(1 for t in types.values() if t in cw.TOP_TYPES and t not in cw.ROOT_TYPES)
    out.update(ids=ids, not_written=not_written, other=other)
    return out


def _source_record(path, ch, mrep, wrep, dry_run) -> dict:
    cj = ch["ids"]
    lists = {k: [cj[g] for g in ch[k]] for k in ("changed", "new", "deleted")}
    untouched = mrep.get("untouched_buildings", 0) if mrep else 0
    not_loaded = max(0, untouched - len(ch["same"]))
    notes = [f"{len(lists['changed'])} changed, {len(lists['new'])} new, {len(lists['deleted'])} deleted; kept as "
             f"in the file: {untouched} building(s) ({not_loaded} not loaded, {len(ch['same'])} unchanged), other "
             "modules, metadata, transform"] if mrep else ["no changes: the file was not touched"]
    kept_lods = (mrep or {}).get("kept_lods") or {}
    if kept_lods:
        notes.append("kept geometry of the changed buildings (not loaded): "
                     + ", ".join(f"LoD{t} {n}" for t, n in sorted(kept_lods.items())))
    lost = (mrep or {}).get("lost") or {}
    if lost:
        notes.append("lost on the changed buildings: " + ", ".join(f"{n} {k}" for k, n in sorted(lost.items())))
    notes += _scene_notes(ch) + cw.loss_notes(wrep)
    written = lists["changed"] + lists["new"]
    return {"path": path, "format": "CityJSON (source)", "version": f"{(mrep or {}).get('format', 'CityJSON')} 2.0",
            "scope": "SOURCE", "target": "file", "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "written": written, "written_count": len(written), "skipped": ch["not_written"],
            "skipped_count": len(ch["not_written"]), **lists, "changed_count": len(lists["changed"]),
            "new_count": len(lists["new"]), "deleted_count": len(lists["deleted"]), "same_count": len(ch["same"]),
            "untouched_buildings": untouched, "kept_not_loaded": not_loaded,
            "untouched_objects": (mrep or {}).get("untouched_objects", 0), "kept_lods": kept_lods, "lost": lost,
            "preserved": (mrep or {}).get("preserved") or {}, "not_written": wrep.get("not_written") or {},
            "writer_warnings": len(wrep.get("warnings") or ()), "notes": notes, "dry_run": bool(dry_run),
            "self_check": "passed" if mrep else "not run", "cjval": cjval.NOT_RUN}


def _source_entry(path) -> dict:
    """What the scene remembers about the CityJSON file it was opened from; ``ValueError`` when it cannot be saved."""
    name = os.path.basename(path)
    entry = co.sources(gr.world()).get(co._key(path))
    if entry is None:
        raise ValueError(f"{name} is not a CityJSON file this scene was opened from")
    if not os.path.isfile(path):
        raise ValueError(f"{name} no longer exists: export the scene to a file instead")
    if not entry.get("stat"):
        raise ValueError(f"{name} was opened before save into the source existed: open it again")
    return entry


def _scene_notes(ch) -> list:
    """What of the scene does not go into the source file."""
    notes = []
    if ch["not_written"]:
        notes.append(f"{len(ch['not_written'])} new building(s) not written: the scene has several CityJSON "
                     "sources (export them to their own file): " + ", ".join(ch["not_written"][:5]))
    if ch.get("other"):
        notes.append(f"{ch['other']} road / railway / square / city furniture object(s) of the scene are not "
                     "saved into the source file (buildings only): use Export for them")
    return notes


def save_source(context, path, dry_run=False, report=None) -> dict:
    """``save_steps`` to its end; ``report(levels, text)`` gets the buildings without a function."""
    rec = export_gml.run_now(f"Saving into {os.path.basename(path)}", lambda job: save_steps(job, path, dry_run))
    if report and rec.get("no_function"):
        report({'WARNING'}, export_scope.no_function_text(rec))
    return rec


def save_steps(job, path, dry_run=False):
    """Write the scene's changed, new and deleted buildings into the CityJSON file ``path`` they were
    opened from (``shared/cityjson_merge``); everything else in the file stays as it is. ``dry_run``:
    the record only, nothing written. Raises ``ValueError`` / ``CityJSONError``; the file is unchanged then."""
    from ..shared import cityjson_merge as cm
    from .commit_citydb import _CJ_SKIP_KEYS, fingerprint, remove_shells
    path = os.path.abspath(path)
    scene, world, entry = job.scene(), gr.world(), _source_entry(path)
    ch = source_changes(bpy.context, path)
    write_ids = ch["changed"] + ch["new"]
    if not (write_ids or ch["deleted"]):
        rec = _source_record(path, ch, None, {}, dry_run)
        if not dry_run:
            export_scope.store_record(scene, rec)
        return rec
    if not dry_run:
        export_gml.preflight()
    written, wrep, rec3 = {"type": "CityJSON", "version": cw.VERSION, "CityObjects": {}, "vertices": [],
                           "transform": {"scale": [1, 1, 1], "translate": [0, 0, 0]}}, {}, {}
    cj = ch["ids"]
    # no free wait: an edit made meanwhile would be stamped below as if it had been saved
    with export_gml.new_ids() as ids:
        if write_ids:
            roots, rec3 = yield from pivot_steps(job, "IDS", write_ids, ids,
                                                 {} if scene.cgml3.export_textures else None)
            written, wrep = yield background_job.in_thread(cw.write_document, roots, _scene_crs(), 3)
            missing = [g for g in write_ids if cj[g] not in written["CityObjects"]]
            if missing:
                raise ValueError(f"not written from the scene: {', '.join(missing)}")

        def merge():
            try:
                return cm.merge_file(path, written, changed=[cj[g] for g in ch["changed"]],
                                     new=[cj[g] for g in ch["new"]], deleted=[cj[g] for g in ch["deleted"]],
                                     loaded_lods=ch["loaded_lods"], expected_stat=entry["stat"], dry_run=dry_run)
            except OSError as exc:
                raise background_job.JobFailed(error_text(exc, path)) from exc
        if not dry_run:
            yield background_job.last_step("writing the file")
        mrep = yield background_job.in_thread(merge)
    for w in wrep.get("warnings") or ():
        print(f"[CityJSON] {w}")
    rec = _source_record(path, ch, mrep, wrep, dry_run)
    rec["geometry_skipped"], rec["no_function"] = rec3.get("geometry_skipped") or [], rec3.get("no_function") or []
    rec["notes"] += rec3.get("notes") or []
    if not dry_run:
        # the file now holds the scene's version: stamp it, track the new and deleted
        rec.update((yield background_job.in_thread(cjval.check_file, path)))
        bpy.context.view_layer.update()
        objs, kids = export_scope.top_level_feature_objects(scene), children_map()
        for gid in write_ids:
            objs[gid][co.SOURCE_PROP] = path
            objs[gid][co.FINGERPRINT_PROP] = fingerprint(objs[gid], _CJ_SKIP_KEYS, kids)
        co.track_loaded(world, path, add={g: cj[g] for g in write_ids}, remove=ch["deleted"], stat=mrep["stat"])
        remove_shells(scene, ch["deleted"])
        export_scope.store_record(scene, rec)
    return rec


_PREVIEW = {}   # path -> lines of the confirmation dialog


def source_dialog_lines(context, path) -> list:
    """What saving will change, from the change list alone (no export): losses are known, and listed in the Save tab,
    after saving."""
    path = os.path.abspath(path)
    _source_entry(path)
    ch = source_changes(context, path)
    n = {k: len(ch[k]) for k in ("changed", "new", "deleted", "same")}
    return [f"File: {path}",
            "{changed} changed, {new} new, {deleted} deleted, {same} unchanged building(s)".format(**n)
            if n["changed"] + n["new"] + n["deleted"] else "No changes: the file will not be touched",
            *_scene_notes(ch), "Everything else in the file stays as it is; the file is checked before it is replaced",
            "Anything that could not be kept is listed in the Save tab afterwards"]


class CGML3_OT_SaveCityJSONSource(background_job.JobOperator, Operator):
    bl_idname = "cgml3.save_cityjson_source"
    bl_label = "Save into Source File"
    bl_options = {'REGISTER'}
    bl_description = ("Write the changed, new and deleted buildings back into the CityJSON file they were opened "
                      "from; buildings and LoDs that were not loaded, other modules and metadata stay as they are")

    filepath: StringProperty(name="Source", subtype='FILE_PATH', options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, ctx):
        if background_job.refusal():
            cls.poll_message_set(background_job.refusal())
            return False
        return bool(co.sources(gr.world()))

    def _path(self):
        srcs = list(co.sources(gr.world()))
        return self.filepath or (srcs[0] if len(srcs) == 1 else "")

    def invoke(self, ctx, evt):
        path = self._path()
        if not path:
            self.report({'ERROR'}, "The scene has several CityJSON sources: use the button of the one to save")
            return {'CANCELLED'}
        background_job.leave_edit_mode()   # the question reads the meshes
        from ..ui import export_result
        self.asked = True
        try:
            _PREVIEW[path] = source_dialog_lines(ctx, path)
        except (ValueError, CityJSONError) as e:
            level, text = export_result.failed(ctx.scene, path, str(e), "Save into source", True)
            self.report({level}, text)
            return {'CANCELLED'}
        self.filepath = path
        return ctx.window_manager.invoke_props_dialog(self, width=520, title="Save into Source File",
                                                      confirm_text="Save")

    def draw(self, ctx):
        col = self.layout.column(align=True)
        for line in _PREVIEW.get(self.filepath) or [self.filepath]:
            col.label(text=line)

    def build_job(self, ctx):
        from ..ui import export_result
        path = self._path()
        if not path:
            self.report({'ERROR'}, "The scene has several CityJSON sources: name the one to save")
            return None
        _PREVIEW.pop(path, None)
        name, asked = os.path.basename(path), getattr(self, "asked", False)

        def steps(job):
            with export_gml.told(job, path, "Save into source", asked, prefix=f"{name} unchanged: "):
                rec = yield from save_steps(job, path)
            export_result.done(job.scene(), rec["path"], asked)
            texts = [export_scope.summary(rec), export_scope.no_function_text(rec)]
            job.result('WARNING' if rec["skipped"] or rec["lost"] or texts[1] else 'INFO', "; ".join(filter(None, texts)))
        return background_job.Job(f"Saving into {name}", steps, undo=False, object_mode=True, on_panel=asked)


def _format_get(wm):
    if "_cgml_export_format" in wm:
        return int(wm["_cgml_export_format"])
    w = gr.world()   # default: the format the scene was opened from
    if w is not None and w.get(co.SOURCE_FORMAT_KEY) == "CityJSON":
        return 2
    from .. import _detect_citygml_version_from_scene
    return 1 if _detect_citygml_version_from_scene() == "2.0" else 0


def _format_set(wm, value):
    wm["_cgml_export_format"] = int(value)


class CGML3_OT_ExportCityJSONFile(background_job.JobOperator, Operator):
    bl_idname = "cgml3.export_cityjson_file"
    bl_label = "Export CityJSON (File)"
    bl_options = {'REGISTER'}
    bl_description = ("Write the buildings, roads, railways, squares and city furniture of the scene as CityJSON "
                      "2.0 (or CityJSONSeq), through the CityGML 3.0 writer's rules. Sections, intersections and "
                      "traffic spaces are flattened into their road and counted in the summary; other feature "
                      "types are counted, not written")

    no_area = {}   # filled by invoke for the check in the file dialog
    filepath: StringProperty(name="Output File", subtype='FILE_PATH')
    filter_glob: StringProperty(default="*.json;*.jsonl", options={'HIDDEN'})
    sequence: BoolProperty(name="CityJSONSeq (.city.jsonl)", default=False,
                           description="One CityJSONFeature line per building after a header line")
    precision: IntProperty(name="Vertex Precision", default=3, min=0, max=9,
                           description="Decimals of the coordinates (3 = 1 mm)")
    scope: EnumProperty(
        name="Scope", description="Which features are written", default='SCENE',
        items=[('SCENE', 'Whole scene', 'Every visible feature of the scene, whatever is selected'),
               ('SELECTION', 'Selection', 'The selected features with their parts, installations and openings'),
               ('IDS', 'GML ids', 'The top-level features listed in GML ids')])
    scope_gml_ids: StringProperty(name="GML ids", default="",
                                  description="Comma-separated GML ids of top-level features (scope GML ids)")

    def draw(self, ctx):
        from ..ui.export_result import draw_check
        params = getattr(ctx.space_data, "params", None)   # the name typed in the file dialog
        target = os.path.join(os.fsdecode(params.directory), params.filename) if params else self.filepath
        draw_check(self.layout, ctx, self.no_area,
                   os.path.basename(target) if co.source_conflict(gr.world(), target) else "")
        col = self.layout.column()
        col.prop(self, "scope")
        if self.scope == 'IDS':
            col.prop(self, "scope_gml_ids")
        col.prop(self, "sequence")
        col.prop(self, "precision")

    def invoke(self, ctx, evt):
        # Blender hands the last file name back; the Format of the Save tab decides the extension
        ext = ".city.jsonl" if self.sequence else ".city.json"
        if not self.filepath.lower().endswith(ext[5:]):
            self.filepath = re.sub(r"(\.city)?\.jsonl?$", "", self.filepath or "export", flags=re.IGNORECASE) + ext
        self.scope = 'SELECTION' if ctx.selected_objects else 'SCENE'
        from ..ui.export_result import faces_without_area
        self.asked, self.no_area = True, faces_without_area(ctx.scene)
        ctx.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def build_job(self, ctx):
        from ..ui import export_result
        path = bpy.path.abspath(self.filepath)
        ext = ".jsonl" if self.sequence else ".json"
        if not path.lower().endswith(ext):
            path = path.rstrip(".") + (".city" if not path.lower().endswith(".city") else "") + ext
        args = (path, self.scope, self.scope_gml_ids, self.sequence, self.precision, ctx.scene.cgml3.export_textures)
        asked = getattr(self, "asked", False)

        def steps(job):
            with export_gml.told(job, path, "CityJSON Export", asked):
                rec = yield from export_steps(job, *args)
            export_result.done(bpy.context.scene, rec["path"], asked)
            texts = [f"CityJSON Export finished: {os.path.basename(path)} (file check: {rec['cjval']}): "
                     f"{export_scope.summary(rec)}", export_scope.no_function_text(rec)]
            job.result('WARNING' if rec["skipped"] or rec["notes"] or texts[1] else 'INFO',
                       "; ".join(filter(None, texts)))
        return background_job.Job(f"Exporting {os.path.basename(path)}", steps, undo=False, object_mode=True,
                                  on_panel=asked)


classes = (CGML3_OT_ExportCityJSONFile, CGML3_OT_SaveCityJSONSource)


def register():
    bpy.types.WindowManager.cgml_export_format = EnumProperty(
        name="Format", description="File format of Export", items=FORMATS, get=_format_get, set=_format_set)


def unregister():
    try:
        del bpy.types.WindowManager.cgml_export_format
    except AttributeError:
        pass
