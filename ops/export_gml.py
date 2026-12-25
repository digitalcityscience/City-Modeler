# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
# ops/export_gml.py
"""The scene as a CityGML file, as the first part of a job (``common.background_job``).

``write_gml_steps`` writes into the job's folder, one building per step; what every export, check, commit and update
does with the file comes after its ``yield from``. Nothing in the scene is changed for it: selection, origin and
options are passed as values. ``new_ids`` takes back the ``gml_id`` of objects that had none when the job does not end
well. A file for the user is ``publish``ed at the very end, so a cancelled or failed export leaves the target alone.
"""
from __future__ import annotations

import mimetypes
import os
import shutil
from contextlib import contextmanager
from types import SimpleNamespace

import bpy

from ..common import background_job
from ..shared import export_scope, target_file


def options(op=None, **over) -> SimpleNamespace:
    """The export options of ``op`` as plain values (the operator is gone while its job runs), without one the defaults
    of Export CityGML. ``textures`` and ``xsd`` are the Save tab's unless they are given."""
    if op is None:
        rna = bpy.ops.cgml3.export_gml_file.get_rna_type()
        over = {"citygml_version": '3.0', **over}
    else:
        rna = op.properties.bl_rna
    vals = {p.identifier: getattr(op, p.identifier) if op is not None else p.default for p in rna.properties
            if p.identifier != "rna_type" and hasattr(p, "default") and not getattr(p, "is_array", False)}
    props = bpy.context.scene.cgml3
    return SimpleNamespace(**{**vals, "textures": props.export_textures, "xsd": props.xsd_validate, **over})


@contextmanager
def new_ids(keep=True):
    """A list for ``write_gml_steps``; the ``gml_id``s given to its objects are removed again after an error or Esc, and
    always without ``keep``."""
    made: list = []
    try:
        yield made
    except BaseException:
        keep = False
        raise
    finally:
        if made and not keep:   # by uid: the objects themselves may be gone after a wait in which the user went on working
            uids = set(made)
            for obj in bpy.data.objects:
                if obj.session_uid in uids:
                    obj.pop("gml_id", None)


def _writer(version, cancelled):
    from .browse_citydb import start_precompile, wait_precompile
    mimetypes.guess_type("")   # its first call reads the Windows registry, 0.15 s: not on the main thread
    package = "io_v2" if version == '2.0' else "io"
    # one compile() of the exporter holds the GIL for 0.14 s: after an install another process does it
    wait_precompile(start_precompile((f"{package}.writer.exporter",), (package,)), cancelled)
    if version == '2.0':
        from ..io_v2.writer.exporter import export_steps
    else:
        from ..io.writer.exporter import export_steps
    return export_steps


def write_gml_steps(job, opt, out, ids, *, target="file", selected=None, record=True):
    """Write ``opt.scope`` of the scene to ``out`` (in the job's folder). Returns the export's record, not stored on the
    scene yet. ``ids``: from ``new_ids``. ``selected``: these objects with what belongs to them, instead of the scope.
    ``record=False``: without the record, which reads the whole scene; returns what ``record_steps`` needs to make it.
    Raises ``ValueError`` when the scope is refused."""
    from .. import _export_types
    ctx, scene = bpy.context, job.scene()
    if selected is None:
        selected = export_scope.scope_objects(ctx.view_layer, scene, opt.scope, opt.scope_gml_ids)
    # the first import of a session takes almost a second
    export_steps = yield background_job.in_thread(_writer, opt.citygml_version, job.cancelled)
    print(f"[CityGML] exporter={export_steps.__module__}")
    skipped, more = [], {}
    if hasattr(opt, "unclassified_surface_type"):  # not an option of Export to 3DCityDB
        more["unclassified_surface_type"] = opt.unclassified_surface_type
    yield from export_steps(
        out, ctx, opt.srs_name, opt.feature_type_prop,
        export_ptx=opt.textures, export_gtx=opt.textures,
        use_inner_outer_script=opt.use_inner_outer_script,
        autofill_new_surfaces=opt.autofill_new_surfaces,
        split_wall_roof_surfaces=opt.split_wall_roof_surfaces,
        write_lod_solid_refs=opt.write_lod_solid_refs,
        export_types=_export_types(opt),
        geometry_skipped=skipped,
        selected=selected,
        offset=None if opt.write_offset_back else (0.0, 0.0, 0.0),
        check_rules=opt.xsd,
        new_ids=ids,
        **more)
    if not record:
        return skipped
    return (yield from record_steps(scene, out, opt, skipped, target))


def record_steps(scene, out, opt, skipped, target="file"):
    """The export's record of the written ``out``."""
    from ..shared.attribute_utils import features_without_function
    written = yield background_job.in_thread(export_scope.written_feature_ids, out)
    rec = export_scope.export_record(scene, out, opt.citygml_version, opt.scope, target, skipped, written)
    # B47: no fabricated bldg:function; say which buildings went out without one
    rec["no_function"] = features_without_function(o for o in scene.objects if o.visible_get())
    if target == "file":
        _note_textures(scene, rec, opt)
    print(f"[CityGML] {export_scope.summary(rec)}")
    return rec


