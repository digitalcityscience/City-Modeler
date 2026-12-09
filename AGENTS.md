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
