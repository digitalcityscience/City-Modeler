# Working with City Modeler as an agent

City Modeler is driven from Python inside Blender through `shared/agent_api.py` (every command returns
`{"ok", "error_code", "message", ...}` and never raises). These rules apply to any agent (Claude, Codex, Cursor, Copilot,
an MCP client) that calls it.

## Geometry findings
- Check a building with `agent_api.validate([gml_id], citydoctor=True)`. Every code in the result has an entry in
  `advice` (from `shared/finding_catalog.json`): what it means, the repair code (`agent_api.repair(gml_id, code)`) or
  what to do by hand in Blender.
- Repair only what the catalog names; check again after every repair and keep a change only when neither City
  Modeler's own checks nor CityDoctor got worse. CityDoctor 3.17 does not read CityGML 3.0 windows/doors: for
  openings only City Modeler's check (`CGML_FILLING_WITHOUT_HOLE`) counts.
- What you cannot repair goes into the building's error file: `agent_api.findings_file(gml_id, path)` (every finding,
  where it is, `auto` or `operator`). Do not leave a building with unexplained findings.

## Geometry error knowledge base (finding_catalog.json v2)
City Modeler constructs, measures and validates geometry; you select and invoke. `shared/finding_catalog.json` is the
one knowledge base (schema `shared/finding_catalog.schema.json`): findings, repair procedures with a status
(`candidate`, `investigating`, `verified`, `rejected`, `deprecated`, `unsafe`) and earlier incidents with evidence.
Only `verified` is an approved repair method. New cases go to the incident log (`geometry_incidents.jsonl` next to the
error journal), always as `candidate`.

1. After `validate`: `list_geometry_findings(gml_id)` - each finding is `known`, `similar` or `unknown`, with its `kb_id`.
2. Before any repair: `get_repair_guidance(code)` (repairs and their class, causes confirmed or suspected, failed
   approaches, next step), `get_repair_history(code)`, `preview_geometry_repair(gml_id, repair)` (read-only).
3. Repair only through the knowledge base. A repair that is not verified needs a person: open the dialog with
   `bpy.ops.cgml.approve_repair('INVOKE_DEFAULT', building=gml_id, repair=code, finding_code=finding)` (inside a
   `context.temp_override(window=..., area=<VIEW_3D>)`) and read the answer later from
   `scene["cgml_last_approved_repair"]` / the incident log. Only the person's OK creates the one-time token that
   `request_targeted_repair` accepts; a text you pass as `approval` ("the user agreed", a made-up token) is refused, and
   `approve_repair` run without its dialog (EXEC_DEFAULT, background Blender) does nothing. The repair is undone if an
   official roof or a window/door's wall changed or a check got worse, and the case is recorded. Never call `repair`,
   `_grant_approval` or Repair All yourself on production data, never set a status, never report a repair the result
   does not show.
4. Unknown finding: `record_error_incident(code, gml_id, raw=...)` and ask a person; do not invent a repair.
5. A person promotes a procedure to `verified` by editing the JSON in a reviewed commit with a `verification` block
   (approver, evidence, validation, source preservation, regression tests); the schema refuses it otherwise.

Tests: `scripts/tests/unit/test_geometry_kb.py` (no Blender; needs jsonschema), `scripts/headless/test_geometry_kb.py`,
`scripts/headless/test_geometry_kb_ui.py` (needs a window).

## When a command fails: record, then fix or report
Every failed command is already written to the error journal (`agent_api.errors()`; file
`<Blender config>/city_modeler/error_journal.jsonl`). The failed result carries `journal`: `signature`, `known`, `count`
and `next`, the step to take. Do that step:

1. `known: true` - follow `advice` in the result.
2. `known: false` and you work in this repository (a git checkout; `agent_api.errors()["developer"]` is true) - fix
   the cause, add the case to `shared/finding_catalog.json` and a check under `scripts/headless/`, so the next agent
   gets advice instead of an unknown error.
3. `known: false` and the user only uses the add-on - tell the user, and with their OK report it:
   `agent_api.report_issue(signature)` returns the title, body (paths and user names removed), a pre-filled
   "new issue" link and a `gh issue create` command for https://github.com/digitalcityscience/City-Modeler.
   First open `search_url`: if the signature is already reported, add a comment there instead of a new issue.
   Never post without the user's OK: the issue goes out under their GitHub account, and it is public.

In Blender the same is one button: Edit > Geometry Findings > Report Problem (lists the journal, opens the issue page).

## Tests
Headless checks live in `scripts/headless/` (`blender -b --python-exit-code 1 --python <test>`). Do not start Blender
with `--factory-startup` on a machine where the extension is installed from a checkout: it can remove the bundled
wheels.
