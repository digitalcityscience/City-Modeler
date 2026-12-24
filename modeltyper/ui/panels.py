# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Author: Virtual City Systems
# Year: 2026
"""
UI panels for the integrated CityGML ModelTyper tools.
"""

import bpy

from ...ui.header_panel import has_city_objects


class CGML3_MODELTYPER_UL_PropertyMappings(bpy.types.UIList):
    """List UI for ModelTyper custom-property mappings."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        if self.layout_type in {'DEFAULT', 'COMPACT'}:
            row = layout.row(align=True)
            row.prop(item, "enabled", text="")

            source_parts = []
            if item.object_property:
                source = f"Obj {item.object_property}"
                if item.object_value:
                    source += f"={item.object_value}"
                source_parts.append(source)
            if item.material_property:
                source = f"Mat {item.material_property}"
                if item.material_value:
                    source += f"={item.material_value}"
                source_parts.append(source)

            source_label = " + ".join(source_parts) if source_parts else (item.name or "Mapping")
            target_label = f"{item.target_feature_type}/{item.target_surface_type}"
            row.label(text=f"{source_label} -> {target_label}", icon='MATERIAL')
        elif self.layout_type == 'GRID':
            layout.alignment = 'CENTER'
            layout.label(text="", icon='MATERIAL')


class CGML3_MODELTYPER_PT_MainPanel(bpy.types.Panel):
    """Main panel for ModelTyper tools."""

    bl_label = "Classify from Custom Properties"
    bl_idname = "CGML3_MODELTYPER_PT_main_panel"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tool"
    bl_order = 23
    bl_parent_id = "CGML3_PT_Edit"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):  # it also turns plain meshes into city objects
        obj = context.active_object
        return has_city_objects(context) or (obj is not None and obj.type == 'MESH')

    def draw(self, context):
        layout = self.layout
        props = getattr(context.scene, "cgml3_modeltyper_props", None)
        if props is None:
            layout.label(text="ModelTyper properties are not available.", icon='ERROR')
            return

        box = layout.box()
        box.label(text="Custom Property Mapping", icon='MATERIAL')
        box.prop(props, "citygml_version", text="")

        row = box.row()
        row.template_list(
            "CGML3_MODELTYPER_UL_PropertyMappings",
            "",
            props,
            "property_mappings",
            props,
            "property_mapping_index",
            rows=3,
        )
        buttons = row.column(align=True)
        buttons.operator("cgml3_modeltyper.mapping_add", text="", icon='ADD')
        buttons.operator("cgml3_modeltyper.mapping_remove", text="", icon='REMOVE')
        move_up = buttons.operator("cgml3_modeltyper.mapping_move", text="", icon='TRIA_UP')
        move_up.direction = "UP"
        move_down = buttons.operator("cgml3_modeltyper.mapping_move", text="", icon='TRIA_DOWN')
        move_down.direction = "DOWN"

        if props.property_mappings:
            idx = max(0, min(props.property_mapping_index, len(props.property_mappings) - 1))
            item = props.property_mappings[idx]
            detail = box.column(align=True)
            detail.prop(item, "name", text="Name")
            detail.prop(item, "enabled")

            detail.label(text="Source Custom Properties:", icon='SETTINGS')
            split = detail.split(factor=0.5)
            obj_col = split.column(align=True)
            obj_col.prop(item, "object_property", text="Object")
            obj_col.prop(item, "object_value", text="Value")
            mat_col = split.column(align=True)
            mat_col.prop(item, "material_property", text="Material")
            mat_col.prop(item, "material_value", text="Value")

            row = detail.row(align=True)
            row.prop(item, "match_mode", text="")
            row.prop(item, "case_sensitive", text="Case")

            detail.label(text="Target CityGML Semantics:", icon='MOD_BUILD')
            detail.prop(item, "target_feature_type", text="Feature Type")
            detail.prop(item, "target_surface_type", text="Surface Type")
            detail.prop(item, "copy_source_material")

        opts = box.column(align=True)
        opts.prop(props, "mapping_overwrite_existing_semantics")
        opts.prop(props, "mapping_cleanup_unused_materials")
        opts.operator("cgml3_modeltyper.apply_property_mapping", text="Apply Property Mapping...", icon='FILE_REFRESH')

        info = box.column(align=True)
        info.scale_y = 0.8
        info.label(text="First enabled matching row wins", icon='INFO')
        info.label(text="Creates CityGML material semantics per matched face")

        layout.separator()

        box = layout.box()
        box.label(text="Tools", icon='TOOL_SETTINGS')
        col = box.column(align=True)
        col.operator("cgml3_modeltyper.analyze_model", icon='VIEWZOOM')


def register():
    bpy.utils.register_class(CGML3_MODELTYPER_UL_PropertyMappings)
    bpy.utils.register_class(CGML3_MODELTYPER_PT_MainPanel)


def unregister():
    try:
        bpy.utils.unregister_class(CGML3_MODELTYPER_PT_MainPanel)
        bpy.utils.unregister_class(CGML3_MODELTYPER_UL_PropertyMappings)
    except RuntimeError:
        pass
