"""Copy Agent Prompt: the last check's findings as a prompt for a local agent that drives this Blender
through MCP (``shared/agent_prompt.render``). Copies to the clipboard and into the Text block
``city_modeler_agent_prompt``. Nothing in the scene changes."""
from __future__ import annotations

import json
import platform
import re
import sys
import time
from datetime import datetime

import bpy
from bpy.props import EnumProperty, IntProperty, StringProperty
from bpy.types import Operator

PLANARITY_KEY = "cgml_last_planarity"   # written by Check Planarity
TEXT_NAME = "city_modeler_agent_prompt"
MAX_BUILDINGS = 20
ADDON = __package__.rsplit(".", 1)[0]


def session(context, origin: str) -> dict:
    from ..common import code_freshness
    from ..shared import georef as gr
    from .validation import _version, export_offset
    w = gr.world()
    crs = ""
    if w is not None and w.get(gr.CRS):
        crs = str(w[gr.CRS]) + (f" + {w[gr.Z_EPSG]}" if w.get(gr.Z_EPSG) else "")
    st = code_freshness.state()
    return {"blender": bpy.app.version_string, "os": f"{platform.system()} {platform.release()} ({sys.platform})",
            "python": sys.version.split()[0], "file": bpy.data.filepath, "dirty": bpy.data.is_dirty,
            "scene": context.scene.name, "citygml_version": _version(context), "crs": crs,
            "origin": export_offset(context.scene), "addon": ADDON, "code_id": st.get("id"),
            "code_loaded": time.strftime("%H:%M:%S", time.localtime(st["time"])) if st.get("time") else "",
            "time": time.strftime("%Y-%m-%d %H:%M:%S"), "origin_of_prompt": origin}


def _source(o) -> str:
    from ..shared import cityjson_open as co
    if o.get("tiles3d_source_id"):
        return f"3D Tiles {o.get('tiles3d_source_name', '')} (source id {o['tiles3d_source_id']})".replace("  ", " ")
    if o.get(co.SOURCE_PROP):
        return f"CityJSON file {o[co.SOURCE_PROP]}"
    if o.get("cgml3_source_path"):
        return f"CityGML file {o['cgml3_source_path']}"
    kind = o.get("cgml3_source_kind")
    return {"citydb": "3DCityDB"}.get(kind, str(kind or ""))


def objects(objs) -> list:
    return [{"name": o.name, "feature": str(o.get("cgml3_feature") or ""), "gml_id": str(o.get("gml_id") or ""),
             "faces": len(o.data.polygons) if o.type == 'MESH' else None,
             "parent": o.parent.name if o.parent else "", "source": _source(o)} for o in objs]


def location(objs, scene) -> dict:
    from mathutils import Vector
    from ..shared import georef as gr
    from .validation import export_offset
    pts = [o.matrix_world @ Vector(c) for o in objs for c in o.bound_box]
    if not pts:
        return {}
    lo = [min(p[i] for p in pts) for i in range(3)]
    hi = [max(p[i] for p in pts) for i in range(3)]
    out = {"min": lo, "max": hi, "size": [b - a for a, b in zip(lo, hi)]}
    w = gr.world()
    m = re.search(r"EPSG:+(\d+)", str(w.get(gr.CRS, "")) if w is not None else "")
    if m:
        off = export_offset(scene)
        out["crs_min"] = [a + b for a, b in zip(lo, off)]
        out["crs_max"] = [a + b for a, b in zip(hi, off)]
        try:
            from pyproj import Transformer
            cx, cy = [(a + b) / 2 for a, b in zip(out["crs_min"][:2], out["crs_max"][:2])]
            out["lon"], out["lat"] = Transformer.from_crs(f"EPSG:{m.group(1)}", "EPSG:4326",
                                                          always_xy=True).transform(cx, cy)
        except Exception:  # noqa: BLE001 - no pyproj or an unknown code: the prompt goes without lat/lon
            pass
    return out


def guidance(code: str) -> dict:
    from ..shared import finding_catalog as fc
    g = fc.guidance(code)
    m = g["match"]
    return {"match": m["match"], "kb_id": m.get("kb_id"), "title": g.get("title"), "means": g.get("means"),
            "repairs": [{k: r.get(k) for k in ("repair", "class", "status", "autonomous")} for r in g["repairs"]],
            "next_step": g.get("next_step")}


def _row_finding(row, objs, scene) -> dict:
    from ..shared import validation_findings as vf
    from .validation import export_offset, match
    f = {"code": row["code"], "label": row["label"], "value": row["value"], "kb": guidance(row["code"]),
         "rings_crs": row["rings"], "edges_crs": row["edges"]}
    pts = vf.targets(row, export_offset(scene))
    if pts and objs:
        faces = bool(row["rings"])
        hits = match(objs, pts, faces=faces)
        if not hits and faces:
            hits, faces = match(objs, pts, faces=False), False
        f["blender_faces"] = {o.name: idx for o, idx in hits.items()}
        f["blender_kind"] = "face" if faces else "vertex"
    return f


