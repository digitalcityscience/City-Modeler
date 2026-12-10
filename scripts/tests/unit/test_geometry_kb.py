"""Geometry error knowledge base (finding_catalog.json v2): recovery of version 1, schema, matching, repair
permission, incident log. No bpy. Acceptance ids T01, T05, T06, T11, T12 of the KB task.

Run: cd scripts/tests/unit && PYTHONPATH=<repo> python -m pytest -q test_geometry_kb.py   (needs jsonschema)"""
import copy
import importlib
import json
import os

import pytest

from shared import finding_catalog as fc

HERE = os.path.dirname(os.path.abspath(__file__))
V1 = os.path.join(HERE, "fixtures", "finding_catalog_v1.json")  # shared/finding_catalog.json at 1c66f18
V1_FIELDS = ("title", "means", "cause", "repair", "button", "manual")


@pytest.fixture
def log(tmp_path, monkeypatch):
    path = tmp_path / "incidents.jsonl"
    monkeypatch.setenv(fc.INCIDENTS_ENV, str(path))
    return path


def _validator(defn=None):
    jsonschema = pytest.importorskip("jsonschema")
    with open(fc.SCHEMA_PATH, encoding="utf-8") as f:
        schema = json.load(f)
    jsonschema.Draft202012Validator.check_schema(schema)
    if defn:
        schema = {**schema, "$ref": f"#/$defs/{defn}"}
        for k in ("required", "properties", "additionalProperties", "type"):
            schema.pop(k, None)
    return jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker())


# T01: what version 1 knew is still there, unchanged
def test_t01_every_version_1_finding_and_error_is_kept_unchanged():
    with open(V1, encoding="utf-8") as f:
        v1 = json.load(f)
    kb = fc.catalog()
    for code, e in v1["findings"].items():
        assert {k: kb["findings"][code][k] for k in V1_FIELDS} == e, code
    for code, e in v1["errors"].items():
        assert kb["errors"][code] == e, code
    assert fc.fixes() == {c: e["repair"] for c, e in v1["findings"].items() if e["repair"]}
    assert fc.text("GE_S_NOT_CLOSED").startswith(v1["findings"]["GE_S_NOT_CLOSED"]["means"])


def test_catalog_is_valid_against_its_schema():
    errors = sorted(_validator().iter_errors(fc.catalog()), key=str)
    assert not errors, [f"{list(e.path)}: {e.message}" for e in errors[:5]]


def test_verified_without_evidence_is_refused_by_the_schema():
    kb = copy.deepcopy(fc.catalog())
    kb["repairs"]["GE_P_NON_PLANAR"]["status"] = "verified"  # an agent "promoting" a repair on its own
    assert list(_validator().iter_errors(kb))
    kb = copy.deepcopy(fc.catalog())
    kb["repairs"]["GE_REDRAW"]["auto_safe"] = True  # geometry-changing repair cannot be auto-safe
    assert list(_validator().iter_errors(kb))


def test_no_repair_is_verified_and_unsafe_ones_carry_their_failure():
    reps = fc.catalog()["repairs"]
    assert not [c for c, r in reps.items() if r["status"] == "verified"]  # nobody approved one yet
    for c in ("SE_BS_UNFRAGMENTED", "CGML_FILLING_RELINK", "REPAIR_ALL"):
        assert reps[c]["status"] == "unsafe" and reps[c]["failed_approaches"], c


def test_every_reference_resolves_and_ids_are_unique():
    kb = fc.catalog()
    for code, e in kb["findings"].items():
        assert set(e["repairs"]) <= set(kb["repairs"]), code
        assert set(e["incidents"]) <= set(kb["incidents"]), code
        assert e["repair"] is None or e["repair"] in e["repairs"], code
    for code, r in kb["repairs"].items():
        for a in r["failed_approaches"]:
            assert set(a["incidents"]) <= set(kb["incidents"]), code
    ids = [e["kb_id"] for e in kb["findings"].values()] + [r["kb_id"] for r in kb["repairs"].values()]
    assert len(ids) == len(set(ids))  # T11: one case id per record


