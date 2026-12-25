# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
# ui/workflow_panels.py
"""The tabs Edit, Check and Save (B02).

Drawing only, plus two thin operators that chain existing ones: enter
facade editing (the "Tab, 3" gesture) and make the selected mesh CityGML
(ModelTyper auto assign). The Open tab is CGML3_PT_Main in the package
__init__.
"""

import os

import bpy
from bpy.props import EnumProperty
from bpy.types import Operator, Panel

from ..ops import browse_gml, commit_citydb, export_cityjson
from ..shared.authoring_core.blender.registry import scene_fact
from ..shared.lod_helpers import lod_promotion_root, top_level_lods
from ..shared.object_helpers import breadth_first_descendants
from . import colors, db_browse_panel, export_result
from .header_panel import ROOT_ID, developer, draw_nothing_open, has_city_objects, on_tab

_SURFACES = ("WallSurface", "RoofSurface", "GroundSurface")
_OPENINGS = {"WindowSurface": "Window", "Window": "Window", "DoorSurface": "Door", "Door": "Door"}


def _space(context):
    return getattr(context, "space_data", None)


def _is_part(obj) -> bool:
    """A detachable part: BuildingPart / installation, or a child of a hierarchy empty."""
    parent = obj.parent
    return _feature(obj) in ("BuildingPart", "BuildingInstallation") or (
        parent is not None and parent.type == 'EMPTY' and parent.get("structure_type") == "hierarchical"
        and obj.get("structure_part") != "outer_shell")


def _feature(obj) -> str:
    return str(obj.get("cgml3_feature") or "") if obj is not None else ""


def _plain_mesh(obj) -> bool:
    """A mesh Make City Object can take: not a city object and not the outlines of a file preview."""
    return obj is not None and obj.type == 'MESH' and not _feature(obj) and not obj.get(browse_gml.PROXY_PATH_PROP)


def _has_roof(root) -> bool:
    """A real (LoD2+) roof; the flat top of a LoD1 block does not count."""
    return max(top_level_lods(root) or [0]) >= 2 and any(
        _feature(o) == "RoofSurface" for o in breadth_first_descendants(root))


def roof_editable(root) -> bool:
    """B15: offer the roof gallery only where it makes sense: a building made here
    (it changes the roof) or one without a LoD2 roof yet. An imported roof stays."""
    return root.get("cgml_source") == "authored" or not _has_roof(root)


def _summary(root) -> list:
    """Two short lines: surfaces, then openings/installations (sidebar width)."""
    counts = {}
    for o in breadth_first_descendants(root):
        kind = _feature(o)
        kind = _OPENINGS.get(kind, kind)
        counts[kind] = counts.get(kind, 0) + 1
    groups = ((("BuildingPart", "part"),),
              (("WallSurface", "wall"), ("RoofSurface", "roof"), ("GroundSurface", "ground")),
              (("Window", "window"), ("Door", "door"), ("BuildingInstallation", "installation")))
    lines = [" · ".join(f"{counts[k]} {name}{'s' if counts[k] != 1 else ''}" for k, name in group if counts.get(k))
             for group in groups]
    return [line for line in lines if line] or ["one mesh, not split into surfaces"]


class CGML_OT_facade_edit_start(Operator):
    """Enter Edit Mode on the whole building with face select, ready for Window/Door (the 'Tab, 3' gesture)"""
    bl_idname = "cgml.facade_edit_start"
    bl_label = "Edit Facade"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        ok = obj is not None and obj.type == 'MESH' and obj.mode == 'OBJECT' and bool(_feature(obj))
        if not ok:
            cls.poll_message_set("Select a CityGML building")
        return ok

    @classmethod
    def description(cls, context, props):
        from .tools import step_description
        return step_description(context, "edit_facade", cls.__doc__)  # B33

    def execute(self, context):
        root = lod_promotion_root(context.active_object)
        meshes = [o for o in [root, *breadth_first_descendants(root)]
                  if o.type == 'MESH' and o.visible_get()]
        for o in context.selected_objects:
            o.select_set(False)
        for o in meshes:
            o.select_set(True)
        context.view_layer.objects.active = root
        context.window_manager.cgml_panel_tab = 'EDIT'  # B96: Surface Classes lives there
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_mode(type='FACE')
        bpy.ops.mesh.select_all(action='DESELECT')
        try:  # B24: no CityGML tool before a target face is picked
            bpy.ops.wm.tool_set_by_id(name="builtin.select_box")
        except RuntimeError:
            pass  # no 3D view (scripted call)
        self.report({'INFO'}, "Edit Facade: select a wall face, then drag on it with Window, Door, Balcony or Chimney")
        return {'FINISHED'}