def _note_textures(scene, rec, opt) -> None:
    """The textures the file does not have, by choice (Save tab) or because an image is gone."""
    from ..shared.writer_texio import missing_textures, no_image_text, textured_features
    here = set(rec["written"])
    if opt.textures:
        rec["no_image"] = [name for gid, name in missing_textures(scene).items() if gid in here]
        note = no_image_text(rec["no_image"])
    else:
        n = len(here & set(textured_features(scene)))
        note = f"Textures of {n} building{'s' if n != 1 else ''} not written ('Export textures' is off)" if n else ""
    if note:
        rec["notes"] = [note]


def preflight() -> None:
    """CAC-P3.3: ``ValueError`` when records and objects disagree (no-op with the experimental authoring core off)."""
    from ..shared.authoring_core.blender.consistency_view import export_preflight
    errors: list = []
    if export_preflight(report=lambda _level, text: errors.append(text)):
        raise ValueError("; ".join(errors))


def normalize_lods(job, opt) -> None:
    if not opt.normalize_mixed_lods:
        return
    from ..shared.lod_helpers import normalize_scene_top_level_lods
    done = normalize_scene_top_level_lods(job.scene())["normalized"]
    if done:
        job.changed = job.undo = True   # an edit of the scene the user asked for: it stays, with an undo step
        print(f"[CityGML] Normalized mixed LoDs for {len(done)} top-level object(s) before export")


def publish(src, path) -> None:
    """Copy the finished ``src`` with its ``appearance`` images to ``path``; an old file there is replaced in one go."""
    folder, images = os.path.dirname(path), os.path.join(os.path.dirname(src), "appearance")
    part = target_file.part_path(path)
    try:
        os.makedirs(folder, exist_ok=True)
        if os.path.isdir(images):
            shutil.copytree(images, os.path.join(folder, "appearance"), dirs_exist_ok=True)
        shutil.copyfile(src, part)
        os.replace(part, path)
    except OSError as exc:
        raise background_job.JobFailed(target_file.error_text(exc, path)) from exc
    finally:
        if os.path.exists(part):
            os.remove(part)


def xsd_steps(job, out, opt, rec, free=True):
    """Check the written ``out`` against the schema; what is wrong is a warning in ``rec``, not a failure."""
    from .. import _validate_citygml
    from ..shared.export_helpers import log_text_to_blender
    job.set_progress(0, 0, "checking the file format")
    try:
        problem, _warning, log = yield background_job.in_thread(_validate_citygml, out, True, False, free=free)
    except Exception as exc:  # noqa: BLE001
        problem, log = f"Validation failed: {exc}", None
    print(f"[CityGML {opt.citygml_version}] Validation: {problem or log}")
    if log or problem:
        rec["xsd_log"] = log_text_to_blender("citygml_xsd_check", log or problem)
    rec["xsd"], rec["xsd_problem"] = ("invalid", problem) if problem else ("valid", "")


def xsd_warning(rec) -> str:
    return f"format warning (see Text Editor > {rec['xsd_log']})" if rec["xsd"] == "invalid" else ""


def file_steps(job, path, opt):
    """Export CityGML to ``path``; returns the record, also in ``scene["cgml_last_export"]``."""
    with new_ids() as ids:
        normalize_lods(job, opt)
        preflight()
        out = os.path.join(job.temp_dir(), "export.gml")   # short: the user's name may be long
        rec = yield from write_gml_steps(job, opt, out, ids)
        rec["path"] = path
        if opt.xsd:
            yield from xsd_steps(job, out, opt, rec)
        scene = job.scene()
        yield background_job.last_step("writing the file")
        yield background_job.in_thread(publish, out, path)
        export_scope.store_record(scene, rec)
    return rec


@contextmanager
def told(job, path, what, asked, prefix=""):
    """An export that fails says why: in the Save tab when the person started it from its dialog (``asked``), else as
    the operator's error."""
    from ..ui import export_result
    try:
        yield
    except background_job.JobCancelled:
        raise
    except Exception as exc:
        refused = isinstance(exc, (ValueError, background_job.JobFailed))
        reason = str(exc) if refused else background_job.unexpected("export_error", exc)
        job.result(*export_result.failed(bpy.context.scene, path, prefix + reason, what, asked))
        raise background_job.JobFailed(reason) from exc


def run_now(title, steps):
    """Drive the generator ``steps(job)`` to its end inside this call and return its result; its error is raised here."""
    result = []

    def body(job):
        try:
            result.append((yield from steps(job)))
        except Exception as exc:
            raise background_job.JobFailed(str(exc)) from exc
    try:
        background_job.run(background_job.Job(title, body, undo=False))
    except background_job.JobFailed as exc:
        raise (exc.__cause__ or exc)
    return result[0]
