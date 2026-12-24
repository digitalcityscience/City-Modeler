# Blender Plugin: City Modeler
# Year: 2026
# ui/export_result.py
"""What the last export did, or why it did not happen, in the Save tab; and the check shown in the file dialog
before saving. An operator error is a small popup that is gone with the next mouse move, so an export the user
started from the dialog leaves its message here instead."""
import json
import os
from array import array

import bpy
from bpy.types import Operator

from ..shared import cjval, export_scope
from .citydb_panel import _label_wrapped

PROBLEM_KEY = "cgml_export_problem"
SHOWN_KEY = "cgml_export_shown"   # path of the export the user made (checks and database uploads export too)


def _redraw() -> None:
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            area.tag_redraw()


def failed(op, scene, path, message, what) -> set:
    """The export wrote nothing: keep ``message`` for the Save tab. A script gets the operator error as before;
    after the file dialog it is a status bar line, the box is the message."""
    if getattr(op, "asked", False):
        scene[PROBLEM_KEY] = json.dumps({"path": path, "message": message})
        op.report({'WARNING'}, f"{what} cancelled: see the Save tab")
        bpy.context.window_manager.cgml_panel_tab = 'SAVE'
        _redraw()
    else:
        op.report({'ERROR'}, f"{what} cancelled: {message}")
    return {'CANCELLED'}


def done(op, scene, path) -> None:
    """The file is written: the Save tab shows its record (``cgml_last_export``) when the user made it."""
    if getattr(op, "asked", False):
        scene.pop(PROBLEM_KEY, None)
        scene[SHOWN_KEY] = path
        _redraw()


def faces_without_area(scene) -> dict:
    """``{feature id: n}`` of the faces the writer will leave out (``writer_geometry.skip_collapsed``)."""
    from ..shared.writer_geometry import validate_ring
    out = {}
    for o in scene.objects:
        if o.type != 'MESH' or not o.data.polygons or not o.visible_get() or export_scope.is_plain_blender_object(o):
            continue
        faces = o.data.polygons
        areas = array('f', bytes(4 * len(faces)))
        faces.foreach_get("area", areas)
        if min(areas) > 1e-4:   # shortcut: local area, an object scaled down more than 10x is only seen by the writer
            continue
        mw, verts = o.matrix_world, o.data.vertices
        n = sum(1 for i, a in enumerate(areas) if a <= 1e-4
                and not validate_ring([tuple(mw @ verts[v].co) for v in faces[i].vertices]).valid)
        if n:
            owner = o
            while owner.parent and str(owner.get("cgml3_feature") or "") not in ("Building", "BuildingPart"):
                owner = owner.parent
            gid = str(owner.get("gml_id") or owner.name)
            out[gid] = out.get(gid, 0) + n
    return out


def draw_check(layout, context, found, source_name=""):
    """In the file dialog, before anything is written. ``found``: ``faces_without_area``; ``source_name``: the chosen
    name when it is the CityJSON file the scene was opened from."""
    box = layout.box()
    box.label(text="Check before export", icon='VIEWZOOM')
    if source_name:
        warn = box.column()
        warn.alert = True   # only counts for what is drawn after it
        _label_wrapped(warn, context, f"{source_name} is the file this scene was opened from. Choose another name, "
                       "or use 'Save into' in the Save tab.", icon='ERROR')
    if found:
        _label_wrapped(box, context, f"{sum(found.values())} polygon(s) without area in {len(found)} building(s). They "
                       "are no surfaces (corners coincide), so they are left out; everything else is written.",
                       icon='INFO')
    else:
        box.label(text="No polygon without area", icon='CHECKMARK')


def draw_result(layout, context):
    """The box under the export button in the Save tab."""
    scene = context.scene
    raw = scene.get(PROBLEM_KEY)
    if raw:
        p = json.loads(raw)
        box = layout.box()
        row = box.row()
        row.alert = True
        row.label(text=f"Not exported: {os.path.basename(p['path'])}", icon='CANCEL')
        row.operator("cgml.clear_export_result", text="", icon='X', emboss=False)
        _label_wrapped(box, context, p["message"])
        return
    rec = export_scope.last_export(scene)
    if not rec or rec["path"] != scene.get(SHOWN_KEY):
        return
    box = layout.box()
    row = box.row()
    row.label(text=f"Exported: {os.path.basename(rec['path'])}", icon='CHECKMARK')
    row.operator("cgml.clear_export_result", text="", icon='X', emboss=False)
    _label_wrapped(box, context, f"{rec['written_count']} feature(s) written"
                   + (f", {rec['skipped_count']} not written" if rec["skipped_count"] else ""))
    if rec.get("geometry_skipped"):
        _label_wrapped(box, context, export_scope.skipped_text(rec["geometry_skipped"]), icon='INFO')
        box.operator("cgml.list_left_out", icon='VIEWZOOM')
    for note in rec.get("notes") or ():
        _label_wrapped(box, context, note, icon='INFO')
    state = rec.get("cjval")
    if state:
        icon = {cjval.VALID: 'CHECKMARK', cjval.NOT_RUN: 'INFO'}.get(state, 'ERROR')
        head = box.column()
        head.alert = state == cjval.INVALID
        _label_wrapped(head, context, f"CityJSON validator (cjval): {state}", icon=icon)
        for line in rec.get("cjval_lines") or ():
            _label_wrapped(box, context, line, icon='DOT')


class CGML_OT_list_left_out(Operator):
    """List the polygons the last export left out under Edit > Geometry Findings, where each can be shown and fixed"""
    bl_idname = "cgml.list_left_out"
    bl_label = "Show Them in Geometry Findings"

    def execute(self, context):
        from ..shared import agent_api, geometry_checks
        rec = export_scope.last_export(context.scene) or {}
        checks = geometry_checks.add_left_out({}, rec.get("geometry_skipped"))
        context.scene[agent_api.LAST_VALIDATION_KEY] = json.dumps(
            {"path": rec.get("path"), "buildings": agent_api.merge_validation(checks, None),
             "summary": geometry_checks.summary(checks), "citydoctor": None})
        context.window_manager.cgml_panel_tab = 'EDIT'
        return {'FINISHED'}


class CGML_OT_clear_export_result(Operator):
    """Close this message"""
    bl_idname = "cgml.clear_export_result"
    bl_label = "Close"

    def execute(self, context):
        for key in (PROBLEM_KEY, SHOWN_KEY):
            context.scene.pop(key, None)
        return {'FINISHED'}


operator_classes = (CGML_OT_list_left_out, CGML_OT_clear_export_result)
