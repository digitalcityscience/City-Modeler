"""The add-on's UI as text: what every panel, strip, tool and menu shows in a given state, without a display.

All states into <dir>, isolated profile (safe while an interactive Blender is open), Git Bash:
  bash scripts/headless/ui_dump.sh <dir>
One state: UI_DUMP_STATE=S1 (prefix of a STATES key) and the environment of run_regression.sh, argument <dir>.

Panels draw into ``Layout``, a stand-in for bpy.types.UILayout; ``render`` turns the recording into lines.
"""
import inspect
import math
import os
import re
import sys
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "tests"), os.path.join(HERE, "pydeps")]

import bpy  # noqa: E402

from addon_test_utils import ensure_addon_enabled  # noqa: E402

UI = bpy.types.UILayout
SAMPLES = os.environ.get("CITY_MODELER_SAMPLES") or os.path.expanduser("~/Desktop/blender_test_files/buildings")
REGISTERED = []  # the add-on's classes in registration order (Blender's tie-break after bl_order)
LIST_ROWS = 5
LEGEND = """\
[greyed] = visible but not clickable; [dimmed] = looks grey but works; [red] = alert colour; [pressed] = highlighted.
{NAME} = icon; (a.b x=1) = operator behind a button; [row] / [box] = drawn side by side / in a frame.
"closed by default" = the user must unfold it first; its content is still listed. "!!" = a problem while drawing.
"""
PLACES = {"TOPBAR_MT_file_import": "File > Import", "TOPBAR_MT_file_export": "File > Export",
          "TOPBAR_HT_upper_bar": "Top bar", "VIEW3D_MT_object_context_menu": "Right-click menu, Object Mode",
          "VIEW3D_MT_edit_mesh_context_menu": "Right-click menu, Edit Mode"}
DUMPED_WHOLE = ("VIEW3D_HT_tool_header", "VIEW3D_PT_active_tool_duplicate")  # hooked, but in their own sections


# --- recording layout ----------------------------------------------------------------------------
class OpProps:
    """What ``layout.operator`` returns: takes any property, prints as ``idname key=value``."""

    def __init__(self, idname):
        self.__dict__["_idname"] = idname

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return self.__dict__.setdefault(name, OpProps(name))  # a nested property group

    def __str__(self):
        return " ".join([self._idname] + [f"{k}={v}" for k, v in self.__dict__.items() if k != "_idname"])


def _icon(kw):
    return f" {{{kw['icon']}}}" if kw.get("icon", 'NONE') != 'NONE' else " {custom icon}" if kw.get("icon_value") else ""


def _title(text, own, kw):
    """Button text: ``text``, the control's own name when none was given, a note when it is blank."""
    if text is None and not kw.get("icon_only"):
        text = own
    return (text or f"(no text; {own})") + _icon(kw)


def _format(data, name, rna):
    value = getattr(data, name)
    if rna.type == 'COLLECTION':
        return f"{len(value)} items"
    if rna.type == 'POINTER':
        return getattr(value, "name", "(none)")
    if rna.type == 'ENUM':
        names = [UI.enum_item_name(data, name, v) or v for v in (sorted(value) if rna.is_enum_flag else [value])]
        return ", ".join(names) or "(none)"
    if getattr(rna, "subtype", "") == 'PASSWORD':
        return "********" if value else "(empty)"

    def one(v):
        if isinstance(v, bool):
            return "on" if v else "off"
        if isinstance(v, float):
            v = math.degrees(v) if rna.unit == 'ROTATION' else v
            return f"{round(v, 3):g}" if abs(v) < 1e5 else f"{v:.3f}"
        return str(v)
    unit = {'LENGTH': " m", 'ROTATION': "°"}.get(getattr(rna, "unit", ""), "")
    if getattr(rna, "is_array", False):
        return ", ".join(one(v) + unit for v in value)
    return (one(value) + unit) or "(empty)"


