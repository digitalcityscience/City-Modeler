"""Error journal, issue draft and building findings file.

- a failed agent_api command is written to the journal with a signature; the result says known / next step
- the same error twice keeps one signature and counts 2; paths and the home folder are cut from the message
- an unknown INTERNAL error asks for a fix (developer checkout) and gets an issue draft: GitHub link within the URL
  limit, a search link for the signature, nothing sent
- finding_catalog.building_findings: every finding with meaning, place and auto/operator status

Usage:
  blender -b --python-exit-code 1 --python scripts/headless/test_error_journal.py
"""
import os
import sys
import tempfile
from importlib import import_module

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))
sys.path.insert(0, HERE)

from addon_test_utils import ensure_addon_enabled  # noqa: E402
from test_b24_header_tool_strip import check, FAILURES  # noqa: E402


def main():
    ok, addon = ensure_addon_enabled()
    if not ok:
        raise SystemExit(addon)
    ej = import_module(addon + ".shared.error_journal")
    fc = import_module(addon + ".shared.finding_catalog")
    api = import_module(addon + ".shared.agent_api")
    tmp = os.path.join(tempfile.mkdtemp(), "journal.jsonl")
    ej.journal_path = lambda: tmp  # keep the user's journal clean

    res = api.repair("nothing", "NOPE")
    j = res.get("journal") or {}
    check("a failed command is journaled: signature, known (BAD_ARGUMENT is in the catalog), next step",
          len(j.get("signature", "")) == 10 and j.get("known") is True and j.get("next"), str(j))

    home = os.path.expanduser("~")
    msg = f"ValueError: boom in {home}{os.sep}secret_project{os.sep}file.gml"
    tb = 'File "C:/x/city_modeler/shared/shell_redraw.py", line 12, in segment_fill\n'
    a = ej.record("repair", "INTERNAL", msg, tb, {"path": os.path.join(home, "secret_project", "a.gml")})
    b = ej.record("repair", "INTERNAL", msg, tb.replace("line 12", "line 13"))
    stored = ej.entries()[-1]
    check("the same error twice: one signature, count 2, unknown", a["signature"] == b["signature"] and b["count"] == 2
          and not b["known"], f"{a} {b}")
    check("no home folder or directory names stored", "secret_project" not in stored["message"]
          and home not in stored["message"] and "file.gml" in stored["message"]
          and "secret_project" not in ej.entries()[-2]["args"], stored["message"])
    check("developer checkout: the next step is to fix it and add it to the catalog",
          ej.developer_mode() and "finding_catalog" in b["next"], b["next"])
    draft = api.report_issue(a["signature"])
    check("issue draft: pre-filled GitHub link within the limit, search link, nothing sent",
          draft["ok"] and draft["url"].startswith("https://github.com/digitalcityscience/City-Modeler/issues/new?")
          and len(draft["url"]) <= ej.MAX_URL and a["signature"] in draft["search_url"]
          and "secret_project" not in draft["body"], draft.get("message"))
    rows = api.errors()
    check("errors() lists one row per signature, most frequent first",
          rows["ok"] and rows["errors"][0]["signature"] == a["signature"] and rows["errors"][0]["count"] == 2)

    checked = {"details": {"GE_P_NON_PLANAR_POLYGON_DISTANCE_PLANE": [
                   {"polygon": "p1", "surface": "s1", "value_m": 0.03, "rings": [[(0, 0, 0), (2, 0, 0), (2, 2, 0)]]}],
                           "CGML_FILLING_WITHOUT_HOLE": [{"filling": "f1", "surface": "s2", "rings": []}]},
               "citydoctor": {"GE_S_NON_MANIFOLD_EDGE": 1, "SE_POLYGON_WITHOUT_SURFACE": 9}}
    rep = fc.building_findings("b", checked, "b.gml")
    by = {i["code"]: i for i in rep["findings"]}
    check("findings file: meaning, place, auto/operator; the CityDoctor window artefact is not counted as open",
          by["GE_P_NON_PLANAR_POLYGON_DISTANCE_PLANE"]["status"] == "auto"
          and by["GE_P_NON_PLANAR_POLYGON_DISTANCE_PLANE"]["at"] == [1.333, 0.667, 0.0]
          and by["GE_S_NON_MANIFOLD_EDGE"]["status"] == "operator" and rep["open"] == 3 and rep["operator"] == 1,
          str(rep)[:400])

    import bpy
    check("Report Problem and Explain Finding are registered operators",
          hasattr(bpy.ops.cgml, "report_problem") and bpy.ops.cgml.report_problem.get_rna_type() is not None
          and bpy.ops.cgml.explain_finding.get_rna_type() is not None)

    if FAILURES:
        raise SystemExit(f"{len(FAILURES)} failed")
    print("ALL OK")


main()
