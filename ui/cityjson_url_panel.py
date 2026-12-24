# Blender Plugin: City Modeler
# Year: 2026
# ui/cityjson_url_panel.py
"""Open > Online > CityJSON: a web service such as 3DBAG; the same Where settings as 3D Tiles."""

from bpy.types import Panel

from ..ops import cityjson_url, tiles3d
from ..shared import cityjson_api as ca
from . import colors, tiles3d_panel


class CGML3_PT_CityJSONURL(Panel):
    bl_label = "CityJSON"
    bl_idname = "CGML3_PT_CityJSONURL"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_parent_id = "CGML3_PT_Main"
    bl_options = {'HIDE_HEADER'}  # the Online chooser above names it

    @classmethod
    def poll(cls, context):
        wm = context.window_manager
        return wm.cgml_open_source == 'ONLINE' and wm.cgml_online_kind == 'CITYJSON'

    def draw(self, context):
        p, area = cityjson_url.props(context), tiles3d.props(context)
        layout = self.layout
        col = layout.column(align=True)
        col.prop(p, "source", text="")
        src = ca.SOURCES.get(p.source)
        if src is None:
            col.prop(p, "url", text="", placeholder="https://.../items")
            layout.prop(p, "bbox_crs")
        else:
            box = layout.box()
            box.label(text=src.attribution, icon='COPY_ID')
            box.label(text=f"{src.licence} · bbox in {src.bbox_crs}", icon='INFO')
            if src.point_note:
                box.label(text=src.point_note, icon='PIVOT_CURSOR')
            why = cityjson_url.default_point_reason(context, area, src)
            if why:
                box.label(text=f"{why}:", icon='INFO')
                box.label(text="Load uses the default point", icon='BLANK1')

        tiles3d_panel.draw_area(layout, context, area)

        row = layout.row()
        row.scale_y = 1.3
        colors.add(row, "cgml3.cityjson_url_load", icon='IMPORT')
        layout.label(text="Loads city objects with surfaces, ready to edit", icon='INFO')


class CGML3_PT_CityJSONURLOptions(Panel):
    bl_label = "Options"
    bl_idname = "CGML3_PT_CityJSONURLOptions"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_parent_id = "CGML3_PT_CityJSONURL"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        p = cityjson_url.props(context)
        layout = self.layout
        if p.source != "CUSTOM":  # a custom endpoint asks for it above
            layout.prop(p, "url", text="URL")
        row = layout.row(align=True)
        row.prop(p, "lod")
        row.prop(p, "max_features", text="Max")


classes = (CGML3_PT_CityJSONURL, CGML3_PT_CityJSONURLOptions)