def test_cm017_is_discoverable_as_a_failed_repair_of_windows_without_hole():
    h = fc.history("CGML_FILLING_WITHOUT_HOLE")
    assert "CM-017" in [i["incident_id"] for i in h["failed"]]
    g = fc.guidance("CGML_FILLING_WITHOUT_HOLE")
    assert [r["class"] for r in g["repairs"]] == ["unsafe"]
    assert any("Repair All" in a["approach"] or "Split Bent" in a["approach"] or "relink" in a["approach"].lower()
               for a in g["failed_approaches"])
    assert "No automatic repair is allowed" in g["next_step"]


def test_match_known_alias_similar_unknown():
    assert fc.match("GE_S_NOT_CLOSED")["match"] == "known"
    m = fc.match("GE_P_NON_PLANAR_POLYGON_NORMALS_DEVIATION")
    assert m["match"] == "known" and m["via_alias"] and m["code"] == "GE_P_NON_PLANAR_POLYGON_DISTANCE_PLANE"
    m = fc.match("GE_S_NOT_CLOSED_SOMETHING_NEW")
    assert m["match"] == "similar" and "GE_S_NOT_CLOSED" in m["similar"] and m["code"] is None
    assert fc.match("XX_NEVER_SEEN")["match"] == "unknown"


# T05: a documented unsafe repair is flagged, never a routine fix, even with an approval
def test_t05_unsafe_repair_needs_review_even_with_approval():
    for code in ("SE_BS_UNFRAGMENTED", "CGML_FILLING_RELINK", "REPAIR_ALL"):
        p = fc.permission(code, approved=True)
        assert not p["allowed"] and p["decision"] == "NEEDS_REVIEW" and p["class"] == "unsafe", code


def test_unverified_needs_a_person_diagnosis_does_not():
    assert fc.permission("GE_P_NON_PLANAR")["decision"] == "NEEDS_REVIEW"
    assert fc.permission("GE_P_NON_PLANAR", approved=True)["allowed"]  # approved = a dialog token checked by agent_api
    assert fc.permission("GE_S_SELF_INTERSECTION")["allowed"]
    assert not fc.permission("MAKE_IT_NICE", approved=True)["allowed"]
    with pytest.raises(TypeError):  # a text approval is no longer accepted at all
        fc.permission("GE_P_NON_PLANAR", approval="the user said yes")


# T06: an unknown finding gives a candidate incident, never an invented repair
def test_t06_unknown_finding_creates_candidate_without_repair(log):
    g = fc.guidance("XX_NEVER_SEEN")
    assert g["repairs"] == [] and g["failed_approaches"] == [] and "record" in g["next_step"]
    rec = fc.record_incident(kind="finding", building_id="B1", finding_code="XX_NEVER_SEEN", raw={"n": 3})
    assert rec["status"] == "candidate" and rec["kb_match"] == "unknown" and rec["repair"] is None
    assert not list(_validator("runtime_incident").iter_errors(rec))
    assert "XX_NEVER_SEEN" not in fc.catalog()["findings"]  # the catalog itself is not touched


# T12: a recorded incident is read back by a fresh session (new module state, same file)
def test_t12_incident_survives_a_new_session(log):
    rec = fc.record_incident(kind="repair", building_id="B1", finding_code="GE_S_NOT_CLOSED",
                             repair="GE_S_NOT_CLOSED", decision="REJECTED", approval="tester", note="roof moved")
    fresh = importlib.reload(fc)
    try:
        back = [r for r in fresh.incidents() if r["incident_id"] == rec["incident_id"]]
        assert back == [json.loads(json.dumps(rec))]
        assert rec["incident_id"] in [r["incident_id"] for r in fresh.history("GE_S_NOT_CLOSED")["failed"]]
    finally:
        importlib.reload(fresh)


def test_damaged_log_line_is_skipped(log):
    fc.record_incident(kind="finding", finding_code="GE_S_NOT_CLOSED")
    with open(log, "a", encoding="utf-8") as f:
        f.write("{not json\n")
    assert len(fc.incidents()) == 1


def test_roof_and_association_comparisons():
    roof = {"R1": [((0, 0, 1), (1, 0, 1), (1, 1, 1))]}
    assert fc.roof_changes(roof, copy.deepcopy(roof)) == []
    moved = {"R1": [((0, 0, 1.000001), (1, 0, 1), (1, 1, 1))]}
    assert fc.roof_changes(roof, moved) == ["roof R1 geometry changed"]
    assert fc.roof_changes(roof, {}) == ["roof R1 removed or retyped"]
    assert fc.association_changes({"W1": "wallA"}, {"W1": "wallB"}) == ["W1: wall wallA -> wallB"]
    assert fc.association_changes({"W1": "wallA"}, {"W1": "wallA", "W2": "wallA"}) == ["W2: new opening on wallA"]


