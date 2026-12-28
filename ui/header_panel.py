"""Top of the CityGML panels in the Properties editor's Tool tab (B02, B89, B90).

- ``draw_title``: the "City Modeler" title, prepended to Blender's own active-tool panel so it
  is the first thing in the tab.
  That panel is hidden while the Copy / Paste tool has nothing copied (``copy_panel_hidden``);
  the status strip then draws the title itself.
- ``VCS3DCityDB_PT_HeaderPanel``: the status strip (scene features, CRS, database) and the parent
  of the tabs Open, Edit, Check, Save. It has no header: Blender lays header-less panels out
  first, so the tabs stay above Blender's own Options and Workspace panels. It hides in the 3D
  view's sidebar, where ``CGML3_PT_SidebarHint`` says where it is.
- ``CGML3_PT_BlenderTools``: Blender's own Options and Workspace panels, folded into one closed group while the
  add-on is on (``adopt_blender_panels`` / ``give_back_blender_panels``).
"""

import re
from contextlib import suppress

import bpy
from ..common import background_job
from ..shared import georef as gr
from ..shared.authoring_core.blender.registry import scene_fact

ROOT_ID = "VCS3DCITYDB_PT_header"


def scene_epsg(scene):
    """``"EPSG:<code>"`` from World["cgml_CRS"], or ``None`` (also when it is left over from closed data)."""
    world = gr.world()
    match = re.search(r"EPSG[:\s]*(\d+)", str(world.get(gr.CRS, "")), re.IGNORECASE) \
        if gr.georef_in_use(world) else None
    return f"EPSG:{match.group(1)}" if match else None


def top_level_feature_count(scene) -> int:
    n = 0
    for o in scene.objects:
        parent = o.parent  # first: it rules out most objects
        if (parent is None or not parent.get("cgml3_feature")) and o.get("cgml3_feature"):
            n += 1
    return n


TABS = (("OPEN", "Open", "Get buildings from a file or 3DCityDB"),
        ("EDIT", "Edit", "The selection, its semantics and attributes"),
        ("CHECK", "Check", "Find geometry problems and repair them"),
        ("SAVE", "Save", "Write to a file or to 3DCityDB"))


def on_tab(context, tab) -> bool:
    """B96: poll of a step panel; True while its tab is the picked one."""
    return getattr(context.window_manager, "cgml_panel_tab", tab) == tab


def has_city_objects(context) -> bool:
    return any(o.get("cgml3_feature") for o in context.scene.objects)


def draw_nothing_open(layout) -> None:
    """All that Edit, Check and Save show while the scene holds no city object (the status line says so)."""
    row = layout.row()
    row.scale_y = 1.3
    row.operator("cgml.goto_tab", text="Open a City Model", icon='FILE_FOLDER', depress=True).tab = 'OPEN'


def developer(context) -> bool:
    return context.preferences.view.show_developer_ui


def hidden_key(context, key) -> bool:
    """The add-on's own bookkeeping property: listed only with Developer Extras."""
    return key.startswith(("cgml_", "cgml3_")) and not developer(context)


def in_sidebar(context) -> bool:
    """True when the panel is asked for in the 3D view's sidebar (N), not in the Properties editor."""
    return context.area is not None and context.area.type == 'VIEW_3D'


def _draw_title(layout):
    row = layout.row()
    row.scale_y = 1.3
    row.label(text="City Modeler", icon='HOME')
    layout.separator()


def copy_panel_hidden(context):
    """True while the active tool is Copy / Paste and nothing is copied: Blender's active-tool panel
    would then only say "Nothing copied yet", so it stays away until there is a copy to show."""
    try:
        tool = context.workspace.tools.from_space_view3d_mode(context.mode, create=False)
        if tool is None or tool.idname != "cgml.stamp_tool":
            return False
        from .tools import _copied
        return _copied(context) is None
    except Exception:  # noqa: BLE001 - the panel must never fail to draw; show it
        return False


def draw_title(self, context):
    if in_sidebar(context):
        return
    _draw_title(self.layout)


