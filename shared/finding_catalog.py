"""What a geometry finding or a refused repair means and what fixes it, from ``finding_catalog.json``. No bpy.

The Check tab, the repair buttons and ``agent_api`` read it, so a user (or an agent) gets the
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


def permission(repair: str, approved: bool = False, mode: str = "manual") -> dict:
    """May ``request_targeted_repair`` run ``repair`` now? ``{"allowed", "decision", "reasons", "class", "mode"}``;
    ``decision`` is ``ALLOWED`` or ``NEEDS_REVIEW``. Unsafe/rejected/deprecated: never, in any mode. Diagnosis:
    always.

    ``mode="autonomous"`` (an agent alone, deferred human review): only procedures with ``autonomous: true``
    (status investigating or verified, preconditions and expected changes stated; schema-enforced). They run on a
    working copy and their result waits for a person's review afterwards.

    ``mode="manual"`` (a person present): verified + auto_safe without approval; anything else only when
    ``approved`` - the person pressed OK in a Blender dialog (``agent_api`` checks its one-time token; a text an
    agent writes never counts)."""
    r, cls, reasons = repair_entry(repair), repair_class(repair), []
    if mode not in ("manual", "autonomous"):
        reasons.append(f"mode must be 'manual' or 'autonomous' (got {mode!r})")
    elif not r:
        reasons.append(f"{repair} is not a repair procedure of the knowledge base")
    elif cls == "unsafe":
        reasons.append(f"{repair} is {r['status']}: " + "; ".join(f"{a['approach']} -> {a['result']}"
                                                                   for a in r["failed_approaches"])[:400])
    elif cls in ("diagnosis",) or (cls == "verified" and r["auto_safe"]):
        pass
    elif mode == "autonomous":
        if not r.get("autonomous"):
            reasons.append(f"{repair} is not allowed unattended ({r['preservation']}); it waits for a person "
                           "(review queue, or the Approve Repair dialog in manual mode)")
    elif not approved:
        reasons.append(f"{repair} is {r['status']} (not verified) and changes the model: in manual mode a person must "
                       "approve it in Blender (bpy.ops.cgml.approve_repair('INVOKE_DEFAULT', building=..., repair=...) "
                       "opens the dialog; only their OK grants it). Unattended work uses mode='autonomous'.")
    return {"allowed": not reasons, "decision": "NEEDS_REVIEW" if reasons else "ALLOWED", "reasons": reasons,
            "class": cls, "mode": mode}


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
                     "requires_approval": r.get("requires_approval", True), "autonomous": bool(r.get("autonomous")),
                     "preconditions": r.get("preconditions", []),
                     "may_modify": r.get("may_modify", []), "preservation": r.get("preservation")})
    failed = [{"repair": rc, **a} for rc in e["repairs"] for a in (repair_entry(rc) or {}).get("failed_approaches", [])]
    usable = [r for r in reps if r["class"] in ("verified", "diagnosis")]
    if usable:
        nxt = f"Run {usable[0]['repair']} ({usable[0]['class']}), then validate again."
    elif any(r["class"] == "unverified" for r in reps):
        r0 = next(r for r in reps if r["class"] == "unverified")
        auto = next((r for r in reps if r["class"] == "unverified" and r["autonomous"]), None)
        nxt = (f"No verified repair. Unattended: request_targeted_repair(building, '{auto['repair']}', "
               f"mode='autonomous', workdir=...) on a working copy; the result waits for a person's review. "
               if auto else f"No verified repair and none allowed unattended ({r0['repair']} needs a person). ")
        nxt += f"By hand: {e['manual'] or 'see the explanation'}"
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


def new_id() -> str:
    """Id of an incident / repair attempt (``INC-<UTC time>-<6 hex>``)."""
    return f"INC-{datetime.datetime.now(datetime.timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}"


def record_incident(*, kind, building_id=None, finding_code=None, repair=None, decision="RECORDED", approval=None,
                    raw=None, evidence=None, note="", incident_id=None) -> dict:
    """Append one ``candidate`` incident (schema ``runtime_incident``) and return it. Never sets another status."""
    from . import error_journal
    now = datetime.datetime.now(datetime.timezone.utc)
    m = match(finding_code) if finding_code else {"match": "unknown"}
    rec = {"schema": "city-modeler-incident/1",
           "incident_id": incident_id or new_id(), "time": now.isoformat(timespec="seconds"),
           "kind": kind, "status": "candidate", "building_id": building_id, "finding_code": finding_code,
           "kb_match": m["match"], "repair": repair, "decision": decision, "approval": approval,
           "raw": raw, "evidence": evidence or {}, "note": str(note or ""), "versions": error_journal._versions()}
    path = incidents_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, default=str) + "\n")
    return rec


# ----------------------------------------------------------------------------- review queue (append-only)
REVIEW_FILE = "geometry_review.jsonl"
REVIEW_STATES = ("NOT_ATTEMPTED", "REPAIR_RUNNING", "AUTO_VALIDATED", "AUTO_REJECTED", "NEEDS_HUMAN_REVIEW",
                 "HUMAN_APPROVED", "HUMAN_REJECTED")
PENDING_STATES = ("REPAIR_RUNNING", "AUTO_VALIDATED", "NEEDS_HUMAN_REVIEW")  # not a usable result yet


def review_path() -> str:
    """The review queue lives next to the incident log (so ``CITY_MODELER_INCIDENTS`` moves both)."""
    return os.path.join(os.path.dirname(incidents_path()) or ".", REVIEW_FILE)


def review_event(attempt_id: str, state: str, by: str, **fields) -> dict:
    """Append one state change of a repair attempt (schema ``review_event``). The file is the persistent record:
    a crash, a closed Blender or another session lose nothing."""
    if state not in REVIEW_STATES:
        raise ValueError(f"state must be one of {REVIEW_STATES} (got {state!r})")
    ev = {"schema": "city-modeler-review/1", "attempt_id": attempt_id,
          "time": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "state": state,
          "by": str(by), **fields}
    path = review_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(ev, default=str) + "\n")
        f.flush()
        os.fsync(f.fileno())  # REPAIR_RUNNING must be on disk before the repair can crash
    return ev


def review_queue(building_id=None, state=None) -> list:
    """One item per repair attempt: its current ``state``, every field ever recorded for it (later events win) and its
    ``history`` (all events). Newest attempt first. A damaged line is skipped."""
    items, path = {}, review_path()
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                it = items.setdefault(ev["attempt_id"], {"history": []})
                it["history"].append({k: ev[k] for k in ("time", "state", "by") if k in ev}
                                     | ({"note": ev["note"]} if ev.get("note") else {}))
                it.update({k: v for k, v in ev.items() if k not in ("schema", "time", "by")})
                it["updated"] = ev["time"]
    out = [it for it in items.values() if (building_id is None or it.get("building_id") == building_id)
           and (state is None or it["state"] == state)]
    return sorted(out, key=lambda it: it["history"][0]["time"], reverse=True)


_review_cache: dict = {"key": None, "items": []}


def review_queue_shown() -> list:
    """``review_queue()`` for the panels: read again only when the file changed. Do not change the items."""
    path = review_path()
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
    except OSError:
        key = (path, None, None)
    if _review_cache["key"] != key:
        _review_cache.update(items=review_queue(), key=key)
    return _review_cache["items"]


def review_todo(items, in_scene) -> tuple:
    """What a person has to decide now, from ``review_queue()`` (newest first) and the gml_ids in the scene.

    Only the newest attempt per (building, repair) counts: an older waiting attempt of the same repair is
    superseded by it (shown as ``earlier``, never decided twice). Returns ``(rows, elsewhere)``: rows
    ``{"item", "earlier"}`` for buildings in the scene whose newest attempt waits, and how many wait for
    buildings that are not in it. Display only: no state is changed."""
    latest, earlier = {}, {}
    for it in items:
        k = (it.get("building_id"), it.get("repair"))
        if it["state"] == "AUTO_VALIDATED":   # it changed nothing: an earlier draft of that repair still waits
            continue
        if k in latest:
            earlier[k] = earlier.get(k, 0) + (it["state"] == "NEEDS_HUMAN_REVIEW")
        else:
            latest[k] = it
    waiting = [(k, it) for k, it in latest.items() if it["state"] == "NEEDS_HUMAN_REVIEW"]
    rows = [{"item": it, "earlier": earlier.get(k, 0)} for k, it in waiting if k[0] in in_scene]
    return rows, len(waiting) - len(rows)


def review_effect(it) -> str:
    """One line for a person: what the repair did to the finding it was run for, and what it moved."""
    code = it.get("finding_code") or ""

    def count(findings):
        return sum(n for k, n in (findings or {}).items() if k.split(":")[-1] == code)

    b, a = count(it.get("findings_before")), count(it.get("findings_after"))
    gc = it.get("geometry_changes") or {}
    moved = len(gc.get("changed") or []) + len(gc.get("created") or []) + len(gc.get("deleted") or [])
    if not moved and b == a:
        return "changed nothing"
    return f"{code}: {b} -> {a}" + (f", {moved} part(s) changed" if moved else "")


# ----------------------------------------------------------------------------- justified surface repair (pure)
# Roof policy "justified" (2026-12-10, replaces "no roof polygon may change" for autonomous repairs): a repair may
# correct a DEFECTIVE polygon (off its plane, needle) by the smallest change, never invent or remove architecture.
# Every changed polygon gets one class; only the first two may stay, the other two make the guard roll back.
SURFACE_CHANGE_CLASSES = ("UNCHANGED", "JUSTIFIED_GEOMETRY_REPAIR", "UNSUPPORTED_ARCHITECTURAL_CHANGE",
                          "UNEXPECTED_GEOMETRY_CHANGE")
SURFACE_REPAIR_LIMITS = {
    "planar_m": 0.01,           # CityDoctor's planarity distance: above it a polygon is defective
    "max_move_m": 0.05,         # shell_redraw.REDRAW_BENT_M: a bend larger than this is redrawn, never flattened
    "move_per_deviation": 2.0,  # a flattened corner moves at most this times the polygon's own deviation (+ slack)
    "move_slack_m": 0.002,
    "on_edge_m": 0.005,         # an inserted corner must lie this close to an old edge: geometry_repair.t_junctions
                                # tolerance (5 mm); measured on DEHHALKAJ0000yxy: welded neighbour corners 0.7-3.7 mm off
    "max_area_change": 0.01,    # relative area change of one polygon
    "area_slack_m2": 0.01,
    "max_normal_deg": 2.0,      # orientation change of a polygon larger than this is not a correction
    "sliver_m": 0.005,          # shell_redraw.SLIVER_M: narrower polygons are needles (degenerate)
}


def _v(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dist(a, b):
    return sum(c * c for c in _v(a, b)) ** 0.5


def ring_normal(ring):
    """Newell normal (not normalised; its length is twice the area)."""
    n = [0.0, 0.0, 0.0]
    for a, b in zip(ring, list(ring[1:]) + list(ring[:1])):
        n[0] += (a[1] - b[1]) * (a[2] + b[2])
        n[1] += (a[2] - b[2]) * (a[0] + b[0])
        n[2] += (a[0] - b[0]) * (a[1] + b[1])
    return n


def ring_area(ring):
    return sum(c * c for c in ring_normal(ring)) ** 0.5 / 2.0


def ring_deviation(ring):
    """Largest corner distance from the Newell plane through the centroid (CityDoctor's planarity distance)."""
    if len(ring) < 4:
        return 0.0
    n = ring_normal(ring)
    ln = sum(c * c for c in n) ** 0.5
    if not ln:
        return 0.0
    n = [c / ln for c in n]
    c = [sum(p[k] for p in ring) / len(ring) for k in range(3)]
    return max(abs(sum((p[k] - c[k]) * n[k] for k in range(3))) for p in ring)


def _normal_angle(a, b):
    import math
    na, nb = ring_normal(a), ring_normal(b)
    la, lb = sum(c * c for c in na) ** 0.5, sum(c * c for c in nb) ** 0.5
    if not la or not lb:
        return 0.0
    return math.degrees(math.acos(max(-1.0, min(1.0, sum(x * y for x, y in zip(na, nb)) / (la * lb)))))


def _seg_dist(p, a, b):
    ab, ap = _v(b, a), _v(p, a)
    L = sum(c * c for c in ab)
    t = 0.0 if not L else max(0.0, min(1.0, sum(x * y for x, y in zip(ab, ap)) / L))
    return _dist(p, (a[0] + t * ab[0], a[1] + t * ab[1], a[2] + t * ab[2]))


def _edges(ring):
    return list(zip(ring, list(ring[1:]) + list(ring[:1])))


def _sliver(ring, limits):
    if len(ring) < 3:
        return True
    longest = max(_dist(a, b) for a, b in _edges(ring))
    return not longest or 2.0 * ring_area(ring) / longest < limits["sliver_m"]


def _ckey(p, nd=4):
    return tuple(round(c, nd) for c in p)


def _key_ring(ring, nd=5):
    return tuple(sorted(_ckey(p, nd) for p in ring))


def _pair(b, a, limits):
    """``b`` (before) and ``a`` (after) are the same polygon if every old corner has its own new corner within
    2 x max_move and every extra new corner lies on an old edge. Returns (max corner move, inserted corners) or None."""
    if len(a) < len(b):
        return None
    moves, used = [], set()
    for p in b:
        j = min(range(len(a)), key=lambda k: _dist(p, a[k]))
        d = _dist(p, a[j])
        if d > limits["max_move_m"] * 2 or j in used:
            return None
        used.add(j)
        moves.append(d)
    edges = _edges(b)
    offsets = [min(_seg_dist(q, e0, e1) for e0, e1 in edges) for k, q in enumerate(a) if k not in used]
    if any(o > limits["on_edge_m"] + max(moves) for o in offsets):
        return None
    return max(moves), len(a) - len(b), max(offsets, default=0.0)


def classify_surface_changes(before: list, after: list, limits: dict | None = None) -> dict:
    """``before``/``after``: ``[{"surface_id", "type", "ring": [(x, y, z), ...]}]`` (one entry per polygon, ordered
    corners, world metres) of the surfaces a repair may touch. Every polygon that differs gets a class:

    - ``JUSTIFIED_GEOMETRY_REPAIR``: corners inserted on existing edges (T-junction weld, nothing moves); or a
      defective polygon (off-plane > planar_m) whose corners moved by at most ``move_per_deviation`` x its deviation
      (<= max_move_m), area and orientation kept; or a corner move inherited from a defective neighbour that shares
      the corner; or a removed needle (narrower than sliver_m); or a defective polygon replaced by planar pieces on
      its own outline with the same area.
    - ``UNEXPECTED_GEOMETRY_CHANGE``: a polygon that was not defective moved, or moved more than the bound, or
      changed area or orientation.
    - ``UNSUPPORTED_ARCHITECTURAL_CHANGE``: a sound polygon removed, a new polygon not on a removed defective
      polygon's outline, or the total area changed beyond the limit.

    Returns ``{"ok", "counts", "changes": [...], "unchanged": n, "limits"}``; ``ok`` is False when any change is in
    the last two classes."""
    from collections import Counter
    L = dict(SURFACE_REPAIR_LIMITS, **(limits or {}))
    by_key = {}
    for i, x in enumerate(after):
        by_key.setdefault(_key_ring(x["ring"]), []).append(i)
    unchanged, taken, done = 0, set(), set()
    # identical twins (a hole ring and a polygon on the same corners) pair by polygon id first, then by corners only
    for same_id in (True, False):
        for j, x in enumerate(before):
            if j in done:
                continue
            cand = [i for i in by_key.get(_key_ring(x["ring"]), []) if i not in taken
                    and (not same_id or after[i].get("polygon_id", "") == x.get("polygon_id", ""))]
            if cand:
                taken.add(cand[0])
                done.add(j)
                unchanged += 1
    kept_b = [x for j, x in enumerate(before) if j not in done]
    pool = [x for i, x in enumerate(after) if i not in taken]
    defective = [x for x in before if ring_deviation(x["ring"]) > L["planar_m"] or _sliver(x["ring"], L)]
    defective_corners = {_ckey(p, 3) for x in defective for p in x["ring"]}
    changes = []

    def rec(cls, why, b=(), a=(), **m):
        ref = (list(b) + list(a) + [{}])[0]
        changes.append({"class": cls, "reason": why, "surface_id": ref.get("surface_id"), "type": ref.get("type"),
                        "polygon_ids": sorted({x.get("polygon_id") or "" for x in list(b) + list(a)} - {""}),
                        "before": [[list(p) for p in x["ring"]] for x in b],
                        "after": [[list(p) for p in x["ring"]] for x in a], **m})

    removed = []
    for b in kept_b:
        best = None
        for a in pool:
            if a.get("type") != b.get("type"):
                continue
            pr = _pair(b["ring"], a["ring"], L)
            if pr and (best is None or pr[0] < best[1][0]):
                best = (a, pr)
        if best is None:
            removed.append(b)
            continue
        a, (move, inserted, offset) = best
        pool.remove(a)
        dev_b, dev_a = ring_deviation(b["ring"]), ring_deviation(a["ring"])
        ab, aa = ring_area(b["ring"]), ring_area(a["ring"])
        ang = _normal_angle(b["ring"], a["ring"]) if ab > 0.01 else 0.0
        m = dict(max_move_m=round(move, 6), inserted_corners=inserted, insert_offset_m=round(offset, 6),
                 deviation_before_m=round(dev_b, 6),
                 deviation_after_m=round(dev_a, 6), area_before_m2=round(ab, 6), area_after_m2=round(aa, 6),
                 normal_change_deg=round(ang, 4))
        shape_ok = abs(aa - ab) <= max(L["max_area_change"] * ab, L["area_slack_m2"]) and ang <= L["max_normal_deg"]
        if move <= 1e-6:
            if shape_ok and dev_a <= max(L["planar_m"], dev_b):
                rec("JUSTIFIED_GEOMETRY_REPAIR", f"{inserted} corner(s) inserted on existing edges ({offset * 1000:.1f} "
                    "mm off at most), no corner moved", [b], [a], **m)
            else:
                rec("UNEXPECTED_GEOMETRY_CHANGE", "corners inserted but area/orientation changed", [b], [a], **m)
            continue
        own = dev_b > L["planar_m"]
        bound = min(L["max_move_m"], L["move_per_deviation"] * dev_b + L["move_slack_m"])
        moved = [p for p in b["ring"] if min(_dist(p, q) for q in a["ring"]) > 1e-6]
        induced = bool(moved) and all(_ckey(p, 3) in defective_corners for p in moved)
        if not shape_ok:
            rec("UNEXPECTED_GEOMETRY_CHANGE", "area or orientation changed beyond the correction limits", [b], [a], **m)
        elif move > L["max_move_m"]:
            rec("UNEXPECTED_GEOMETRY_CHANGE", f"corner moved {move:.3f} m > {L['max_move_m']} m (bent polygons are "
                "redrawn, not flattened)", [b], [a], **m)
        elif own and move <= bound:
            rec("JUSTIFIED_GEOMETRY_REPAIR", f"non-planar polygon ({dev_b * 1000:.1f} mm) flattened, corners moved "
                f"<= {move * 1000:.1f} mm", [b], [a], **m)
        elif induced:
            rec("JUSTIFIED_GEOMETRY_REPAIR", "shared corner moved with a flattened defective neighbour", [b], [a],
                induced=True, **m)
        else:
            rec("UNEXPECTED_GEOMETRY_CHANGE", "a polygon that was not defective moved" if not own else
                f"corner moved {move * 1000:.1f} mm > {bound * 1000:.1f} mm allowed for a {dev_b * 1000:.1f} mm "
                "deviation", [b], [a], **m)
    for b in sorted(removed, key=lambda x: -ring_area(x["ring"])):  # pieces first, the needle rule only without
        corners = b["ring"]
        # planar pieces use the polygon's own corners only (a 5 mm edge tolerance would let a needle claim them) and,
        # when the repair names them, carry its polygon id (<id> / <id>_p<k>)
        pid = b.get("polygon_id") or ""
        pieces = [a for a in pool if a.get("type") == b.get("type") and a.get("surface_id") == b.get("surface_id")
                  and (not pid or not a.get("polygon_id") or a["polygon_id"] == pid
                       or a["polygon_id"].startswith(pid + "_p"))
                  and all(min(_dist(q, p) for p in corners) <= 1e-6 for q in a["ring"])]
        ab, ap = ring_area(corners), sum(ring_area(a["ring"]) for a in pieces)
        if (pieces and (ring_deviation(corners) > L["planar_m"] or _sliver(corners, L))
                and abs(ap - ab) <= max(L["max_area_change"] * ab, L["area_slack_m2"])
                and all(ring_deviation(a["ring"]) <= L["planar_m"] for a in pieces)):
            for a in pieces:
                pool.remove(a)
            rec("JUSTIFIED_GEOMETRY_REPAIR", f"{'needle' if _sliver(corners, L) else 'bent'} polygon redrawn as "
                f"{len(pieces)} planar piece(s) on its own corners", [b], pieces, area_before_m2=round(ab, 6), area_after_m2=round(ap, 6))
        elif _sliver(corners, L) and not pieces:
            rec("JUSTIFIED_GEOMETRY_REPAIR", "needle polygon (degenerate) removed", [b], [],
                area_before_m2=round(ab, 6))
        else:
            rec("UNSUPPORTED_ARCHITECTURAL_CHANGE", "a polygon that was not a needle was removed without planar "
                "pieces on its outline", [b], [], area_before_m2=round(ab, 6))
    for a in pool:
        rec("UNSUPPORTED_ARCHITECTURAL_CHANGE", "new polygon that does not redraw a removed defective polygon",
            [], [a], area_after_m2=round(ring_area(a["ring"]), 6))
    tb = sum(ring_area(x["ring"]) for x in before)
    ta = sum(ring_area(x["ring"]) for x in after)
    if tb and abs(ta - tb) > max(L["max_area_change"] * tb, L["area_slack_m2"]):
        rec("UNSUPPORTED_ARCHITECTURAL_CHANGE", f"total area {tb:.3f} -> {ta:.3f} m2")
    counts = Counter(c["class"] for c in changes)
    counts["UNCHANGED"] = unchanged
    bad = counts["UNSUPPORTED_ARCHITECTURAL_CHANGE"] + counts["UNEXPECTED_GEOMETRY_CHANGE"]
    return {"ok": not bad, "counts": dict(counts), "changes": changes, "unchanged": unchanged, "limits": L}


def surface_change_problems(cls: dict) -> list:
    """The guard's problem lines of ``classify_surface_changes`` (empty = the change may stay)."""
    return [f"{c['type']} {c['surface_id']}: {c['class']}: {c['reason']}" for c in cls["changes"]
            if c["class"] in ("UNSUPPORTED_ARCHITECTURAL_CHANGE", "UNEXPECTED_GEOMETRY_CHANGE")]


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


def identity_changes(before: dict, after: dict) -> list:
    """``{surface / installation / part id: type}`` before and after. A source object that disappeared or changed
    type, or a new object other than a ClosureSurface, changes the building's identity."""
    out = [f"{k}: {before[k]} removed" for k in sorted(set(before) - set(after)) if before[k] != "ClosureSurface"]
    out += [f"{k}: {before[k]} -> {after[k]}" for k in sorted(set(before) & set(after)) if before[k] != after[k]]
    return out + [f"{k}: new {after[k]}" for k in sorted(set(after) - set(before)) if after[k] != "ClosureSurface"]
