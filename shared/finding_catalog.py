"""What a geometry finding or a refused repair means and what fixes it, from ``finding_catalog.json``. No bpy.

The Edit > Geometry Findings panel, the repair buttons and ``agent_api`` read it, so a user (or an agent) gets the
same explanation for every code without knowing which of the buttons applies. Add a code there, not here.

Version 2 makes it the geometry error knowledge base: repair procedures with a status (only ``verified`` is an
approved method), evidence-backed historical incidents, and an append-only incident log for new cases
(``geometry_incidents.jsonl`` next to the error journal). Agents only ever append ``candidate`` incidents; a person
promotes a status by editing the JSON (schema: ``finding_catalog.schema.json``).
"""
from __future__ import annotations

import datetime
import json
import os
import uuid

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "finding_catalog.json")
SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "finding_catalog.schema.json")
INCIDENTS_FILE = "geometry_incidents.jsonl"
INCIDENTS_ENV = "CITY_MODELER_INCIDENTS"  # another log file (tests, a project that keeps its own copy)
BLOCKING = ("unsafe", "rejected", "deprecated")
_cache: dict = {}


def _data() -> dict:
    if not _cache:
        with open(_PATH, encoding="utf-8") as f:
            _cache.update(json.load(f))
    return _cache


def finding(code: str) -> dict | None:
    """The entry for a finding code (City Modeler check or CityDoctor), or None."""
    return _data()["findings"].get(str(code))


def fixes() -> dict:
    """``{finding code: agent_api.repair code}`` for every finding a button repairs."""
    return {c: e["repair"] for c, e in _data()["findings"].items() if e.get("repair")}


def text(code: str) -> str:
    """One line for a status bar or tooltip: what it means and what to do."""
    e = finding(code)
    if not e:
        return f"{code}: no explanation in finding_catalog.json"
    do = f"Button: {e['button']}." if e.get("button") else ""
    if e.get("manual"):
        do = f"{do} By hand: {e['manual']}".strip()
    return f"{e['means']} Usually: {e['cause']} {do}".strip()


def error(code: str) -> dict | None:
    """``{"means", "do"}`` for an agent_api error code, or None."""
    return _data()["errors"].get(str(code))


def advice(codes) -> dict:
    """``{code: entry}`` for the given finding codes that the catalog knows."""
    return {c: finding(c) for c in codes if finding(c)}


def building_findings(gid: str, checked: dict, source: str = "") -> dict:
    """The findings of one building (``checked``: its entry in ``agent_api.validate`` ``buildings``) as an error file:
    every finding with its catalog meaning, where it is (centre of its rings / open edges, file coordinates, ids)
    and ``status``: ``auto`` (a repair button exists) or ``operator`` (needs a person or an agent in Blender)."""
    items = []
    for code, det in sorted((checked.get("details") or {}).items()):
        e = finding(code) or {}
        rows = [det] if isinstance(det, dict) else list(det)
        for d in rows:
            pts = [p for r in d.get("rings", []) for p in r] + [p for ed in d.get("edges", []) for p in (ed["a"], ed["b"])]
            at = [round(sum(p[i] for p in pts) / len(pts), 3) for i in range(3)] if pts else None
            items.append({"code": code, "title": e.get("title", code), "means": e.get("means"),
                          "status": "auto" if e.get("repair") else "operator", "repair": e.get("repair"),
                          "manual": e.get("manual"), "at": at,
                          "ids": {k: d[k] for k in ("polygon", "surface", "filling") if k in d},
                          "value": d.get("value_m", d.get("open_edges"))})
    for code, n in sorted((checked.get("citydoctor") or {}).items()):
        e = finding(code) or {}
        items.append({"code": code, "title": e.get("title", code), "means": e.get("means"), "count": n,
                      "source": "CityDoctor", "status": "auto" if e.get("repair") else "operator",
                      "repair": e.get("repair"), "manual": e.get("manual")})
    open_items = [i for i in items if i["code"] != "SE_POLYGON_WITHOUT_SURFACE"]
    for i in items:
        m = match(i["code"])
        i["kb"] = {"match": m["match"], "kb_id": m["kb_id"], "code": m["code"]}
    return {"schema": "city-modeler-findings/1", "gml_id": gid, "source": source,
            "open": len(open_items), "operator": sum(1 for i in open_items if i["status"] == "operator"),
            "findings": items}


# ----------------------------------------------------------------------------- knowledge base (version 2)
def catalog() -> dict:
    """The whole knowledge base as loaded (do not change it: it is shared)."""
    return _data()