class CGML_OT_goto_tab(bpy.types.Operator):
    """Go to this tab of the City Modeler panel"""
    bl_idname = "cgml.goto_tab"
    bl_label = "Go to Tab"
    bl_options = {'INTERNAL'}

    tab: bpy.props.StringProperty(options={'SKIP_SAVE'})
    source: bpy.props.StringProperty(options={'SKIP_SAVE'})  # Open tab: FILE, DATABASE or ONLINE

    def execute(self, context):
        wm = context.window_manager
        wm.cgml_panel_tab = self.tab
        if self.source and hasattr(wm, "cgml_open_source"):
            wm.cgml_open_source = self.source
        return {'FINISHED'}


class CGML3_PT_SidebarHint(bpy.types.Panel):
    bl_label = "City Modeler"
    bl_idname = "CGML3_PT_SidebarHint"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"

    @classmethod
    def poll(cls, context):
        return in_sidebar(context)

    def draw(self, context):
        col = self.layout.column(align=True)
        col.label(text="City Modeler is in the", icon='INFO')
        col.label(text="Properties editor > Tool tab", icon='BLANK1')


class VCS3DCityDB_PT_HeaderPanel(bpy.types.Panel):
    bl_label = "City Modeler"
    bl_idname = ROOT_ID
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_order = 0
    bl_options = {'HIDE_HEADER'}

    @classmethod
    def poll(cls, context):
        return not in_sidebar(context)

    def draw(self, context):
        from .citydb_panel import connection_status

        if copy_panel_hidden(context):  # the title normally sits in the active-tool panel, which is hidden now
            _draw_title(self.layout)
        col = self.layout.column(align=True)
        n = scene_fact(context, "feature count", lambda: top_level_feature_count(context.scene))
        epsg = scene_epsg(context.scene)
        background_job.draw_running(col)
        parts = [f"{n} city object{'s' if n != 1 else ''}" if n else "Nothing open yet"]
        if epsg or n:
            parts.append(epsg or "no CRS")
        col.label(text=" · ".join(parts), icon='COLLECTION_COLOR_05' if n else 'COLLECTION_COLOR_08')
        from ..shared.import_origin import georef_status
        world = gr.world()
        origin = None
        if gr.georef_in_use(world) and gr.X_ORIGIN in world and gr.Y_ORIGIN in world:
            origin = (world[gr.X_ORIGIN], world[gr.Y_ORIGIN], world.get(gr.Z_ORIGIN, 0.0))
        for text, kind in georef_status(epsg, origin):
            if kind == "error":
                row = col.row()
                row.alert = True
                row.label(text=text, icon='ERROR')
        if context.scene.cgml3.db_profile:
            text, icon = connection_status(context)
            col.label(text=f"Database: {text}", icon=icon)
        row = self.layout.row(align=True)  # B96: the steps are tabs; only the picked one draws
        row.scale_y = 1.2
        row.prop(context.window_manager, "cgml_panel_tab", expand=True)


# The header-less copy of the active-tool panel is the one the Properties editor shows first.
TOOL_PANEL = "VIEW3D_PT_active_tool_duplicate"


_blender_poll = []  # Blender's own poll of that panel, kept to put it back


def _poll_without_empty_copy(cls, context):
    return not copy_panel_hidden(context) and _blender_poll[0].__func__(cls, context)


class CGML3_PT_BlenderTools(bpy.types.Panel):
    bl_label = "Blender's Own Tool Settings"
    bl_idname = "CGML3_PT_BlenderTools"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_order = 1  # after the City Modeler panels
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        from .citydb_panel import _label_wrapped
        _label_wrapped(self.layout, context, "Blender's settings for its own Move, Rotate and Scale tools and for the "
                       "workspace. City Modeler does not use them.", icon='BLENDER')


# Blender's panel -> the only mode it belongs to (Blender does not apply bl_context to a sub-panel), None = every mode
BLENDER_PANELS = {"VIEW3D_PT_tools_object_options": 'OBJECT', "VIEW3D_PT_tools_meshedit_options": 'EDIT_MESH',
                  "WORKSPACE_PT_main": None}