def test_building_findings_file_names_the_case():
    rep = fc.building_findings("B1", {"details": {}, "citydoctor": {"GE_S_NOT_CLOSED": 2, "XX_NEW": 1}})
    kb = {i["code"]: i["kb"] for i in rep["findings"]}
    assert kb["GE_S_NOT_CLOSED"]["kb_id"] == "KB-F-003" and kb["XX_NEW"]["match"] == "unknown"


# ---- autonomous mode and deferred review (no Blender)
def test_autonomous_permission_follows_the_catalog():
    assert fc.permission("GE_P_NON_PLANAR", mode="autonomous")["allowed"]  # investigating + autonomous: true
    assert fc.permission("GE_S_NOT_CLOSED", mode="autonomous")["allowed"]
    for code in ("GE_S_NOT_CLOSED_FILL", "SE_BS_UNFRAGMENTED", "CGML_FILLING_RELINK", "REPAIR_ALL", "INVENTED"):
        p = fc.permission(code, mode="autonomous", approved=True)
        assert not p["allowed"] and p["decision"] == "NEEDS_REVIEW", code
    assert not fc.permission("GE_P_NON_PLANAR", mode="sudo")["allowed"]


def test_schema_refuses_autonomous_unsafe_or_candidate():
    for code, change in (("SE_BS_UNFRAGMENTED", {"autonomous": True}), ("REPAIR_ALL", {"autonomous": True}),
                         ("GE_P_NON_PLANAR", {"status": "candidate"}), ("GE_REDRAW", {"preconditions": []})):
        kb = copy.deepcopy(fc.catalog())
        kb["repairs"][code].update(change)
        assert list(_validator().iter_errors(kb)), code


def test_review_queue_folds_events_and_survives_a_new_session(log):
    a = fc.new_id()
    fc.review_event(a, "REPAIR_RUNNING", "agent", building_id="B1", repair="GE_S_NOT_CLOSED", pid=1)
    fc.review_event(a, "AUTO_VALIDATED", "agent", building_id="B1")
    fc.review_event(a, "NEEDS_HUMAN_REVIEW", "agent", building_id="B1", roof_check=[])
    fresh = importlib.reload(fc)
    try:
        it = fresh.review_queue("B1")[0]
        assert it["state"] == "NEEDS_HUMAN_REVIEW" and it["repair"] == "GE_S_NOT_CLOSED" and it["roof_check"] == []
        assert [h["state"] for h in it["history"]] == ["REPAIR_RUNNING", "AUTO_VALIDATED", "NEEDS_HUMAN_REVIEW"]
        fresh.review_event(a, "HUMAN_APPROVED", "person")
        assert fresh.review_queue(state="HUMAN_APPROVED")[0]["attempt_id"] == a
        with open(fresh.review_path(), encoding="utf-8") as f:
            lines = [json.loads(x) for x in f]
        v = _validator("review_event")
        assert all(not list(v.iter_errors(x)) for x in lines)
        with pytest.raises(ValueError):
            fresh.review_event(a, "APPROVED_BY_AGENT", "agent")
    finally:
        importlib.reload(fresh)


def test_identity_changes():
    before = {"B": "Building", "W1": "WallSurface", "R1": "RoofSurface", "C1": "ClosureSurface"}
    assert fc.identity_changes(before, dict(before)) == []
    assert fc.identity_changes(before, {**before, "C2": "ClosureSurface"}) == []  # closures may come and go
    assert fc.identity_changes(before, {k: v for k, v in before.items() if k != "C1"}) == []
    assert fc.identity_changes(before, {**before, "R1": "WallSurface"}) == ["R1: RoofSurface -> WallSurface"]
    assert fc.identity_changes(before, {k: v for k, v in before.items() if k != "W1"}) == ["W1: WallSurface removed"]
    assert fc.identity_changes(before, {**before, "X": "RoofSurface"}) == ["X: new RoofSurface"]