def repair_entry(code: str) -> dict | None:
    """The repair procedure ``code`` (an ``agent_api.repair`` code or ``REPAIR_ALL``), or None."""
    return _data().get("repairs", {}).get(str(code))


def _canonical(code: str):
    """``(catalog code, via_alias)`` for a code the catalog names directly or as an alias, else ``(None, False)``."""
    f = _data()["findings"]
    if code in f:
        return code, False
    hits = [c for c, e in f.items() if code in (e.get("match") or {}).get("aliases", [])]
    return (hits[0], True) if len(hits) == 1 else (None, False)


def match(code: str) -> dict:
    """Is ``code`` a known error? ``match``: ``known`` (the catalog has it, directly or as an alias), ``similar``
    (unknown, but shares its first three code words with known codes: same family, different detail) or ``unknown``.
    ``conditions``: which matching conditions hold; ``similar``: the related catalog codes."""
    code = str(code or "")
    canon, alias = _canonical(code)
    if canon:
        e = _data()["findings"][canon]
        return {"match": "known", "code": canon, "kb_id": e["kb_id"], "status": e["status"], "via_alias": alias,
                "conditions": [{"condition": f"code {code} is in the catalog" + (f" as alias of {canon}" if alias else ""),
                                "satisfied": True}] + [{"condition": c, "satisfied": None}
                                                         for c in e["match"]["conditions"]],
                "similar": []}
    head = code.split("_")[:3]
    similar = sorted({c for c, e in _data()["findings"].items() for k in (c, *e["match"]["aliases"])
                      if len(head) == 3 and k.split("_")[:3] == head})
    return {"match": "similar" if similar else "unknown", "code": None, "kb_id": None, "status": None,
            "via_alias": False, "similar": similar,
            "conditions": [{"condition": f"code {code} is in the catalog", "satisfied": False}]
                          + ([{"condition": f"same family {'_'.join(head)} as {similar}", "satisfied": True}]
                             if similar else [])}


def repair_class(code: str) -> str:
    """How the UI and agents show a repair: ``verified`` (approved method), ``diagnosis`` (changes nothing),
    ``unsafe`` (unsafe / rejected / deprecated), ``unverified`` (candidate / investigating) or ``unknown``."""
    r = repair_entry(code)
    if not r:
        return "unknown"
    if r["status"] in BLOCKING:
        return "unsafe"
    if not r["changes_geometry"] and not r["changes_semantics"]:
        return "diagnosis"
    return "verified" if r["status"] == "verified" else "unverified"


def permission(repair: str, approved: bool = False) -> dict:
    """May ``request_targeted_repair`` run ``repair`` now? ``{"allowed", "decision", "reasons", "class"}``;
    ``decision`` is ``ALLOWED`` or ``NEEDS_REVIEW``. Unsafe/rejected/deprecated: never (a person uses the Blender
    button knowingly). Diagnosis: always. Verified + auto_safe: without approval. Anything else: only when
    ``approved`` - a person confirmed it in a Blender dialog (``agent_api`` checks the one-time token; a text an
    agent writes never counts)."""
    r, cls, reasons = repair_entry(repair), repair_class(repair), []
    if not r:
        reasons.append(f"{repair} is not a repair procedure of the knowledge base")
    elif cls == "unsafe":
        reasons.append(f"{repair} is {r['status']}: " + "; ".join(f"{a['approach']} -> {a['result']}"
                                                                   for a in r["failed_approaches"])[:400])
    elif cls in ("diagnosis",) or (cls == "verified" and r["auto_safe"]):
        pass
    elif not approved:
        reasons.append(f"{repair} is {r['status']} (not verified) and changes the model: a person must approve it "
                       "in Blender (bpy.ops.cgml.approve_repair('INVOKE_DEFAULT', building=..., repair=...) opens the "
                       "dialog; only their OK grants it)")
    return {"allowed": not reasons, "decision": "NEEDS_REVIEW" if reasons else "ALLOWED", "reasons": reasons,
            "class": cls}