class Layout:
    enabled = active = True
    alert = False

    def __init__(self, kind="", title=""):
        self._kind, self._name, self._kids = kind, title, []

    def __getattr__(self, name):
        """Layout settings read their default; any other method is recorded by name."""
        if name.startswith("__"):
            raise AttributeError(name)
        if name in UI.bl_rna.properties:
            return UI.bl_rna.properties[name].default
        if name in ("icon", "enum_item_name", "enum_item_description", "enum_item_icon"):
            return getattr(UI, name)

        def record(*args, **kw):
            shown = [str(a) for a in args if isinstance(a, (str, int, float))]
            shown += [f"{k}={v}" for k, v in kw.items() if isinstance(v, (str, int, float))]
            self._add(f"[{name}] {' '.join(shown)}".rstrip())
            return self._child(name)
        return record

    def _add(self, text, op=None, greyed=False):
        self._kids.append((text, op, greyed))

    def _child(self, kind, title=""):
        self._kids.append(Layout(kind, title))
        return self._kids[-1]

    def row(self, heading="", **_k):
        return self._child("row", heading)

    def column(self, heading="", **_k):
        return self._child("column", heading)

    def split(self, **_k):
        return self._child("row")

    def box(self):
        return self._child("box")

    def grid_flow(self, columns=0, **_k):
        return self._child("grid", f"{columns} columns" if columns > 0 else "")

    column_flow = grid_flow

    def panel(self, idname, default_closed=False):
        fold = self._child("panel", "(closed by default)" if default_closed else "")
        return fold._child("column"), fold._child("column")

    def panel_prop(self, data, property):
        fold = self._child("panel", "" if getattr(data, property) else "(closed now)")
        return fold._child("column"), fold._child("column")

    def separator(self, **_k):
        pass

    separator_spacer = context_pointer_set = separator

    def label(self, text="", **kw):
        self._add(f"[label] {(text + _icon(kw)).strip()}")

    def _operator(self, tag, idname, text, kw, note=""):
        op = OpProps(idname)
        try:
            call = getattr(getattr(bpy.ops, idname.split(".")[0]), idname.split(".")[1])
            name, polls = call.get_rna_type().name, call.poll()
        except Exception as exc:  # noqa: BLE001 - Blender draws nothing here
            self._add(f"!! operator {idname}: {exc}")
            return op
        self._add(f"[{tag}] {_title(text, name, kw)}{note}" + (" [pressed]" if kw.get("depress") else ""), op, not polls)
        return op

    def operator(self, operator, text=None, **kw):
        return self._operator("button", operator, text, kw)

    def operator_menu_enum(self, operator, property, text=None, **kw):
        return self._operator("menu button", operator, text, kw, f" (choose {property})")

    def operator_enum(self, operator, property, **kw):
        self._operator("buttons", operator, None, kw, f" (one per {property})")

    def menu(self, menu, text=None, **kw):
        self._popup("menu", menu, text, kw)

    def popover(self, panel, text=None, **kw):
        self._popup("popover", panel, text, kw)

    def _popup(self, tag, idname, text, kw):
        cls = getattr(bpy.types, idname, None)
        if cls is None:
            return self._add(f"!! unknown {tag} {idname}")
        polls = not hasattr(cls, "poll") or cls.poll(bpy.context)
        self._add(f"[{tag}] {_title(text, cls.bl_label, kw)}", OpProps(idname), not polls)

    def menu_contents(self, menu):
        draw(getattr(bpy.types, menu), "draw", self)

    def prop(self, data, property, text=None, expand=False, toggle=-1, **kw):
        if property.startswith('["'):  # custom property
            value = data.path_resolve(property)
            return self._add(f"[field] {_title(text, property[2:-2], kw)}: {value}")
        rna = data.bl_rna.properties.get(property) if data is not None else None
        if rna is None:
            return self._add(f"!! no property {property} on {data!r}")
        value, greyed = _format(data, property, rna), data.is_property_readonly(property)
        if rna.type == 'ENUM' and expand:
            items = [i.name for i in rna.enum_items] or [value]
            shown = " | ".join(f">{i}<" if i in value.split(", ") else i for i in items)
            return self._add(f"[choice] {shown}  ({rna.name})", None, greyed)
        tag = {'BOOLEAN': "toggle" if toggle == 1 or _icon(kw) else "checkbox", 'ENUM': "dropdown"}.get(rna.type, "field")
        self._add(f"[{tag}] {_title(text, rna.name, kw)}: {value}", None, greyed)

    def template_icon_view(self, data, property, **_k):
        self._add(f"[picture picker] {data.bl_rna.properties[property].name}: "
                  f"{_format(data, property, data.bl_rna.properties[property])}")

    def template_icon(self, **_k):
        self._add("[picture]")

    def prop_search(self, data, property, search_data, search_property, text=None, **kw):
        self._child("column").prop(data, property, text=text, **kw)

    def prop_enum(self, data, property, value, text=None, **kw):
        picked = getattr(data, property) == value
        self._add(f"[choice] {_title(text, UI.enum_item_name(data, property, value), kw)}" + (" [pressed]" if picked else ""))

    def template_list(self, listtype_name, list_id, dataptr, propname, active_dataptr, active_propname, **_k):
        """shortcut: the first LIST_ROWS items, unfiltered; call filter_items when a filtered list must be compared."""
        items = getattr(dataptr, propname)
        active = getattr(active_dataptr, active_propname)
        self._add(f"[list] {len(items)} items, active {active}")
        cls = getattr(bpy.types, listtype_name)
        n = len(inspect.signature(cls.draw_item).parameters) - 1
        for i, item in enumerate(items[:LIST_ROWS]):
            args = (bpy.context, self._child("row"), dataptr, item, 0, active_dataptr, active_propname, i, 0)
            cls.draw_item(Drawn(cls, args[1]), *args[:n])