def _adopted(cls) -> bool:
    return cls.__dict__.get("bl_parent_id") == CGML3_PT_BlenderTools.bl_idname


def _with_sub_panels(cls) -> list:
    name = getattr(cls, "bl_idname", cls.__name__)
    return [cls] + [c for sub in bpy.types.Panel.__subclasses__()
                    if sub.is_registered and getattr(sub, "bl_parent_id", "") == name for c in _with_sub_panels(sub)]


def _move_blender_panel(name, mode, adopt) -> None:
    """Register Blender's panel again, with or without our group as its parent; when that fails, as Blender had it."""
    top = getattr(bpy.types, name, None)
    if top is None:
        return
    family = _with_sub_panels(top)
    for adopt in (adopt, False):
        for cls in reversed(family):
            with suppress(Exception):
                bpy.utils.unregister_class(cls)
        if _adopted(top):
            del top.bl_parent_id
            if mode:
                del top.poll
        if adopt:
            top.bl_parent_id = CGML3_PT_BlenderTools.bl_idname
            if mode:
                top.poll = classmethod(lambda cls, context: context.mode == mode)
        for cls in family:
            with suppress(Exception):
                bpy.utils.register_class(cls)
        if all(cls.is_registered for cls in family):
            return


def draw_blender_options(self, context):
    """The "Options" button at the right end of the tool header: Blender lists only panels without a parent there."""
    for name, mode in BLENDER_PANELS.items():
        cls = getattr(bpy.types, name, None)
        if mode == context.mode and cls is not None and _adopted(cls):
            self.layout.popover(name)


def adopt_blender_panels() -> None:
    from _bpy import _bl_owner_id_get, _bl_owner_id_set
    owner = _bl_owner_id_get()
    _bl_owner_id_set("")  # not ours: Workspace > Filter Add-ons would hide the panel that holds its own checkbox
    try:
        bpy.utils.register_class(CGML3_PT_BlenderTools)
        for name, mode in BLENDER_PANELS.items():
            _move_blender_panel(name, mode, True)
        bpy.types.VIEW3D_HT_tool_header.append(draw_blender_options)
    finally:
        _bl_owner_id_set(owner)


def give_back_blender_panels() -> None:
    bpy.types.VIEW3D_HT_tool_header.remove(draw_blender_options)
    for name, mode in BLENDER_PANELS.items():
        _move_blender_panel(name, mode, False)
    bpy.utils.unregister_class(CGML3_PT_BlenderTools)


classes = (CGML_OT_goto_tab, VCS3DCityDB_PT_HeaderPanel, CGML3_PT_SidebarHint)


def register():
    bpy.types.WindowManager.cgml_panel_tab = bpy.props.EnumProperty(
        name="Step", items=[(k, label, tip) for k, label, tip in TABS], default="OPEN")
    bpy.types.WindowManager.cgml_save_target = bpy.props.EnumProperty(
        name="Save to", items=[("FILE", "File", "Export to a CityGML or CityJSON file"),
                               ("DATABASE", "Database", "Commit the changes to 3DCityDB")], default="FILE")
    for cls in classes:
        bpy.utils.register_class(cls)
    tool_panel = getattr(bpy.types, TOOL_PANEL, None)
    if tool_panel is not None:
        tool_panel.prepend(draw_title)
        if not _blender_poll and isinstance(tool_panel.__dict__.get("poll"), classmethod):
            _blender_poll.append(tool_panel.__dict__["poll"])
            tool_panel.poll = classmethod(_poll_without_empty_copy)


def unregister():
    tool_panel = getattr(bpy.types, TOOL_PANEL, None)
    if tool_panel is not None:
        tool_panel.remove(draw_title)
        if _blender_poll:
            tool_panel.poll = _blender_poll.pop()
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
    del bpy.types.WindowManager.cgml_save_target
    del bpy.types.WindowManager.cgml_panel_tab
