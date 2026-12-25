# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Author: Virtual City Systems
# Year: 2026
"""B55: Check / Fix Planarity buttons (CityGML ``GE_P_NON_PLANAR``).

Scope: the selected objects' whole Buildings (or the object itself when it is
not in a Building), else every CityGML mesh in the scene. Fix runs only when the
user presses it (agent-readiness decision: repair on request)."""
from __future__ import annotations

import json

import bpy
from bpy.props import FloatProperty
from bpy.types import Operator

from ..common import background_job
from ..shared.planarity import DEFAULT_TOLERANCE_M, flatten_steps, non_planar_faces, write_flat
from ..shared.ring_opening_sync import building_ancestor


def _scope(context):
    if context.selected_objects:
        roots = {building_ancestor(o) or o for o in context.selected_objects}
        objs = {o for r in roots for o in (r, *r.children_recursive)}
    else:
        objs = set(context.scene.objects)
    return sorted((o for o in objs if o.type == 'MESH' and o.get("cgml3_feature") and o.mode != 'EDIT'),
                  key=lambda o: o.name)


class _Tolerance:
    tolerance: FloatProperty(name="Tolerance", default=DEFAULT_TOLERANCE_M, min=1e-5, max=1.0,
                             unit='LENGTH', precision=4,
                             description="Largest allowed distance of a vertex from its polygon's plane "
                                         "(CityDoctor default 1 cm)")


class CGML_OT_check_planarity(_Tolerance, Operator):
    """Find polygons whose vertices are not in one plane (selected Buildings, else the whole scene)"""
    bl_idname = "cgml.check_planarity"
    bl_label = "Check Planarity"
    bl_options = {'REGISTER', 'UNDO'}
    poll = background_job.poll_idle

    def execute(self, context):
        # B85: from any mode. It reads the object's mesh, which Edit Mode does not write until it is left
        back = background_job.leave_edit_mode()
        try:
            return self.run(context)
        finally:
            background_job.edit_mode_again(back)

    def run(self, context):
        bad = [(o, non_planar_faces(o, self.tolerance)) for o in _scope(context)]
        bad = [(o, faces) for o, faces in bad if faces]
        # kept for Copy Agent Prompt (ops/agent_prompt.py): object, its Building's gml:id, (face, distance)
        from ..shared.agent_api import _now
        context.scene["cgml_last_planarity"] = json.dumps({"tolerance_m": self.tolerance, "time": _now(), "objects": [
            {"object": o.name, "building": str((building_ancestor(o) or o).get("gml_id") or ""),
             "faces": [[int(i), float(d)] for i, d in faces]} for o, faces in bad]})
        if not bad:
            self.report({'INFO'}, f"All polygons planar (tolerance {self.tolerance * 1000:.1f} mm)")
            return {'FINISHED'}
        for o in context.view_layer.objects:
            o.select_set(False)
        for o, _faces in bad:
            o.select_set(True)
        context.view_layer.objects.active = bad[0][0]
        n = sum(len(f) for _o, f in bad)
        worst = max(d for _o, f in bad for _i, d in f)
        self.report({'WARNING'}, f"{n} non-planar polygon(s) in {len(bad)} object(s), worst {worst * 1000:.1f} mm "
                                 f"(selected). Fix Planarity flattens them.")
        return {'FINISHED'}


class CGML_OT_fix_planarity(_Tolerance, background_job.JobOperator, Operator):
    """Flatten non-planar polygons onto their best-fit plane (selected Buildings, else the whole scene)"""
    bl_idname = "cgml.fix_planarity"
    bl_label = "Fix Planarity"
    bl_options = {'REGISTER'}

    def invoke(self, context, event):
        from .validation import _top_building, ask_first
        objs = [o for o in context.selected_objects or context.scene.objects if o.get("cgml3_feature")]
        return ask_first(self, context, event, len({_top_building(o) or o for o in objs}), self.bl_label, noun="city object")

    def build_job(self, context):
        from .validation import _version, check_after, last_checked
        tolerance, version, checked = self.tolerance, _version(context), last_checked(context.scene)

        def steps(job):
            plan = yield from flatten_steps(_scope(bpy.context), tolerance,
                                            lambda i, n: background_job.progress(i, n, "surfaces checked"))
            fixed = len(plan[0])
            job.undo = bool(fixed)
            level, text = 'INFO', "Nothing to fix: all polygons planar"
            if fixed:
                # all at once: a corner moves with the same corner of its neighbours, also in the next building
                yield background_job.last_step("flattening surfaces")
                left = write_flat(plan, tolerance)
                level, text = ('WARNING' if left else 'INFO'), f"Flattened {fixed} surface{'s' * (fixed != 1)} · " + (
                    f"{left} polygon{'s' * (left != 1)} still not planar: check by hand" if left
                    else "all polygons planar")
            if fixed and checked:
                job.then = check_after(job.back, checked, version, level, text)
            else:
                background_job.edit_mode_again(job.back)
                job.result(level, text)
        return background_job.Job("Fixing planarity", steps, object_mode=True)


classes = (CGML_OT_check_planarity, CGML_OT_fix_planarity)