def render(node, greyed=False, dimmed=False, red=False, parent=""):
    """Recorded layout -> lines, two spaces per level; rows and columns with one control are not shown as levels."""
    greyed, dimmed, red = greyed or not node.enabled, dimmed or not node.active, red or node.alert
    lines = []
    if node._kind == "panel":
        head, body = (render(k, greyed, dimmed, red) for k in node._kids)
        title = head.pop(0)[len("[label] "):] if head and head[0].startswith("[label] ") else "(fold-out)"
        return [f"▸ {title} {node._name}".rstrip()] + ["  " + line for line in head + body]
    for kid in node._kids:
        if isinstance(kid, Layout):
            lines += render(kid, greyed, dimmed, red, node._kind)
            continue
        text, op, off = kid
        text += f"  ({op})" if op is not None else ""
        lines.append(text + " [greyed]" * (off or greyed) + " [dimmed]" * dimmed + " [red]" * red)
    several = sum(not line.startswith(" ") for line in lines) > 1
    shown = {"row": several, "grid": several, "box": bool(lines),
             "column": several and parent in ("row", "grid")}.get(node._kind, False)
    if shown or (node._name and lines):
        return [f"[{node._kind}] {node._name}".rstrip()] + ["  " + line for line in lines]
    return lines


# --- drawing classes -----------------------------------------------------------------------------
class Drawn:
    """Stands in for a panel / menu / header instance: its attributes come from the class."""
    layout_type = 'DEFAULT'  # UIList

    def __init__(self, cls, layout):
        self._cls, self.layout = cls, layout

    def __getattr__(self, name):
        for base in self._cls.__mro__:
            if name in base.__dict__:
                attr = base.__dict__[name]
                return attr.__get__(self, self._cls) if hasattr(attr, "__get__") else attr
        raise AttributeError(name)


def draw(cls, method, layout, func=None):
    """Run ``cls.method`` (or a hooked ``func``) into ``layout``; an exception becomes a "!!" line."""
    try:
        (func or getattr(cls, method))(Drawn(cls, layout), bpy.context)
    except Exception as exc:  # noqa: BLE001
        layout._add(f"!! draw failed: {cls.__name__}.{method}: {type(exc).__name__}: {exc}")


def drawn_lines(cls, method="draw", func=None):
    layout = Layout()
    draw(cls, method, layout, func)
    return render(layout)


def polls(cls):
    return not hasattr(cls, "poll") or cls.poll(bpy.context)