def _add_tried(items) -> None:
    """``finding["tried"]``: the newest recorded repair attempt for that building and code (review queue), so the
    next agent does not run it again. The queue is per computer, not per .blend: the time says how old it is."""
    from ..shared import finding_catalog as fc
    queue = fc.review_queue()  # newest first
    for it in items:
        ids = {it["building"]}
        o = it["_objs"][0] if it["_objs"] else None
        while o is not None:  # an attempt on the whole Building counts for its parts
            ids.add(str(o.get("gml_id") or it["building"]))
            o = o.parent
        newest = {}
        for a in queue:
            if a.get("building_id") in ids:
                newest.setdefault(a.get("finding_code"), a)
        for f in it["findings"]:
            a = newest.get(f["code"])
            if a:
                when = datetime.fromisoformat(a["updated"]).astimezone().strftime("%Y-%m-%d %H:%M:%S")
                f["tried"] = {"state": a["state"], "attempt_id": a["attempt_id"], "repair": a.get("repair"),
                              "building": a["building_id"], "note": a.get("note") or "", "time": when}


def collect(context, scope: str, index: int = -1, building: str = "") -> dict:
    """The prompt data of the last checks: one row (``ROW``), one building (``BUILDING``) or everything
    (``ALL``: Check Geometry / CityDoctor rows and Check Planarity). A newer geometry check of a building
    replaces its older Check Planarity result."""
    from ..shared import agent_api
    from .validation import _building_objects, last_rows
    scene = context.scene
    last = json.loads(scene.get(agent_api.LAST_VALIDATION_KEY) or "{}")
    plan = json.loads(scene.get(PLANARITY_KEY) or "{}")
    plan_used = False
    rows = list(enumerate(last_rows(scene) or []))
    if scope == 'ROW':
        rows = [(i, r) for i, r in rows if i == index]
    elif scope == 'BUILDING':
        rows = [(i, r) for i, r in rows if r["building"] == building]
    items, order = {}, []
    for _i, r in rows:
        gid = r["building"]
        if gid not in items:
            if len(items) >= MAX_BUILDINGS:
                continue
            objs = _building_objects(scene, gid)
            items[gid] = {"building": gid, "objects": objects(objs), "location": location(objs, scene),
                          "findings": [], "_objs": objs}
            order.append(gid)
        items[gid]["findings"].append(_row_finding(r, items[gid]["_objs"], scene))
    if scope == 'ALL':
        tol = plan.get("tolerance_m")
        for e in plan.get("objects", []):
            o = scene.objects.get(e["object"])
            gid = e.get("building") or ""
            if o is None or (plan.get("time", "") < last.get("time", "") and gid in last.get("buildings", {})):
                continue
            plan_used = True
            key = gid or o.name
            if key not in items:
                if len(items) >= MAX_BUILDINGS:
                    continue
                items[key] = {"building": gid, "objects": objects([o]), "location": location([o], scene),
                              "findings": [], "_objs": [o]}
                order.append(key)
            worst = max(d for _i, d in e["faces"])
            items[key]["findings"].append({
                "code": "GE_P_NON_PLANAR_POLYGON_DISTANCE_PLANE", "label": "Not planar (Check Planarity)",
                "value": f"{len(e['faces'])} face(s), worst {worst * 1000:.1f} mm"
                         + (f", tolerance {tol * 1000:.1f} mm" if tol else ""),
                "kb": guidance("GE_P_NON_PLANAR_POLYGON_DISTANCE_PLANE"),
                "blender_faces": {o.name: [i for i, _d in e["faces"]]}, "blender_kind": "face"})
    _add_tried(items.values())
    for it in items.values():
        it.pop("_objs", None)
    checks = {'ROW': "one finding of Check Geometry / CityDoctor", 'BUILDING': f"the findings of building {building}",
              'ALL': "the last Check Geometry / CityDoctor and Check Planarity"}
    when = [f"{name} {t}" for name, t in (("geometry checked", last.get("time")),
                                          ("planarity checked", plan_used and plan.get("time"))) if t]
    return {"check": checks[scope] + (f" ({', '.join(when)})" if when else ""), "items": [items[k] for k in order]}


class CGML_OT_copy_agent_prompt(Operator):
    """Copy a prompt for a local agent (Blender MCP) with these findings: object names and gml:ids, faces, location
    (CRS, lat/lon), session and the knowledge base's guidance. Also in the Text Editor (city_modeler_agent_prompt)"""
    bl_idname = "cgml.copy_agent_prompt"
    bl_label = "Copy Agent Prompt"
    bl_options = {'REGISTER'}

    scope: EnumProperty(items=[('ROW', "Finding", ""), ('BUILDING', "Building", ""), ('ALL', "All", "")],
                        default='ALL', options={'HIDDEN'})
    index: IntProperty(default=-1, options={'HIDDEN'})
    building: StringProperty(default="", options={'HIDDEN'})

    def execute(self, context):
        from ..shared.agent_prompt import render
        data = collect(context, self.scope, self.index, self.building)
        if not data["items"]:
            self.report({'WARNING'}, "No findings to copy: run Check Geometry, CityDoctor or Check Planarity first")
            return {'CANCELLED'}
        data["session"] = session(context, f"Copy Agent Prompt ({self.scope.lower()})")
        text = render(data)
        context.window_manager.clipboard = text
        block = bpy.data.texts.get(TEXT_NAME) or bpy.data.texts.new(TEXT_NAME)
        block.from_string(text)
        n = sum(len(it["findings"]) for it in data["items"])
        self.report({'INFO'}, f"Agent prompt copied: {n} finding(s) in {len(data['items'])} building(s) "
                              f"(also in Text Editor > {TEXT_NAME})")
        return {'FINISHED'}


classes = (CGML_OT_copy_agent_prompt,)
