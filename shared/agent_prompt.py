"""A ready-to-paste prompt for a local agent (Copy Agent Prompt buttons). No bpy.

The agent is assumed to reach the same running Blender through an MCP server that runs Python there.
``render`` turns what ``ops/agent_prompt.collect_*`` gathered (session, objects, location, findings and
the knowledge base's guidance) into Markdown; the rules are the ones of ``AGENTS.md``.
"""
from __future__ import annotations

from typing import Iterable, List

MAX_POINTS = 12     # ring corners per finding in the prompt
MAX_FACES = 30      # Blender face indices per object


def _xyz(p) -> str:
    return "(" + ", ".join(f"{float(c):.3f}" for c in p[:3]) + ")"


def _session_lines(s: dict) -> List[str]:
    out = [f"- Blender {s.get('blender', '?')} on {s.get('os', '?')}; Python {s.get('python', '?')}",
           f"- File: {s.get('file') or '(not saved)'}" + (" (unsaved changes)" if s.get("dirty") else ""),
           f"- Scene: {s.get('scene', '?')}; CityGML version of the scene: {s.get('citygml_version', '?')}"]
    if s.get("crs"):
        out.append(f"- CRS: {s['crs']}; origin {_xyz(s['origin'])} is added on export "
                   "(CRS coordinates = Blender world coordinates + origin; metres, Z up)")
    else:
        out.append("- Scene not georeferenced (no CRS): Blender coordinates are the file coordinates")
    out.append(f"- City Modeler add-on: module `{s.get('addon', '?')}`, code {s.get('code_id', '?')}"
               + (f" loaded {s['code_loaded']}" if s.get("code_loaded") else ""))
    out.append(f"- Copied {s.get('time', '?')} from: {s.get('origin_of_prompt', '?')}")
    return out


def _location_lines(loc: dict) -> List[str]:
    if not loc:
        return []
    out = [f"- Blender bbox: min {_xyz(loc['min'])} max {_xyz(loc['max'])}; size {_xyz(loc['size'])} m"]
    if loc.get("crs_min"):
        out.append(f"- CRS bbox: min {_xyz(loc['crs_min'])} max {_xyz(loc['crs_max'])}")
    if loc.get("lat") is not None:
        out.append(f"- Centre lat/lon {loc['lat']:.6f}, {loc['lon']:.6f} "
                   f"(map: https://www.openstreetmap.org/?mlat={loc['lat']:.6f}&mlon={loc['lon']:.6f}#map=19/"
                   f"{loc['lat']:.6f}/{loc['lon']:.6f})")
    return out


def _finding_lines(f: dict) -> List[str]:
    out = [f"- **{f['code']}** {f.get('label', '')}: {f.get('value', '')}".rstrip(": ")]
    kb = f.get("kb") or {}
    if kb:
        out.append(f"  - Knowledge base: {kb.get('match', '?')}" + (f" ({kb['kb_id']})" if kb.get("kb_id") else "")
                   + (f", {kb['title']}" if kb.get("title") else ""))
        if kb.get("means"):
            out.append(f"  - Means: {kb['means']}")
        for r in kb.get("repairs") or ():
            out.append(f"  - Repair `{r['repair']}`: {r.get('class')} ({r.get('status')}), "
                       f"{'may run unattended' if r.get('autonomous') else 'needs a person'}")
        if kb.get("next_step"):
            out.append(f"  - Next step (catalog): {kb['next_step']}")
    t = f.get("tried")
    if t:
        note = t.get("note") or ""
        if str(kb.get("next_step") or "").startswith(note):  # already on the line above
            note = ""
        out.append(f"  - Already tried {t['time']} on `{t['building']}`: {t['state']} (attempt {t['attempt_id']}, "
                   + (f"repair `{t['repair']}`" if t.get("repair") else "no repair ran") + ")"
                   + (f": {note}" if note else "") + ". Do not repeat it unless the geometry changed since.")
    for i, ring in enumerate((f.get("rings_crs") or [])[:3]):
        pts = " ".join(_xyz(p) for p in ring[:MAX_POINTS]) + (" ..." if len(ring) > MAX_POINTS else "")
        out.append(f"  - Ring {i + 1} corners (CRS): {pts}")
    if f.get("edges_crs"):
        e = f["edges_crs"]
        kind = "Edges with more than two polygons" if f["code"] == "GE_S_NON_MANIFOLD_EDGE" else "Open edges"
        out.append(f"  - {kind} (CRS), {len(e)}: "+ " ".join(f"{_xyz(a)}-{_xyz(b)}" for a, b in e[:5])
                   + (" ..." if len(e) > 5 else ""))
    for name, idx in (f.get("blender_faces") or {}).items():
        shown = ", ".join(str(i) for i in idx[:MAX_FACES]) + (" ..." if len(idx) > MAX_FACES else "")
        out.append(f"  - Blender: object `{name}` {f.get('blender_kind', 'face')} indices [{shown}]")
    return out


