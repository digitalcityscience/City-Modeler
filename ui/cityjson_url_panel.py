# Blender Plugin: City Modeler
# Year: 2026
# ui/cityjson_url_panel.py
"""Open tab: CityJSON from a web service (3DBAG, ...), below the 3D Tiles source; same area settings."""

from bpy.types import Panel

from ..ops import cityjson_url, tiles3d
from ..shared import cityjson_api as ca
from . import colors, tiles3d_panel


class CGML3_PT_CityJSONURL(Panel):
    bl_label = "CityJSON (URL)"
    bl_idname = "CGML3_PT_CityJSONURL"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_parent_id = "CGML3_PT_Main"
    bl_options = {'DEFAULT_CLOSED'}

    def draw_header(self, context):
        self.layout.label(icon='URL')

    def draw(self, context):
        p, area = cityjson_url.props(context), tiles3d.props(context)
        layout = self.layout
        col = layout.column(align=True)
        col.prop(p, "source", text="")
        col.prop(p, "url", text="")
        src = ca.SOURCES.get(p.source)
        if src is None:
            layout.prop(p, "bbox_crs")
        else:
            box = layout.box()
            box.label(text=src.attribution, icon='COPY_ID')
            box.label(text=f"{src.licence} · bbox in {src.bbox_crs}", icon='INFO')
            if src.point_note:
                box.label(text=src.point_note, icon='PIVOT_CURSOR')
            if area.aoi_mode == 'COORDINATE' and not src.covers(area.lon, area.lat):
                warn = box.row()
                warn.alert = True
                warn.label(text=f"Lat/Lon is outside {src.country or src.name}: Load moves it there", icon='ERROR')
        row = layout.row(align=True)
        row.prop(p, "lod")
        row.prop(p, "max_features", text="Max")

        layout.label(text="Area (shared with 3D Tiles)", icon='PIVOT_BOUNDBOX')
        tiles3d_panel.draw_area(layout, area)

        row = layout.row()
        row.scale_y = 1.3
        colors.add(row, "cgml3.cityjson_url_load", icon='IMPORT')
        layout.label(text="Opened like a CityJSON file: city objects with surfaces", icon='INFO')


classes = (CGML3_PT_CityJSONURL,)