def order(panels):
    """Blender's order: header-less top-level panels first, then bl_order, then registration."""
    return sorted(panels, key=lambda c: (not getattr(c, "bl_parent_id", "") and 'HIDE_HEADER' not in options(c),
                                         getattr(c, "bl_order", 0)))


def options(cls):
    return getattr(cls, "bl_options", set())


def panel_lines(cls, pool):
    try:
        if not polls(cls):
            return []
    except Exception as exc:  # noqa: BLE001
        return [f"!! poll failed: {cls.__name__}: {exc}"]
    lines = []
    if 'HIDE_HEADER' not in options(cls):
        for method in ("draw_header", "draw_header_preset"):
            if hasattr(cls, method):
                lines += ["[in header] " + line for line in drawn_lines(cls, method)]
    lines += drawn_lines(cls)
    idname = getattr(cls, "bl_idname", cls.__name__)
    for child in order(c for c in pool if getattr(c, "bl_parent_id", "") == idname):
        lines += panel_lines(child, pool)
    if 'HIDE_HEADER' in options(cls):
        return lines
    return [f"▸ {cls.bl_label or '(no title)'}" + " (closed by default)" * ('DEFAULT_CLOSED' in options(cls))] + \
           ["  " + line for line in lines]


def ours(base):
    return [c for c in REGISTERED if issubclass(c, base) and c.is_registered]


def region(cls, space, kind):
    return getattr(cls, "bl_space_type", "") == space and getattr(cls, "bl_region_type", "") == kind


def right_panel():
    """The Properties editor's Tool tab; of Blender's own panels only the titles, but the active tool in full."""
    pool = [c for c in ours(bpy.types.Panel) if region(c, 'VIEW_3D', 'UI')]
    mode = {'OBJECT': ".objectmode", 'EDIT_MESH': ".mesh_edit"}.get(bpy.context.mode)
    blender = [c for c in bpy.types.Panel.__subclasses__() if c not in REGISTERED and getattr(c, "is_registered", False)
               and not getattr(c, "bl_parent_id", "")
               and ((region(c, 'VIEW_3D', 'UI') and getattr(c, "bl_category", "") == "Tool"
                     and getattr(c, "bl_context", "") in ("", mode))
                    or (region(c, 'PROPERTIES', 'WINDOW') and getattr(c, "bl_context", "") == ".workspace"))]
    lines = []
    for cls in order(blender + [c for c in pool if not getattr(c, "bl_parent_id", "")]):
        if cls in pool or cls.__name__ == "VIEW3D_PT_active_tool_duplicate":
            lines += panel_lines(cls, pool)
        elif polls(cls):
            lines.append(f"▸ {cls.bl_label} (Blender's own panel)")
    return lines


def toolbar():
    """The add-on's tools of the current mode, each made active once to read its settings."""
    from bl_ui.space_toolsystem_toolbar import VIEW3D_PT_tools_active as bar
    mode = bpy.context.mode
    tools = bpy.context.workspace.tools
    before = tools.from_space_view3d_mode(mode, create=True).idname
    lines = [f"(active now: {before})"]
    for item in bar._tools_flatten(bar.tools_from_context(bpy.context, mode)):
        if item is None or item.idname.startswith("builtin"):
            continue
        text = item.description(bpy.context, item, None) if callable(item.description) else item.description
        lines += [f"[tool] {item.label} {{{item.icon}}}  ({item.idname})", f"  tooltip: {text}", "  settings while active:"]
        bpy.ops.wm.tool_set_by_id(name=item.idname)
        layout = Layout()
        try:
            item.draw_settings(bpy.context, layout, tools.from_space_view3d_mode(mode))
        except Exception as exc:  # noqa: BLE001
            layout._add(f"!! draw failed: {item.idname}.draw_settings: {type(exc).__name__}: {exc}")
        lines += ["    " + line for line in render(layout)]
    bpy.ops.wm.tool_set_by_id(name=before)
    return lines


