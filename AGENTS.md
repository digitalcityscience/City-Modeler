# Working with City Modeler as an agent

City Modeler is driven from Python inside Blender through `shared/agent_api.py` (every command returns
`{"ok", "error_code", "message", ...}` and never raises). These rules apply to any agent (Claude, Codex, Cursor, Copilot,
an MCP client) that calls it.

## Geometry findings
- Check a building with `agent_api.validate([gml_id])`. Add `citydoctor=True` only when CityDoctor's answer is needed
  (it is off by default and Blender does not react while it runs). Every code in the result has an entry in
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
3. Repair unattended, review later (permanent policy): agents may investigate, run controlled repairs on working
   copies, validate and prepare results on their own; a person reviews and accepts the finished results afterwards.
   No per-operation human interaction is needed.
   - One building: `autonomous_repair_building(gml_id, workdir, source_path=<original file>)`; one repair:
     `request_targeted_repair(gml_id, repair, mode="autonomous", workdir=..., source_path=..., finding_code=code)`.
   - Only procedures with `autonomous: true` in the catalog run (investigating/verified, preconditions stated);
     unsafe ones (Split Bent Surfaces, Relink Openings, Repair All) and manual-only ones (Close Open Shell) never.
   - Each attempt writes `workdir/<building>/<attempt>/before.gml` first and `REPAIR_RUNNING` to the review queue,
     runs City Modeler's own repair, then measures official roofs, building identity (no source surface removed or
     retyped, no new object but ClosureSurfaces), window/door walls, the source file hash and the checks. A violation
     restores the snapshot (`AUTO_REJECTED`); a pass keeps the draft as `NEEDS_HUMAN_REVIEW` with `after.gml`.
   - States: NOT_ATTEMPTED, REPAIR_RUNNING, AUTO_VALIDATED, AUTO_REJECTED, NEEDS_HUMAN_REVIEW, HUMAN_APPROVED,
     HUMAN_REJECTED (`geometry_review.jsonl` next to the incident log; `list_repair_reviews`). A draft is never an
     approved product; one success never makes a procedure `verified`.
   - What cannot be repaired safely ends `BLOCKED_GEOMETRY` with its evidence; the run always returns, it never waits.
   - At session start: `recover_interrupted_repairs()` (a crashed attempt becomes AUTO_REJECTED, the source and the
     snapshot stay).
   - Only a person reviews: `review_repair` / `restore_repair_version` need the token of the review dialog
     (Check > Changes to Review, `cgml.review_repair`). Manual mode (`mode="manual"`, the Approve Repair dialog) stays for a
     person who wants to approve before the run.
   - Never call `repair`, `_grant_approval` or Repair All yourself on production data, never set a status, never report
     a repair the result does not show. An MCP connection is not an authorization.
4. Unknown finding: it is recorded `NOT_ATTEMPTED` (or `record_error_incident(code, gml_id, raw=...)`); do not
   invent a repair.
5. A person promotes a procedure to `verified` by editing the JSON in a reviewed commit with a `verification` block
   (approver, evidence, validation, source preservation, regression tests); the schema refuses it otherwise.

Tests: `scripts/tests/unit/test_geometry_kb.py` (no Blender; needs jsonschema), `scripts/headless/test_geometry_kb.py`,
`scripts/headless/test_autonomous_repair.py` (four Blender processes: work, later review, crash, recovery),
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

In Blender the same is one button: Check > Help and AI Agents > Report Problem (lists the journal, opens the issue page).

## Tests
Headless checks live in `scripts/headless/` (`blender -b --python-exit-code 1 --python <test>`). Do not start Blender
with `--factory-startup` on a machine where the extension is installed from a checkout: it can remove the bundled
wheels.
