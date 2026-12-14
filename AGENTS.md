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
     approved product (an attempt that changed nothing ends `AUTO_VALIDATED`: nothing to review); one success never makes a procedure `verified`.
   - What cannot be repaired safely ends `BLOCKED_GEOMETRY` with its evidence; the run always returns, it never waits.
   - At session start: `recover_interrupted_repairs()` (a crashed attempt becomes AUTO_REJECTED, the source and the
     snapshot stay).
   - Only a person reviews: `review_repair` / `restore_repair_version` need the token of the review dialog
     (Check > Changes to Review, `cgml.review_repair`). Manual mode (`mode="manual"`, the Approve Repair dialog) stays for a
     person who wants to approve before the run: with the dialog's token (Fix on a finding, Approve Repair) the attempt
     is recorded `HUMAN_APPROVED` by that dialog, it never waits for review, and Ctrl+Z takes it back.
   - Never call `repair`, `_grant_approval` or Repair All yourself on production data, never set a status, never report
     a repair the result does not show. An MCP connection is not an authorization.
4. Unknown finding: it is recorded `NOT_ATTEMPTED` (or `record_error_incident(code, gml_id, raw=...)`); do not
   invent a repair.
5. A person promotes a procedure to `verified` by editing the JSON in a reviewed commit with a `verification` block
   (approver, evidence, validation, source preservation, regression tests); the schema refuses it otherwise.

Tests: `scripts/tests/unit/test_geometry_kb.py` (no Blender; needs jsonschema), `scripts/headless/test_geometry_kb.py`,
`scripts/headless/test_autonomous_repair.py` (four Blender processes: work, later review, crash, recovery),
`scripts/headless/test_geometry_kb_ui.py` (needs a window).

## Headless callers: openings, provenance, export
- `add_opening(..., role="entrance")` (Door only): a ground notch that writes the building's address; any other door
  floats with `topology="FLOATING"`. The layout document takes the same `role` per opening.
- Source, model, version, confidence and `extras` of `add_opening` / `add_openings_grid` / `apply_facade_layout` are
  written to the file as generic attributes of the opening (`placement_*` plus the extras names);
  `set_attributes(gml_id, {...})` adds more to a Window / Door. Interactive Draw keeps only its in-scene record.
- `delete_feature` on a Window / Door whose hole or notch is not found fails with `HOLE_NOT_CLOSED` and deletes
  nothing.
- `export(..., keep_solid_refs=True)` writes each building's solid as XLinks to its boundary polygons.
- `add_opening_from_corners(corners, kind, role, wall_id=None, face=None, ...)`: four corners in file coordinates;
  the scene origin is subtracted in Python floats first, the host face is found or given, the result has
  `corner_error_m`. Headless callers and agents use this one function.
- Test: `scripts/headless/test_agent_api_headless.py`.

## Agent sessions under a guarded exec policy: `cgml.agent_call`
An MCP session that may not import modules calls `bpy.ops.cgml.agent_call(request=<json>)` and reads
`bpy.data.texts["cgml_agent_result"]`. Allow-list: inspect, validate, add_opening, add_opening_from_corners,
delete_feature, export, import. Files are off unless a person sets `CM_AGENT_WORKDIR` (import/export only of `.gml`
inside it); scene changes and export only on a working copy imported through the operator; export never overwrites
that copy's source. Every call is a line in `agent_calls.jsonl` next to the error journal. Repairs and reviews are
not offered here; while a job of the user runs, every call answers `BUSY`. Test: `scripts/headless/test_agent_call.py`.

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

## Jobs
Everything that can take longer than about 0.3 s is a job: one runner (`common/background_job.py`), one job at a time, the
window stays alive, Esc cancels, one undo step at the end. Do not start your own timer, thread or "is it running" flag.

```python
class CGML3_OT_example(background_job.JobOperator, bpy.types.Operator):   # no 'UNDO' in bl_options: the job pushes its step
    def build_job(self, context):            # check the input; self.report + return None refuses
        path = self.filepath                 # the operator is gone while the job runs: copy what it needs
        def steps(job):                      # a generator, on the main thread
            doc = yield background_job.in_thread(read, path, free=True)   # no bpy in read(); free: the user may go on working
            with SceneBuild() as build:      # common/builder_support/scene_build.py; Esc and errors remove what it made
                for i, part in enumerate(doc.parts, 1):
                    make(part, build)        # build.add(new datablock), build.slots_of(mesh), build.link(), build.parent()
                    yield background_job.progress(i, len(doc.parts), "buildings")
                yield background_job.last_step("adding to the scene")     # cannot be cancelled from here on
                build.commit()               # links, parents, material slots and the World, all at once
            job.result('INFO', "Opened ...")
        return background_job.Job(f"Opening {os.path.basename(path)}", steps)
```
A button, menu or dialog starts it in the background; a script (`EXEC_DEFAULT`, the default of `bpy.ops`) and `blender -b`
get the finished result. `background_job.run(job)` does the same without an operator. An operator that still works in one
go takes `poll = background_job.poll_idle`. While a user's job runs, `agent_api` commands answer `BUSY`.