def guidance(code: str) -> dict:
    """What to do about finding ``code``: the repair procedures with their class (verified / unverified / unsafe /
    diagnosis), what to do by hand, approaches that failed before, confirmed vs suspected causes and the next step."""
    m = match(code)
    if m["match"] != "known":
        return {"match": m, "repairs": [], "manual": None, "failed_approaches": [], "root_causes": [],
                "next_step": ("Unknown finding: record it (record_error_incident) and ask a person. No repair is "
                              "known for it" + (f"; related known codes: {m['similar']}" if m["similar"] else "") + ".")}
    e = _data()["findings"][m["code"]]
    reps = []
    for rc in e["repairs"]:
        r = repair_entry(rc) or {}
        reps.append({"repair": rc, "kb_id": r.get("kb_id"), "title": r.get("title"), "status": r.get("status"),
                     "class": repair_class(rc), "approved_method": repair_class(rc) == "verified",
                     "requires_approval": r.get("requires_approval", True), "preconditions": r.get("preconditions", []),
                     "may_modify": r.get("may_modify", []), "preservation": r.get("preservation")})
    failed = [{"repair": rc, **a} for rc in e["repairs"] for a in (repair_entry(rc) or {}).get("failed_approaches", [])]
    usable = [r for r in reps if r["class"] in ("verified", "diagnosis")]
    if usable:
        nxt = f"Run {usable[0]['repair']} ({usable[0]['class']}), then validate again."
    elif any(r["class"] == "unverified" for r in reps):
        r0 = next(r for r in reps if r["class"] == "unverified")
        nxt = (f"No verified repair. preview_geometry_repair(building, '{r0['repair']}'), check the preconditions, "
               f"and ask a person to approve it in the Approve Repair dialog; or by hand: "
               f"{e['manual'] or 'see the explanation'}")
    else:
        nxt = f"No automatic repair is allowed. By hand with a person: {e['manual'] or 'document the finding'}"
    return {"match": m, "title": e["title"], "means": e["means"], "category": e["category"],
            "citygml": e["citygml"], "symptoms": e["symptoms"], "root_causes": e["root_causes"], "repairs": reps,
            "manual": e["manual"], "failed_approaches": failed, "next_step": nxt}


def history(code: str) -> dict:
    """Earlier cases of finding (or repair) ``code``: historical incidents of the catalog and the incident log."""
    canon = _canonical(str(code))[0] or str(code)
    linked = set((_data()["findings"].get(canon) or {}).get("incidents", []))
    hist = [{"incident_id": i, **inc} for i, inc in sorted(_data()["incidents"].items())
            if i in linked or canon in inc["finding_codes"] or inc["repair"] == canon]
    log = [r for r in incidents() if canon in (r.get("finding_code"), r.get("repair"))]
    return {"code": canon, "historical": hist, "recorded": log,
            "failed": [h for h in hist if h["outcome"] in ("worsened", "worsened_then_fixed", "open")]
                      + [r for r in log if r["decision"] in ("REJECTED", "FAILED")]}


# ----------------------------------------------------------------------------- incident log (append-only)
def incidents_path() -> str:
    env = os.environ.get(INCIDENTS_ENV)
    if env:
        return env
    from . import error_journal
    return os.path.join(os.path.dirname(error_journal.journal_path()), INCIDENTS_FILE)


def incidents() -> list:
    """Every recorded incident, oldest first (a damaged line is skipped, never fatal)."""
    path, out = incidents_path(), []
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    return out


def record_incident(*, kind, building_id=None, finding_code=None, repair=None, decision="RECORDED", approval=None,
                    raw=None, evidence=None, note="") -> dict:
    """Append one ``candidate`` incident (schema ``runtime_incident``) and return it. Never sets another status."""
    from . import error_journal
    now = datetime.datetime.now(datetime.timezone.utc)
    m = match(finding_code) if finding_code else {"match": "unknown"}
    rec = {"schema": "city-modeler-incident/1",
           "incident_id": f"INC-{now:%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}", "time": now.isoformat(timespec="seconds"),
           "kind": kind, "status": "candidate", "building_id": building_id, "finding_code": finding_code,
           "kb_match": m["match"], "repair": repair, "decision": decision, "approval": approval,
           "raw": raw, "evidence": evidence or {}, "note": str(note or ""), "versions": error_journal._versions()}
    path = incidents_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, default=str) + "\n")
    return rec


# ----------------------------------------------------------------------------- protected state (pure comparisons)
def roof_changes(before: dict, after: dict) -> list:
    """``before``/``after``: ``{roof surface id: sorted polygon corner tuples}``. What changed (empty = nothing)."""
    out = [f"roof {k} removed or retyped" for k in sorted(set(before) - set(after))]
    out += [f"roof {k} added" for k in sorted(set(after) - set(before))]
    out += [f"roof {k} geometry changed" for k in sorted(set(before) & set(after)) if before[k] != after[k]]
    return out


def association_changes(before: dict, after: dict) -> list:
    """``{window/door id: wall id}`` before and after. Openings that changed wall, appeared or disappeared."""
    out = [f"{k}: wall {before[k]} -> {after.get(k, 'removed')}" for k in sorted(before) if after.get(k) != before[k]]
    return out + [f"{k}: new opening on {after[k]}" for k in sorted(set(after) - set(before))]