def render(data: dict) -> str:
    """Markdown prompt from ``{"session", "items": [{"building", "objects", "location", "findings"}], "check"}``."""
    s = data.get("session") or {}
    api = f"{s.get('addon', 'bl_ext.user_default.city_modeler')}.shared.agent_api"
    items: Iterable[dict] = data.get("items") or ()
    lines = ["# City Modeler: geometry findings to look at in the live Blender",
             "",
             "You are connected to the running Blender this text was copied from, through its MCP server (use the "
             "tool that runs Python in Blender). City Modeler is loaded there. Drive it through its agent API; every "
             "call returns `{\"ok\", \"error_code\", \"message\", ...}` and never raises:",
             "",
             "```python",
             "import importlib",
             f"api = importlib.import_module(\"{api}\")",
             "```",
             "",
             "## Session",
             *_session_lines(s),
             "",
             f"## What was checked: {data.get('check', '?')}"]
    for it in items:
        lines += ["", f"### Building `{it.get('building') or '(no gml:id)'}`"]
        for o in it.get("objects") or ():
            parts = [f"Blender object `{o['name']}`", o.get("feature") or "plain mesh"]
            if o.get("gml_id"):
                parts.append(f"gml:id `{o['gml_id']}`")
            if o.get("faces") is not None:
                parts.append(f"{o['faces']} faces")
            if o.get("parent"):
                parts.append(f"parent `{o['parent']}`")
            if o.get("source"):
                parts.append(f"source: {o['source']}")
            lines.append("- " + ", ".join(parts))
        lines += _location_lines(it.get("location") or {})
        for f in it.get("findings") or ():
            lines += _finding_lines(f)
    gid = next((it.get("building") for it in items if it.get("building")), "<gml_id>")
    lines += ["",
              "## What to do",
              f"1. Confirm it is still there: `api.validate([\"{gid}\"])` (add `citydoctor=True` only for a finding "
              "CityDoctor reported: Blender does not react while it runs); then "
              f"`api.list_geometry_findings(\"{gid}\")` (known / similar / unknown, with kb_id).",
              "2. Before any change: `api.get_repair_guidance(code)`, `api.get_repair_history(code)`, "
              f"`api.preview_geometry_repair(\"{gid}\", repair)` (read-only).",
              f"3. Repair only unattended on a working copy: `api.autonomous_repair_building(\"{gid}\", workdir, "
              "source_path=<original file>)` or `api.request_targeted_repair(building, repair, mode=\"autonomous\", "
              "workdir=..., finding_code=code)`. Only catalog procedures with `autonomous: true` run; a person "
              "reviews the result later (Check tab > Changes to Review).",
              "4. What cannot be repaired: `api.findings_file(gml_id, path)`; an unknown finding: "
              "`api.record_error_incident(code, gml_id, raw=...)`. Do not invent a repair.",
              "5. Never: `api.repair`, Repair All, setting a review status, `bpy.ops.ed.undo`, disabling/enabling "
              "the add-on, deleting the user's objects or saving the .blend. Coordinates above are for looking, "
              "selecting and placing (windows, textures); do not move the building.",
              "6. Answer with: what you found, what you changed (attempt id and state), what is left for a person."]
    return "\n".join(lines) + "\n"