1. A step creates datablocks and writes properties. Link, parent, append material slots, remove datablocks and swap
   `obj.data` only in the last step: each makes Blender rebuild its whole dependency graph at the next redraw (0.4 s at
   4,200 objects; so do `objects.new` with a mesh that has material slots and a node group put into a material, as
   `plain_surface` does: `build.at_commit`). Remove with `bpy.data.batch_remove`.
   Repairs do that through `held_build()` (`scene_build.py`): what they add, move and remove waits until the outermost
   block ends. Code that a repair or its check runs therefore reads `object_helpers.parent_now`, `children_of` /
   `descendants_of` and `slots_now`, never `obj.parent`, `obj.children` or `mesh.materials`.
2. No `bpy.ops` in a step, except in the last one.
3. A step stays under about 10 ms; one building is the natural unit.
4. Do not change scene state for the time of the job (selection, options): pass values.
5. Keep no evaluated depsgraph and no `id(obj)` key across a `yield`; across a free wait keep no `bpy` reference at all
   (names and ids only) and ask `job.scene()` for the scene afterwards. A step always runs with the job's own scene as
   `bpy.context.scene`, also when the window shows another one; a job with `job.watched = True` can ask
   `job.scene_changed()`: the city objects differ from what they were when its first free wait began, so a result
   about them is no verdict (`agent_api.STALE`). `background_job.scene_print(scene)` is the number behind it; a stored
   check keeps it, and the panels compare it through `registry.scene_fact`.
6. `Job(..., object_mode=True)` leaves Edit Mode once at the start; do not force the mode back.
7. Files go into `job.temp_dir()`, the outcome into `job.result(level, text)`; an expected failure raises `JobFailed(reason)`.
   What was made before the job started goes into `Job(..., cleanup=)`: a job cancelled while it waits never starts its
   generator. A target file is written through `shared/target_file.py` (`part_path`, `error_text`).
8. Never count ticks: other timers tick the job too.
9. One C call that holds the GIL for more than 100 ms freezes the window from a thread as well: cut it up.
10. The add-on's depsgraph, undo and load handlers return early while `background_job.in_scene_phase()`.
11. A thread starts in the tick after the `yield`: the window shows the text first, because a redraw beside a busy worker
    thread takes ten times as long. Panels read the scene through `registry.scene_fact`, kept while a job runs.
12. Many lookups in one run (one per building) go inside `object_helpers.scene_maps()`; code in it that adds, removes or
    reparents objects calls `hierarchy_changed()`. Not across a free wait.
13. `Job(..., object_mode=True)` keeps the mode it left in `job.back`; `edit_mode_again(job.back)` returns to it. A check
    after a repair is a second job in `job.then` (`validation.check_after`).
14. Work that cannot be cancelled half way still redraws: yield `last_step` again between its parts, and put the scene back on
    `GeneratorExit` (another file, quit). "Cancelled" is only for Esc; everything else "failed", with a sentence the user
    understands. Any exception that is not `JobFailed` counts as a bug: the user reads "unexpected error" and the name of
    the text block with the traceback.
    `Job(..., on_panel=True)`: a panel shows the result, so a warning opens no popup (a popup takes the next key).

Tests: `scripts/tests/unit/test_background_job.py` (no Blender) and `bash scripts/headless/run_windowed.sh <out_dir>`
(a visible Blender with its own profile and its own TMP; hands off the mouse for about ten minutes). Never simulate
`NDOF_MOTION`: Blender 5.2 crashes on it.

## Right panel
While the add-on is on, Blender's own "Options" and "Workspace" panels of the Tool tab sit in one closed group,
"Blender's Own Tool Settings" (`adopt_blender_panels` in `ui/header_panel.py`), so nobody takes them for City Modeler
options; `unregister()` gives them back unchanged.

## Tests
Headless checks live in `scripts/headless/` (`blender -b --python-exit-code 1 --python <test>`). Do not start Blender
with `--factory-startup` on a machine where the extension is installed from a checkout: it can remove the bundled
wheels.