class CGML_OT_make_citygml(Operator):
    """Give the selected plain meshes CityGML semantics (ModelTyper auto assign: wall/roof/ground from geometry)"""
    bl_idname = "cgml.make_citygml"
    bl_label = "Make City Object"
    bl_options = {'REGISTER', 'UNDO'}

    identity: EnumProperty(name="Identity", items=[
        ('SCENE', "As set in the panel", "Use the identity chosen in the Edit panel"),
        ('SAME', "Same real-world building", "3D Tiles: keep the source building ID as gml:id"),
        ('NEW', "New independent feature", "3D Tiles: generate a new gml:id; the source ID stays as a reference"),
    ], default='SCENE', options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return any(o.type == 'MESH' for o in context.selected_objects)

    def execute(self, context):
        # 3DT-1: a building loaded from 3D Tiles gets its gml:id by the identity policy first
        from ..ops import tiles3d
        identity = self.identity if self.identity != 'SCENE' else tiles3d.props(context).adopt_identity
        adopted, refused = tiles3d.prepare_adoption(context, identity)
        for msg in refused:
            self.report({'WARNING'}, f"Not adopted (identity conflict): {msg}")
        if not any(o.type == 'MESH' for o in context.selected_objects):
            return {'CANCELLED'}
        mt = context.scene.cgml3_modeltyper_props
        mt.assignment_mode = 'SELECTION'
        keep = mt.preserve_existing_colors
        # a textured 3D Tiles building keeps its texture (the semantic class still changes)
        mt.preserve_existing_colors = keep or any(o.get("tiles3d_textures") for o in adopted)
        try:
            res = bpy.ops.cgml3_modeltyper.auto_assign()
        finally:
            mt.preserve_existing_colors = keep
        if res == {'FINISHED'}:
            for o in adopted:   # one WallSurface per facade plane, not per triangle
                tiles3d.group_surfaces(o)
        return res


class CGML3_PT_Edit(Panel):
    bl_label = "Edit"
    bl_idname = "CGML3_PT_Edit"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_parent_id = ROOT_ID
    bl_order = 2
    bl_options = {'HIDE_HEADER'}  # B96: the tab above already names the step

    @classmethod
    def poll(cls, context):
        return on_tab(context, "EDIT")

    def draw(self, context):
        """B21: an identity card of the selection and the one or two buttons that
        help right now. B24: making things (new building, roof, facade, window ...)
        is the City Modeler row above the viewport."""
        layout = self.layout
        obj = context.active_object
        if _feature(obj):
            root = lod_promotion_root(obj)
            self._draw_card(layout, context, obj, root)
            if obj.mode != 'EDIT':
                self._draw_actions(layout, context, obj, root)
        elif _plain_mesh(obj):  # also without any city object: 3D Tiles buildings start like this
            self._draw_plain(layout, context, obj)
        elif has_city_objects(context) or browse_gml.picked_session() is not None:
            layout.label(text="Select a building in the viewport", icon='RESTRICT_SELECT_OFF')
            self._draw_show_picked(layout)
        else:
            draw_nothing_open(layout)

    def _draw_show_picked(self, layout):
        """B13: picked preview boxes are not editable yet; load them first."""
        s = browse_gml.picked_session()
        ids = browse_gml.show_op_ids(s)
        n = len(s.selected - s.loaded) if s is not None else 0
        if ids and n:
            row = layout.row()
            row.scale_y = 1.3
            colors.add(row, ids[0], text=f"Load {n} Picked to Edit (S)", icon='HIDE_OFF').mode = 'HIGHEST'

    def _draw_plain(self, layout, context, obj):
        box = layout.box()
        box.label(text=f"{obj.name} is not a city object yet", icon='COLLECTION_COLOR_03')
        props = getattr(context.scene, "cgml3_modeltyper_props", None)
        if props is not None:
            box.prop(props, "feature_type", text="Type")
        if obj.get("tiles3d_source_id"):  # 3DT-1: loaded from 3D Tiles
            box.label(text=f"3D Tiles source ID: {obj['tiles3d_source_id']}", icon='URL')
            box.prop(context.scene.cgml3_tiles3d, "adopt_identity", text="")
        row = box.row()
        row.scale_y = 1.3
        colors.add(row, "cgml.make_citygml", icon='MOD_BUILD')

    def _draw_card(self, layout, context, obj, root):
        box = layout.box()
        col = box.column(align=True)
        if root.get("cgml_source") == "authored":
            source = "drawn here"
        else:
            source = {"citydb": "3DCityDB", "file": "file preview", "3dtiles": "3D Tiles"}.get(
                root.get(browse_gml.SOURCE_KIND_PROP), "file")
        col.label(text=f"{_feature(root)}: {root.name}", icon='COLLECTION_COLOR_04')
        col.label(text=f"ID: {root.get('gml_id') or '(none yet)'}", icon='BLANK1')
        lods, summary = scene_fact(context, ("identity card", root.session_uid),
                                   lambda: (top_level_lods(root), _summary(root)))
        lod_text = "/".join(f"LoD{v}" for v in lods) if lods else "LoD unknown"
        col.label(text=f"{lod_text} · from {source}", icon='BLANK1')
        for line in summary:
            col.label(text=line, icon='BLANK1')
        if obj is not root:
            col.separator()
            col.label(text=f"Selected: {_feature(obj)} {obj.name}", icon='RESTRICT_SELECT_OFF')
            col.label(text=f"Part of: {root.name}", icon='BLANK1')

    def _draw_actions(self, layout, context, obj, root):
        """Part of / independent. A window / door has none here: right-click and the tool header."""
        if _feature(obj) in _OPENINGS:
            return
        if len(context.selected_objects) >= 2:
            layout.menu("CGML3_MT_assign_object_part_context", text=f"Make Part of {obj.name}", icon='LINKED')
        if obj is not root and _is_part(obj):
            layout.operator("cgml3.detach_object_part", text="Detach (make independent)", icon='UNLINKED')


class CGML3_PT_AssignSurface(Panel):
    """B96: semantics are set here (right panel); the top row keeps the geometry operations."""
    bl_label = "Surface Classes"
    bl_idname = "CGML3_PT_AssignSurface"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_parent_id = "CGML3_PT_Edit"
    bl_order = 5

    @classmethod
    def poll(cls, context):
        return bool(_feature(context.active_object))

    def draw(self, context):
        layout = self.layout
        if context.mode != 'EDIT_MESH':
            layout.label(text="Classes are set face by face, in Edit Facade", icon='INFO')
            if CGML_OT_facade_edit_start.poll(context):
                layout.operator("cgml.facade_edit_start", icon='EDITMODE_HLT')
            return
        from .tools import _step_button, draw_surface_settings
        draw_surface_settings(context, layout)
        row = layout.row()
        row.scale_y = 1.3
        _step_button(row, context, "surface")


def _check_scope(context):
    """``(selected buildings, buildings a check or repair works on)``, for drawing."""
    def compute():
        from ..ops.commit_citydb import features_shown
        from ..ops.validation import BUILDINGS, picked_ids
        picked = len(picked_ids(context))
        return picked, picked or sum(kind in BUILDINGS for _gid, kind in features_shown(context).values())
    return scene_fact(context, "check scope", compute)


def _plural(n, noun):
    return f"{n} {noun}{'s' if n != 1 else ''}"


class CGML3_PT_Check(Panel):
    """The last geometry check: one row per finding; a click selects it in Edit Mode, red in the view."""
    bl_label = "Check"
    bl_idname = "CGML3_PT_Check"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_parent_id = ROOT_ID
    bl_order = 3
    bl_options = {'HIDE_HEADER'}  # the tab above already names the step
    MAX_ROWS = 40

    @classmethod
    def poll(cls, context):
        return on_tab(context, "CHECK")

    def draw(self, context):
        from ..ops.validation import FIXES, MATCH_ICON, last_rows, verdict
        from ..shared import finding_catalog as fc
        layout = self.layout
        if not has_city_objects(context):
            draw_nothing_open(layout)
            return
        picked, n = _check_scope(context)
        if not n:
            layout.label(text="No building in the scene: only buildings are checked", icon='INFO')
            return
        row = layout.row()
        row.scale_y = 1.3
        colors.add(row, "cgml.check_geometry", icon='MESH_ICOSPHERE')
        layout.label(text=f"Checks: {_plural(n, 'selected building')}" if picked
                     else f"Checks: all {_plural(n, 'building')}")
        text, icon = verdict(context.scene)
        layout.label(text=text, icon=icon)
        rows = last_rows(context.scene)
        if rows is None:
            return
        row = layout.row(align=True)
        if rows:
            row.prop(context.window_manager, "cgml_show_findings", text="Show in View", icon='OVERLAY')
        row.operator("cgml.clear_findings", text="Clear", icon='X')
        col = layout.column(align=True)
        building = None
        for i, r in enumerate(rows[:self.MAX_ROWS]):
            if r["building"] != building:
                building = r["building"]
                col.label(text=building, icon='HOME')
            line = col.row(align=True)
            kb = fc.match(r["code"])  # known / similar / unknown error (icon of the row)
            line.operator("cgml.show_finding", text=f"{r['label']}  {r['value']}".strip(),
                          icon=MATCH_ICON[kb["match"]]).index = i
            op = line.operator("cgml.explain_finding", text="", icon='QUESTION')  # the knowledge base popup
            op.code, op.building, op.index = r["code"], r["building"], i
            cls = fc.repair_class(FIXES[r["code"]]) if r["code"] in FIXES else None
            sub = line.row(align=True)
            sub.ui_units_x = 3.5
            if cls in ("verified", "unverified", "diagnosis"):  # repair this kind on the building, then check again
                sub.operator("cgml.fix_finding", text="Diagnose" if cls == "diagnosis" else "Fix").index = i
            elif cls == "unsafe":  # documented unsafe: greyed, its tooltip explains the finding
                sub.enabled = False
                op = sub.operator("cgml.explain_finding", text="Unsafe")
                op.code, op.building, op.index = r["code"], r["building"], i
        if len(rows) > self.MAX_ROWS:
            layout.label(text=f"{len(rows) - self.MAX_ROWS} more: Text Editor > citygml_geometry_check", icon='INFO')


class CGML3_PT_MoreChecks(Panel):
    bl_label = "More Checks"
    bl_idname = "CGML3_PT_MoreChecks"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_parent_id = "CGML3_PT_Check"
    bl_order = 1
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return has_city_objects(context)

    def draw(self, context):
        from ..shared import agent_api
        from ..shared.ring_opening_sync import building_ancestor
        col = self.layout.column(align=True)
        col.operator("cgml.check_planarity", icon='VIEW_ORTHO')
        if agent_api.citydoctor_validator() is None:
            col.operator("cgml.citydoctor_help", text="Set Up CityDoctor...", icon='CHECKMARK')
        else:
            row = col.row(align=True)
            row.operator("cgml.citydoctor_validate", icon='CHECKMARK')
            row.operator("cgml.citydoctor_help", text="", icon='PREFERENCES')
        if building_ancestor(context.active_object) is not None:
            col.operator("cgml.validate_building_openings", icon='MOD_BUILD')
        col.operator("cgml.validate_scene_openings", icon='SCENE_DATA')


class CGML3_PT_Repairs(Panel):
    """B61: repairs only when pressed; each one asks first and says how many buildings it works on."""
    bl_label = "Repairs"
    bl_idname = "CGML3_PT_Repairs"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_parent_id = "CGML3_PT_Check"
    bl_order = 2
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return has_city_objects(context)

    def draw(self, context):
        from ..shared.ring_opening_sync import RING_OPENING_SYNC_TOLERANCE_M
        layout = self.layout
        picked, n = _check_scope(context)
        layout.label(text=f"Changes {_plural(n, 'selected building')}" if picked
                     else f"Changes all {_plural(n, 'building')}: none is selected", icon='INFO')
        col = layout.column(align=True)
        col.operator("cgml.fix_planarity", text="Fix Planarity...", icon='MOD_SMOOTH')
        for text, icon, code in (("Weld T-Junctions...", 'AUTOMERGE_ON', 'GE_S_NOT_CLOSED'),
                                 ("Close Open Shell...", 'MESH_CAPSULE', 'GE_S_NOT_CLOSED_FILL'),
                                 ("Redraw Broken Faces...", 'MOD_REMESH', 'GE_REDRAW'),
                                 ("Split Bent Surfaces (unsafe)...", 'ERROR', 'SE_BS_UNFRAGMENTED')):
            col.operator("cgml.repair_geometry", text=text, icon=icon).code = code
        col = layout.column(align=True)
        col.label(text=f"Openings (tolerance {RING_OPENING_SYNC_TOLERANCE_M * 100:.0f} cm)", icon='MOD_BUILD')
        if context.selected_objects:
            col.operator("cgml3.sync_ring_to_opening", icon='TRACKING_BACKWARDS')
            col.operator("cgml3.sync_opening_to_ring", icon='TRACKING_FORWARDS')
        else:
            col.label(text="Select a window, its wall or its building", icon='RESTRICT_SELECT_OFF')


class CGML3_PT_RepairReview(Panel):
    """Repairs an agent made unattended (or anyone made through the knowledge base), waiting for a person's review
    afterwards: accept, reject (and restore), details. Read from geometry_review.jsonl, so it survives sessions."""
    bl_label = "Changes to Review"
    bl_idname = "CGML3_PT_RepairReview"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_parent_id = "CGML3_PT_Check"
    bl_order = 4
    MAX_ROWS = 15
    ICONS = {"NEEDS_HUMAN_REVIEW": 'TIME', "HUMAN_APPROVED": 'CHECKMARK', "HUMAN_REJECTED": 'LOOP_BACK',
             "AUTO_REJECTED": 'CANCEL', "NOT_ATTEMPTED": 'DOT', "REPAIR_RUNNING": 'SORTTIME', "AUTO_VALIDATED": 'TIME'}

    @classmethod
    def poll(cls, context):
        from ..shared import finding_catalog as fc
        return on_tab(context, "CHECK") and has_city_objects(context) and bool(fc.review_queue_shown())

    def draw(self, context):
        from ..shared import finding_catalog as fc
        layout = self.layout
        in_scene = scene_fact(context, "gml ids", lambda: {
            str(gid) for o in context.scene.objects if (gid := o.get("gml_id"))})
        rows, elsewhere = fc.review_todo(fc.review_queue_shown(), in_scene)
        col = layout.column(align=True)
        if not rows:
            col.label(text="Nothing in this scene waits for your review", icon='CHECKMARK')
        else:
            col.label(text=f"{len(rows)} repair(s) wait for your decision", icon='TIME')
            col.label(text="An agent changed these buildings on its own.")
            col.label(text="Show the building, then Keep or Undo the change.")
        for r in rows[:self.MAX_ROWS]:
            it = r["item"]
            box = layout.box()
            row = box.row(align=True)
            row.operator("cgml.show_repair_building", text=it["building_id"], icon='VIEWZOOM').building = \
                it["building_id"]
            op = row.operator("cgml.review_repair", text="Keep", icon='CHECKMARK')
            op.attempt_id, op.decision = it["attempt_id"], 'ACCEPT'
            if it.get("before_gml"):
                op = row.operator("cgml.review_repair", text="Undo", icon='LOOP_BACK')
                op.attempt_id, op.decision = it["attempt_id"], 'REJECT'
            row.operator("cgml.repair_review_details", text="", icon='INFO').attempt_id = it["attempt_id"]
            title = (fc.repair_entry(it.get("repair")) or {}).get("title") or it.get("repair") or "?"
            box.label(text=f"{title}: {fc.review_effect(it)}")
            if r["earlier"]:
                box.label(text=f"{r['earlier']} earlier identical attempt(s) are replaced by this one")
        if elsewhere:
            layout.label(text=f"{elsewhere} more wait for buildings not in this scene (see History)", icon='INFO')


class CGML3_PT_RepairReviewHistory(Panel):
    """Every repair attempt ever recorded, in any file (geometry_review.jsonl)."""
    bl_label = "History"
    bl_idname = "CGML3_PT_RepairReviewHistory"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_parent_id = "CGML3_PT_RepairReview"
    bl_options = {'DEFAULT_CLOSED'}
    MAX_ROWS = 15
    ICONS = CGML3_PT_RepairReview.ICONS
    STATES = {"NEEDS_HUMAN_REVIEW": "waiting", "HUMAN_APPROVED": "kept", "HUMAN_REJECTED": "undone",
              "AUTO_REJECTED": "undone automatically", "NOT_ATTEMPTED": "not attempted", "REPAIR_RUNNING": "running",
              "AUTO_VALIDATED": "checked"}

    def draw(self, context):
        from ..shared import agent_api, finding_catalog as fc
        layout = self.layout
        items, fixed = fc.review_queue_shown(), context.scene.get(agent_api.FIXED_KEY, "")
        if not items:
            layout.label(text="No repair attempts recorded", icon='INFO')
            return
        waiting = [i for i in items if i["state"] == "NEEDS_HUMAN_REVIEW"]
        layout.label(text=f"{len(waiting)} waiting for review, {len(items)} attempt(s) in total", icon='TIME')
        col = layout.column(align=True)
        for it in (waiting + [i for i in items if i["state"] != "NEEDS_HUMAN_REVIEW"])[:self.MAX_ROWS]:
            row = col.row(align=True)
            what, state = it.get("repair") or it.get("finding_code") or "?", it["state"]
            if not developer(context):  # codes and raw state names are for developers
                what = (fc.repair_entry(it.get("repair")) or {}).get("title") or what
                state = self.STATES.get(state, state)
            if it.get("undoable") and it["state"] == "HUMAN_APPROVED" and it["attempt_id"] not in fixed:
                state = "not in this scene"   # taken back with Ctrl+Z, or made in another file
            row.operator("cgml.repair_review_details", text=f"{it.get('building_id')}  {what}: {state}",
                         icon=self.ICONS.get(it["state"], 'DOT')).attempt_id = it["attempt_id"]
            if it["state"] == "NEEDS_HUMAN_REVIEW":
                op = row.operator("cgml.review_repair", text="", icon='CHECKMARK')
                op.attempt_id, op.decision = it["attempt_id"], 'ACCEPT'
                if it.get("before_gml"):
                    op = row.operator("cgml.review_repair", text="", icon='X')
                    op.attempt_id, op.decision = it["attempt_id"], 'REJECT'
            elif it.get("before_gml") and it["state"] in ("HUMAN_APPROVED", "AUTO_REJECTED"):
                row.operator("cgml.restore_repair_version", text="", icon='LOOP_BACK').attempt_id = it["attempt_id"]


class CGML3_PT_CheckHelp(Panel):
    bl_label = "Help and AI Agents"
    bl_idname = "CGML3_PT_CheckHelp"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_parent_id = "CGML3_PT_Check"
    bl_order = 5
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return has_city_objects(context)

    def draw(self, context):
        from ..ops.validation import last_rows
        col = self.layout.column(align=True)
        col.operator("cgml.kb_browse", icon='BOOKMARKS')
        col.operator("cgml.report_problem", icon='URL')
        self.layout.label(text='Repairs by an agent appear on this tab as "Changes to Review"', icon='INFO')
        buildings = dict.fromkeys(r["building"] for r in last_rows(context.scene) or ())
        if not buildings:
            return
        col = self.layout.column(align=True)
        col.label(text="Findings as a prompt for an AI agent:")
        col.operator("cgml.copy_agent_prompt", text="Copy Agent Prompt: All", icon='COPYDOWN').scope = 'ALL'
        for building in list(buildings)[:CGML3_PT_Check.MAX_ROWS]:
            op = col.operator("cgml.copy_agent_prompt", text=building, icon='COPYDOWN')
            op.scope, op.building = 'BUILDING', building


def _db_chosen(context) -> bool:
    sc = context.scene.cgml3
    return bool(sc.db_profile and sc.db_name)


class CGML3_PT_Save(Panel):
    bl_label = "Save"
    bl_idname = "CGML3_PT_Save"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_parent_id = ROOT_ID
    bl_order = 4
    bl_options = {'HIDE_HEADER'}  # B96: the tab above already names the step

    @classmethod
    def poll(cls, context):
        return on_tab(context, "SAVE")

    def draw(self, context):
        from ..ops.validation import save_verdict
        layout = self.layout
        wm = context.window_manager
        if not has_city_objects(context):
            draw_nothing_open(layout)
            return
        text, icon = save_verdict(context)
        row = layout.row()
        row.label(text=f"Geometry: {text}", icon=icon)
        sub = row.row()
        sub.ui_units_x = 3.5
        sub.operator("cgml.goto_tab", text="Check").tab = 'CHECK'
        layout.row(align=True).prop(wm, "cgml_save_target", expand=True)
        if wm.cgml_save_target == 'FILE':
            self._draw_file(layout, context)
        else:
            self._draw_database(layout, context)

    def _draw_what(self, layout, context):
        """What the export dialog is preset to: the selection, else the whole scene."""
        tops = commit_citydb.features_shown(context)
        noun = "building" if {kind for _gid, kind in tops.values()} <= {"Building"} else "city object"
        if not context.selected_objects:
            layout.label(text=f"Writes the whole scene: {_plural(len(tops), noun)}", icon='SCENE_DATA')
            return
        n = len(commit_citydb.selected_shown(context))
        row = layout.row()
        row.label(text=f"Writes the {_plural(n, f'selected {noun}')} (of {len(tops)})" if n
                  else f"The selection holds no {noun} (of {len(tops)})", icon='RESTRICT_SELECT_OFF')
        if context.mode == 'OBJECT':  # Blender's Deselect All works only there
            sub = row.row()
            sub.ui_units_x = 5
            sub.operator("object.select_all", text="Whole Scene").action = 'DESELECT'

    def _draw_file(self, layout, context):
        wm = context.window_manager
        layout.prop(wm, "cgml_export_format", text="Format")
        fmt = wm.cgml_export_format
        name = next(f[1] for f in export_cityjson.FORMATS if f[0] == fmt)
        self._draw_what(layout, context)
        row = layout.row()
        row.scale_y = 1.3
        if fmt.startswith('CITYJSON'):
            colors.add(row, "cgml3.export_cityjson_file", text=f"Export {name} File...",
                       icon='EXPORT').sequence = fmt == 'CITYJSONSEQ'
        else:
            colors.add(row, "cgml3.export_gml_file", text=f"Export {name} File...",
                       icon='EXPORT').citygml_version = '2.0' if fmt == 'CITYGML2' else '3.0'
        # CJ-06: one button per CityJSON file the scene came from; writes the changes back into it
        from ..shared import cityjson_open as cjo
        from ..shared import georef as gr
        for path in cjo.sources(gr.world()):
            layout.operator("cgml3.save_cityjson_source", text=f"Save into {os.path.basename(path)}...",
                            icon='FILE_REFRESH').filepath = path
        layout.prop(context.scene.cgml3, "export_textures", icon='TEXTURE')
        export_result.draw_result(layout, context)

    def _draw_database(self, layout, context):
        if not _db_chosen(context):
            row = layout.row()
            row.label(text="Not connected", icon='NETWORK_DRIVE')
            op = row.operator("cgml.goto_tab", text="Connect...")
            op.tab, op.source = 'OPEN', 'DATABASE'
            return
        layout.label(text="Compared with the database as loaded:")
        # B84: one box for the database: pending changes of the scene and one Commit that writes them
        db_browse_panel.draw_changes(layout, context)


class CGML3_PT_ExportOptions(Panel):
    bl_label = "Export Options"
    bl_idname = "CGML3_PT_ExportOptions"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_parent_id = "CGML3_PT_Save"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return has_city_objects(context) and context.window_manager.cgml_save_target == 'FILE'

    def draw(self, context):
        layout = self.layout
        cg = context.scene.cgml3
        col = layout.column()
        col.prop(cg, "xsd_validate", text="XSD Validation")
        col.prop(cg, "snap_shell_vertices", text="Merge coincident corners (0.1 mm)")
        sub = col.row()
        sub.enabled = cg.xsd_validate
        sub.prop(cg, "xsd_lenient_validation", text="Tolerant (3DCityDB)")
        col.prop(cg, "export_schema_location_mode", text="schemaLocation")
        if context.scene.get("cgml3_last_export_streaming", False):
            col.label(text="Validation is skipped during streaming export", icon='INFO')


class CGML3_PT_SaveDBAdvanced(Panel):
    """Expert path (citydb-tool options, permanent delete): writes at once and replaces, so red."""
    bl_label = "Advanced"
    bl_idname = "CGML3_PT_SaveDBAdvanced"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_parent_id = "CGML3_PT_Save"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return (has_city_objects(context) and _db_chosen(context)
                and context.window_manager.cgml_save_target == 'DATABASE')

    def draw(self, context):
        colors.remove_row(self.layout).operator("cgml3.export_to_db", icon='SETTINGS', text="Overwrite by ID...")


class CGML_MT_object_context(bpy.types.Menu):
    """B21: every CityGML object action in one right-click submenu."""
    bl_label = "City Modeler"
    bl_idname = "CGML_MT_object_context"

    def draw(self, context):
        from ..ops import assign_object_part, facade_authoring, join_object_parts
        obj = context.active_object
        if _plain_mesh(obj):
            self.layout.operator("cgml.make_citygml", icon='MOD_BUILD')
        elif _feature(obj) and _feature(lod_promotion_root(obj)) in ("Building", "BuildingPart"):
            if obj.type == 'MESH':
                self.layout.operator("cgml.facade_edit_start", icon='EDITMODE_HLT')
            self.layout.operator("cgml.check_geometry", icon='MESH_ICOSPHERE')
        elif _feature(obj):  # a road, street furniture: only its attributes
            self.layout.operator("cgml.goto_tab", text="Attributes", icon='PROPERTIES').tab = 'EDIT'
        if _feature(context.active_object) in _OPENINGS:
            self.layout.operator("cgml.opening_array", icon='MOD_ARRAY')
        for fn in (facade_authoring.draw_semantic_stamp_source_context_menu,
                   facade_authoring.draw_align_objects_context_menu,
                   facade_authoring.draw_delete_feature_context_menu,
                   join_object_parts.draw_join_object_parts_context_menu,
                   assign_object_part.draw_assign_object_part_context_menu):
            fn(self, context)


def draw_object_context_menu(self, context):
    """Object right-click: 'City Modeler >' on a city object, a plain mesh or meshes to join."""
    from ..ops import join_object_parts
    if context.mode != 'OBJECT':
        return
    if not (_feature(context.active_object) or _plain_mesh(context.active_object)
            or join_object_parts._selected_source_meshes(context)):
        return
    self.layout.separator()
    self.layout.menu(CGML_MT_object_context.bl_idname, icon='HOME')


operator_classes = (CGML_OT_facade_edit_start, CGML_OT_make_citygml, CGML_MT_object_context,
                    *export_result.operator_classes)
# Parents before children.
panel_classes = (CGML3_PT_Edit, CGML3_PT_AssignSurface, CGML3_PT_Check, CGML3_PT_MoreChecks, CGML3_PT_Repairs,
                 CGML3_PT_RepairReview, CGML3_PT_RepairReviewHistory, CGML3_PT_CheckHelp, CGML3_PT_Save,
                 CGML3_PT_ExportOptions, CGML3_PT_SaveDBAdvanced)
