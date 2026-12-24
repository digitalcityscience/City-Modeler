# Blender Plugin: City Modeler
# Year: 2026
# ui/tiles3d_panel.py
"""Open > Online > 3D Tiles (3DT-1): source, where, Load; the rest under Options."""

import bpy
from bpy.types import Panel

from ..citydb import credentials
from ..ops import tiles3d
from ..shared.authoring_core.blender.registry import scene_fact
from ..shared.tiles3d import geo, net
from . import colors


def draw_area(layout, context, p):
    """Where to load (shared by the 3D Tiles and CityJSON sources; the no-CRS rule is ``tiles3d._area_mode``)."""
    layout.label(text="Where:")
    row = layout.row(align=True)
    sub = row.row(align=True)
    sub.enabled = tiles3d.scene_georef(context)[0] is not None
    sub.prop_enum(p, "aoi_mode", 'SELECTION')
    sub.prop_enum(p, "aoi_mode", 'CURSOR')
    row.prop_enum(p, "aoi_mode", 'COORDINATE')
    if p.aoi_mode == 'COORDINATE':
        row = layout.row(align=True)
        row.prop(p, "place", text="", icon='VIEWZOOM', placeholder="Place name or address")
        row.operator("cgml3.find_place", text="Find")
        row = layout.row(align=True)
        row.prop(p, "lat")
        row.prop(p, "lon")
    elif p.aoi_mode == 'SELECTION':
        layout.label(text="Around the selected objects" if context.selected_objects else "Select an object first",
                     icon='RESTRICT_SELECT_OFF')
    else:
        layout.label(text="Around the 3D cursor (Shift+right-click moves it)", icon='PIVOT_CURSOR')
    layout.prop(p, "buffer_m")


class CGML3_PT_Tiles3D(Panel):
    bl_label = "3D Tiles"
    bl_idname = "CGML3_PT_Tiles3D"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_parent_id = "CGML3_PT_Main"
    bl_options = {'HIDE_HEADER'}  # the Online chooser above names it

    @classmethod
    def poll(cls, context):
        wm = context.window_manager
        return wm.cgml_open_source == 'ONLINE' and wm.cgml_online_kind == 'TILES3D'

    def draw(self, context):
        p = tiles3d.props(context)
        layout = self.layout
        col = layout.column(align=True)
        row = col.row(align=True)
        row.prop(p, "source", text="")
        row.operator("cgml3.tiles3d_search_source", text="", icon='VIEWZOOM')
        if p.source == "CUSTOM":
            col.prop(p, "url", text="", placeholder="https://.../tileset.json")
            box = layout.box()
            box.label(text="How the source is georeferenced", icon='ORIENTATION_GLOBAL')
            c = box.column(align=True)
            c.prop(p, "custom_name")
            c.prop(p, "geocentric_crs")
            c.prop(p, "geographic_crs")
            c.prop(p, "height_mode")
            c.prop(p, "vertical_crs")
            c.prop(p, "default_scene_crs")
            c.prop(p, "id_property")
            c.prop(p, "attribution")
        else:
            cfg = geo.PRESETS[p.source]
            box = layout.box()
            box.label(text=f"{cfg.country}, {cfg.city or cfg.region or 'nationwide'} · {cfg.lod}", icon='WORLD')
            box.label(text=f"Heights: {cfg.height_mode.replace('_', ' ').lower()} "
                           f"{cfg.vertical_crs}", icon='ORIENTATION_GLOBAL')
            box.label(text=cfg.attribution, icon='COPY_ID')
            if cfg.licence:
                box.label(text=cfg.licence, icon='INFO')

        draw_area(layout, context, p)

        row = layout.row()
        row.scale_y = 1.3
        colors.add(row, "cgml3.tiles3d_load", icon='IMPORT')
        layout.label(text="Loads plain meshes; Edit > Make City Object adopts one", icon='INFO')


class CGML3_PT_Tiles3DOptions(Panel):
    bl_label = "Options"
    bl_idname = "CGML3_PT_Tiles3DOptions"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_parent_id = "CGML3_PT_Tiles3D"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        p = tiles3d.props(context)
        layout = self.layout
        if p.source != "CUSTOM":  # a custom endpoint asks for it above
            layout.prop(p, "url", text="URL")
        col = layout.column(align=True)
        row = col.row(align=True)
        row.prop(p, "with_textures", toggle=True, icon='TEXTURE')
        row.prop(p, "check_geometry", toggle=True, icon='CHECKMARK')
        row = col.row(align=True)
        row.prop(p, "weld", toggle=True)
        row.prop(p, "planar", toggle=True)
        col.prop(p, "max_tiles")

        box = layout.box()
        box.prop(p, "auth_kind")
        if p.auth_kind != net.AUTH_NONE:
            if p.auth_kind == net.AUTH_HEADERS:
                box.prop(p, "auth_header_name")
            state = tiles3d.credential_state(p)
            row = box.row(align=True)
            row.operator("cgml3.tiles3d_set_credentials", text="Credentials...", icon='KEY_HLT')
            row.operator("cgml3.tiles3d_forget_credentials", text="", icon='X')
            box.label(text={credentials.SOURCE_SESSION: "Stored for this session",
                            credentials.SOURCE_KEYCHAIN: "Stored in the system keychain"}.get(state, "No credentials stored"),
                      icon='LOCKED' if state else 'UNLOCKED')
            box.label(text="Sent only to this host, over HTTPS", icon='BLANK1')
        if scene_fact(context, "tiles selected", lambda: any(o.get(tiles3d.SOURCE_ID) for o in context.selected_objects)):
            layout.operator("cgml3.tiles3d_check_geometry", icon='CHECKMARK')


classes = (CGML3_PT_Tiles3D, CGML3_PT_Tiles3DOptions)