def hooks(addon):
    """(place, lines) of what the add-on appended / prepended to Blender's own menus, headers and panels."""
    for name in dir(bpy.types):
        cls = getattr(bpy.types, name)
        funcs = [f for f in getattr(getattr(cls, "draw", None), "_draw_funcs", ()) if f.__module__.startswith(addon)]
        if not funcs or name in DUMPED_WHOLE:
            continue
        where = area('VIEW_3D', 'WINDOW')
        if name.startswith("TOPBAR_HT"):  # no Python access to the top bar's area; its hooks look at the alignment
            where["area"], where["region"] = next(
                (a, r) for a in where["window"].screen.areas for r in a.regions if r.alignment == 'RIGHT')
        with bpy.context.temp_override(**where):
            lines = [line for f in funcs for line in drawn_lines(cls, f.__name__, f)]
        yield f"{PLACES.get(name, name)} ({name}), added by City Modeler", lines


def area(kind, region_type):
    win = bpy.context.window_manager.windows[0]
    a = next(a for a in win.screen.areas if a.type == kind)
    return {"window": win, "area": a, "region": next(r for r in a.regions if r.type == region_type)}


CHOOSERS = {"OPEN": "cgml_open_source", "SAVE": "cgml_save_target", "ONLINE": "cgml_online_kind"}


def views(tab):
    """Every view of a tab: ``[(name, {window manager property: value})]``, one per value of its chooser(s)."""
    prop = CHOOSERS.get(tab)
    rna = bpy.types.WindowManager.bl_rna.properties.get(prop) if prop else None
    if rna is None:
        return [("", {})]
    return [(f" > {item.name}{name}", {prop: item.identifier, **values})
            for item in rna.enum_items for name, values in views(item.identifier)]


def dump(addon, title):
    """The whole UI in the current state as one text."""
    out = [title, "", LEGEND]

    def section(name, lines):
        out.extend([f"=== {name} ===", *(lines or ["(nothing)"]), ""])

    wm = bpy.context.window_manager
    mat = getattr(bpy.context.active_object, "active_material", None)
    with bpy.context.temp_override(**area('PROPERTIES', 'WINDOW')):
        before = {p: getattr(wm, p) for p in ("cgml_panel_tab", *CHOOSERS.values()) if hasattr(wm, p)}
        for tab in wm.bl_rna.properties["cgml_panel_tab"].enum_items:
            wm.cgml_panel_tab = tab.identifier
            for name, values in views(tab.identifier):
                for prop, value in values.items():
                    setattr(wm, prop, value)
                section(f"RIGHT PANEL (Properties editor > Tool tab), tab {tab.name}{name}", right_panel())
        for prop, value in before.items():
            setattr(wm, prop, value)
    with bpy.context.temp_override(**area('PROPERTIES', 'WINDOW'), object=bpy.context.active_object, material=mat):
        for cls in ours(bpy.types.Panel):
            if region(cls, 'PROPERTIES', 'WINDOW'):
                section(f"PROPERTIES EDITOR, {cls.bl_context} tab: {cls.bl_label}", panel_lines(cls, []))
    with bpy.context.temp_override(**area('VIEW_3D', 'TOOL_HEADER')):
        section("TOP STRIP (3D view tool header, City Modeler and Blender's own)",
                drawn_lines(bpy.types.VIEW3D_HT_tool_header))
    with bpy.context.temp_override(**area('VIEW_3D', 'WINDOW')):
        section(f"TOOLBAR (T), City Modeler tools in {bpy.context.mode}", toolbar())
        for place, lines in hooks(addon):
            section(place, lines)
        for cls in ours(bpy.types.Menu):
            section(f"MENU {cls.bl_label} ({cls.__name__})",
                    drawn_lines(cls) if polls(cls) else ["(not available in this state)"])
        for cls in ours(bpy.types.Panel):
            if region(cls, 'VIEW_3D', 'HEADER'):
                section(f"POPOVER {cls.bl_label} ({cls.__name__})", drawn_lines(cls))
        rest = [c.__name__ for c in ours(bpy.types.Panel) if not (
            region(c, 'PROPERTIES', 'WINDOW') or region(c, 'VIEW_3D', 'HEADER')
            or (region(c, 'VIEW_3D', 'UI') and getattr(c, "bl_category", "") == "Tool"))]
        if rest:
            section("PANELS ELSEWHERE (not dumped)", rest)
    text = "\n".join(line.replace("\n", " / ") for part in out for line in ([part] if part != LEGEND else part.split("\n")))
    for path, name in ((os.environ.get("BLENDER_USER_RESOURCES"), "<profile>"), (os.path.expanduser("~"), "~")):
        if path:  # machine- and run-specific paths would show up in every comparison
            text = re.sub(re.escape(path).replace(r"\\", r"[\\/]"), name, text, flags=re.IGNORECASE)
    return re.sub(r"Code \w+ loaded [\d:]+", "Code <id> loaded <time>", text) + "\n"


