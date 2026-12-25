# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
# common/import_landing.py
"""
Shared end of every import (file, DB, 3D Tiles): land the view on what was added
and build the one-line report.
"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import bpy

from ..shared.import_origin import FAR_FROM_ORIGIN_M, is_far_from_origin
from ..shared.import_summary import ImportSummary, count_root_features, format_summary
from ..shared.view_landing import land_on_objects
from .background_job import JobFailed, unexpected


def _root_collection(scene, new_objects):
    """Top-level scene collection that holds the imported objects."""
    if not new_objects:
        return None
    ptrs = {o.as_pointer() for o in new_objects}
    for coll in scene.collection.children:
        for o in coll.all_objects:
            if o.as_pointer() in ptrs:
                return coll
    return None


def _world_origin_and_crs(scene):
    from ..shared import georef as gr

    world = gr.world()  # not scene.world: the georeference lives only in "World"
    if world is None:
        return None, ""
    try:
        origin = None
        if gr.X_ORIGIN in world and gr.Y_ORIGIN in world:
            origin = (float(world[gr.X_ORIGIN]), float(world[gr.Y_ORIGIN]), float(world.get(gr.Z_ORIGIN, 0.0)))
        crs = str(world.get(gr.CRS, "") or "")
    except Exception:
        return None, ""
    if crs == "Unknown CRS":
        crs = ""
    return origin, crs


def _activate_first_feature(context, new_objects) -> None:
    """B13: the first imported feature becomes active, so "2 · Edit" shows its tools at once.

    Only the active object changes; the selection stays as it was, because
    the export scope is the selection.
    """
    layer_objects = context.view_layer.objects
    for o in new_objects:
        try:
            parent = o.parent
            if o.get("cgml3_feature") and not (parent is not None and parent.get("cgml3_feature")) \
                    and o.name in layer_objects:
                layer_objects.active = o
                return
        except ReferenceError:
            continue


def finish_import(context, build, *, frame: bool = True, warnings=(), not_loaded=(), file="", filtered=False):
    """Land on the objects of ``build`` (``SceneBuild``) and return ``(level, message, summary)``.

    ``file``: the name of a file opened whole, ``filtered``: its import filters are on; both for the text of a load
    without any feature. ``level`` is ``'INFO'`` or ``'WARNING'`` (no features, or warnings).
    """
    new_objects = build.new_objects()
    summary = ImportSummary(seconds=build.seconds, warnings=list(warnings), not_loaded=list(not_loaded),
                            file=file, filtered=filtered)
    summary.feature_counts = count_root_features(new_objects)
    summary.origin, summary.crs = _world_origin_and_crs(context.scene)

    landing = land_on_objects(
        context,
        new_objects,
        frame=frame,
        root_collection=_root_collection(context.scene, new_objects),
    )
    bounds = landing.get("bounds")
    if bounds is not None:
        cx = (bounds[0][0] + bounds[1][0]) / 2.0
        cy = (bounds[0][1] + bounds[1][1]) / 2.0
        if is_far_from_origin((cx, cy)):
            msg = (
                f"Imported data lies {((cx * cx + cy * cy) ** 0.5) / 1000.0:.0f} km from the scene origin "
                f"(> {FAR_FROM_ORIGIN_M / 1000.0:.0f} km); existing objects were not moved"
            )
            print(f"[CityGML Import] WARNING: {msg}")
            summary.warnings.append(msg)
    _activate_first_feature(context, new_objects)

    message = format_summary(summary)
    level = "WARNING" if (summary.feature_total == 0 or summary.warnings) else "INFO"
    print(f"[CityGML Import] {message}")
    return level, message, summary


def report_import_error(operator, exc: BaseException, log_prefix: str = "citygml_import_error") -> None:
    """One-line ERROR report; the traceback of an unexpected error goes to a Text block."""
    from ..shared.georef import CrsMismatch
    from ..shared.load_limits import ImportNotSupported, ImportTooLarge, damaged_text

    if isinstance(exc, CrsMismatch):  # a user decision, not a bug: no traceback
        operator.report({'ERROR'}, str(exc))
        return
    refused = isinstance(exc, (ImportNotSupported, ImportTooLarge))
    if isinstance(exc, SyntaxError):   # lxml's XMLSyntaxError
        why = damaged_text(exc)
    else:
        why = str(exc) if refused else unexpected(log_prefix, exc)
    try:
        # The importers open a progress bar that an exception leaves running.
        bpy.context.window_manager.progress_end()
    except Exception:
        pass
    operator.report({'ERROR'}, f"Import failed: {why}")


@contextmanager
def reported(job, log_prefix: str = "citygml_import_error"):
    """An error in the steps of an import ``job``: ``report_import_error`` words its result."""
    try:
        yield
    except JobFailed:
        raise
    except Exception as exc:
        report_import_error(SimpleNamespace(report=lambda level, text: job.result(next(iter(level)), text)), exc,
                            log_prefix)
        raise JobFailed(job.message) from exc