# --- states --------------------------------------------------------------------------------------
def pick(obj):
    for o in bpy.context.selected_objects:
        o.select_set(False)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def open_building(name="buildings_lod2_citygml_3_0.gml"):
    result = bpy.ops.cgml3.import_gml_file(filepath=os.path.join(SAMPLES, name))
    assert result == {'FINISHED'}, result
    pick(min((o for o in bpy.context.scene.objects if o.get("cgml3_feature") == "Building"), key=lambda o: o["gml_id"]))


def edit_facade():
    import bmesh
    open_building()
    assert bpy.ops.cgml.facade_edit_start() == {'FINISHED'}
    walls = [o for o in bpy.context.objects_in_mode if o.get("cgml3_feature") == "WallSurface"]
    wall = min(walls, key=lambda o: o.name) if walls else bpy.context.active_object
    bpy.context.view_layer.objects.active = wall
    bpy.ops.mesh.select_all(action='DESELECT')
    bpy.ops.mesh.select_mode(type='FACE')
    bm = bmesh.from_edit_mesh(wall.data)
    face = max(bm.faces, key=lambda f: (abs(f.normal.z) < 0.1, f.calc_area()))
    face.select_set(True)
    bm.faces.active = face
    bmesh.update_edit_mesh(wall.data)


def check_geometry():
    open_building("buildings_lod3_citygml_3_0.gml")  # LoD3: known to have non-planar polygons (test_b60)
    buildings = [o for o in bpy.context.scene.objects if o.get("cgml3_feature") == "Building"]
    for building in sorted(buildings, key=lambda o: o["gml_id"]):  # the first one with findings
        pick(building)
        assert bpy.ops.cgml.check_geometry() == {'FINISHED'}
        if import_module(ADDON + ".ops.validation").last_rows(bpy.context.scene):
            return
    raise AssertionError("no findings in the LoD3 sample")


STATES = {
    "S0_empty_scene": ("Empty scene", lambda: None),
    "S1_building_selected": ("LoD2 CityGML 3.0 file opened (3 buildings), one Building selected, Object Mode", open_building),
    "S2_edit_facade": ("As S1, then Edit Facade with one wall face selected", edit_facade),
    "S3_geometry_findings": ("LoD3 CityGML 3.0 file opened, one Building selected, Check Geometry run on it", check_geometry),
    "S4_plain_mesh": ("Default cube (not CityGML) selected", lambda: bpy.ops.mesh.primitive_cube_add()),
}
ADDON = ""


def enable():
    """Enable the add-on, noting the registration order of its classes."""
    global ADDON
    register = bpy.utils.register_class

    def noted(cls):
        register(cls)
        REGISTERED.append(cls)
    bpy.utils.register_class = noted
    try:
        ok, ADDON = ensure_addon_enabled()
    finally:
        bpy.utils.register_class = register
    assert ok, ADDON


def write_state(key, out_dir):
    title, setup = STATES[key]
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj)
    with bpy.context.temp_override(**area('VIEW_3D', 'WINDOW')):
        bpy.ops.wm.tool_set_by_id(name="builtin.select_box")  # active in a fresh Blender window, unset with -b
        setup()
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, key + ".txt")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(dump(ADDON, f"STATE {key[:2]}: {title}"))
    return path


if __name__ == "__main__":
    enable()
    wanted = os.environ["UI_DUMP_STATE"]
    print("written", write_state(next(k for k in STATES if k.startswith(wanted)), sys.argv[sys.argv.index("--") + 1]))
