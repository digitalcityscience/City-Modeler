# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
# ops/agent_call.py
"""``cgml.agent_call``: a narrow, allow-listed door from an agent session to ``shared/agent_api.py``.

An MCP server that runs Blender scripts under a guarded policy (no ``importlib`` / ``os`` / ``sys``) cannot import
``agent_api``, but it can call a registered operator and read a text block. This operator takes one JSON request,
runs exactly one allow-listed ``agent_api`` command and writes the JSON result to the text block
``cgml_agent_result``::

    bpy.ops.cgml.agent_call(request='{"schema": "cgml-agent-call/1", "id": "1", "command": "inspect", "args": {}}')
    bpy.data.texts["cgml_agent_result"].as_string()

Rules:

* Only the commands in ``COMMANDS``; their arguments are checked against a fixed table (unknown keys refused).
  No ``eval``, no lookup of a function by a name taken from the request.
* Files are off by default. ``import`` and ``export`` run only when ``CM_AGENT_WORKDIR`` names one or more folders
  (``os.pathsep``-separated), and only for ``.gml`` paths inside one of them; relative paths, links and ``..`` that
  leave the folder are refused, and ``export`` never writes the file the scene was imported from.
* Scene-changing commands and ``export`` run only on a working copy: a scene this operator imported from the
  work folder. Repairs, reviews, roofs and chimneys are not offered.
* Every call is one line in ``agent_calls.jsonl`` next to the error journal (time, id, command, argument digest,
  result code, duration). ``agent_api``'s own checks, undo steps and error journal apply as for any caller.
"""
import hashlib
import json
import os
import time

import bpy
from bpy.props import StringProperty

from ..common import background_job

SCHEMA = "cgml-agent-call/1"
RESULT_TEXT = "cgml_agent_result"
WORKDIR_ENV = "CM_AGENT_WORKDIR"
SOURCE_KEY = "cgml_agent_source"   # scene: the work-folder file this working copy was imported from
MAX_RESULT_CHARS = 2_000_000

_NUM = (int, float)
_POINTS = "points"
# command -> {argument: type}; a type of None allows null as well
_ARGS = {
    "inspect": {"building_gml_id": (str, type(None))},
    "validate": {"building_ids": (list, str, type(None)), "version": str, "citydoctor": bool},
    "add_opening": {"wall_id": str, "face": int, "u": _NUM, "v": _NUM, "width": _NUM, "height": _NUM, "kind": str,
                    "topology": str, "depth": _NUM + (type(None),), "source": str, "model_name": (str, type(None)),
                    "model_version": (str, type(None)), "confidence": _NUM + (type(None),),
                    "extras": (dict, type(None)), "role": (str, type(None))},
    "add_opening_from_corners": {"corners": _POINTS, "kind": str, "role": (str, type(None)),
                                 "wall_id": (str, type(None)), "face": (int, type(None)), "depth": _NUM,
                                 "source": str, "model_name": (str, type(None)),
                                 "model_version": (str, type(None)), "confidence": _NUM + (type(None),),
                                 "extras": (dict, type(None))},
    "delete_feature": {"gml_id": str},
    "export": {"path": str, "version": str},
    "import": {"path": str, "replace": bool},
}
_REQUIRED = {"add_opening": ("wall_id", "face", "u", "v"), "add_opening_from_corners": ("corners",),
             "delete_feature": ("gml_id",), "export": ("path",), "import": ("path",)}
_CHANGES = {"add_opening", "add_opening_from_corners", "delete_feature", "export"}
COMMANDS = tuple(_ARGS)


class AgentCallError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _check_args(command, args):
    if not isinstance(args, dict):
        raise AgentCallError("BAD_REQUEST", "args must be an object")
    allowed = _ARGS[command]
    unknown = sorted(set(args) - set(allowed))
    if unknown:
        raise AgentCallError("BAD_REQUEST", f"{command}: unknown argument(s) {unknown}")
    missing = [k for k in _REQUIRED.get(command, ()) if k not in args]
    if missing:
        raise AgentCallError("BAD_REQUEST", f"{command}: missing argument(s) {missing}")
    for k, v in args.items():
        t = allowed[k]
        if t == _POINTS:
            ok = isinstance(v, list) and len(v) == 4 and all(
                isinstance(p, list) and len(p) == 3 and all(isinstance(c, _NUM) and not isinstance(c, bool) for c in p)
                for p in v)
        else:
            ok = isinstance(v, t) and not (isinstance(v, bool) and bool not in (t if isinstance(t, tuple) else (t,)))
        if not ok:
            raise AgentCallError("BAD_REQUEST", f"{command}: argument {k!r} has the wrong type")


def work_roots() -> list:
    raw = os.environ.get(WORKDIR_ENV, "")
    return [os.path.realpath(r) for r in raw.split(os.pathsep) if r.strip()]


def checked_path(path, must_exist):
    """``path`` as an absolute path inside a work folder, or AgentCallError."""
    roots = work_roots()
    if not roots:
        raise AgentCallError("FILES_DISABLED", f"file access is off: set {WORKDIR_ENV} to a work folder")
    if not os.path.isabs(path):
        raise AgentCallError("PATH_REFUSED", "the path must be absolute")
    norm = os.path.normpath(path)
    real = os.path.realpath(norm)
    if os.path.normcase(real) != os.path.normcase(norm):
        raise AgentCallError("PATH_REFUSED", "the path runs through a link")
    if not real.lower().endswith(".gml"):
        raise AgentCallError("PATH_REFUSED", "only .gml files")
    inside = any(os.path.normcase(os.path.commonpath([real, r])) == os.path.normcase(r) for r in roots)
    if not inside:
        raise AgentCallError("PATH_REFUSED", f"the path is outside {WORKDIR_ENV}")
    if must_exist and not os.path.isfile(real):
        raise AgentCallError("PATH_REFUSED", "the file does not exist")
    return real


def _working_copy(scene):
    src = str(scene.get(SOURCE_KEY) or "")
    if not src:
        raise AgentCallError("NOT_A_WORKING_COPY",
                             "this scene was not imported through cgml.agent_call from the work folder")
    return src


def _import(scene, path, replace=False):
    real = checked_path(path, must_exist=True)
    if bpy.data.objects and not replace:
        raise AgentCallError("BAD_REQUEST", "the scene is not empty: pass replace=true to clear it first")
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    r = bpy.ops.cgml3.import_gml_file(filepath=real, import_appearance=True, load_mode='ALL')
    if "FINISHED" not in r:
        raise AgentCallError("IMPORT_FAILED", f"import returned {sorted(r)}")
    scene[SOURCE_KEY] = real
    return {"ok": True, "error_code": "", "message": f"imported {os.path.basename(real)} as a working copy",
            "created": [], "changed": [], "warnings": [], "source": real}


def run(request_text, scene=None) -> dict:
    """One request -> one result dict (never raises)."""
    from ..shared import agent_api as A
    scene = scene or bpy.context.scene
    t0 = time.time()
    rid, command, args = "", "", {}
    try:
        try:
            req = json.loads(request_text)
        except ValueError as e:
            raise AgentCallError("BAD_REQUEST", f"request is not JSON: {e}")
        if not isinstance(req, dict) or req.get("schema") != SCHEMA:
            raise AgentCallError("BAD_REQUEST", f"request must be an object with schema {SCHEMA!r}")
        rid, command, args = str(req.get("id") or ""), str(req.get("command") or ""), req.get("args", {})
        if command not in _ARGS:
            raise AgentCallError("UNKNOWN_COMMAND", f"command must be one of {COMMANDS}")
        _check_args(command, args)
        why = background_job.refusal()
        if why:
            raise AgentCallError("BUSY", why)
        if command in _CHANGES:
            src = _working_copy(scene)
        if command == "import":
            res = _import(scene, args["path"], bool(args.get("replace", False)))
        elif command == "export":
            real = checked_path(args["path"], must_exist=False)
            if os.path.normcase(real) == os.path.normcase(src):
                raise AgentCallError("PATH_REFUSED", "export never writes the file the working copy came from")
            res = A.export(real, version=args.get("version", "3.0"), keep_solid_refs=True)
        elif command == "inspect":
            res = dict(A.inspect(args.get("building_gml_id")), ok=True, error_code="")
            res["inspect_schema"] = res.pop("schema", "")
        elif command == "validate":
            res = A.validate(args.get("building_ids"), version=args.get("version", "3.0"),
                             citydoctor=bool(args.get("citydoctor", False)))
        elif command == "add_opening":
            res = A.add_opening(**args)
        elif command == "add_opening_from_corners":
            res = A.add_opening_from_corners(**args)
        else:  # delete_feature
            res = A.delete_feature(args["gml_id"])
    except AgentCallError as e:
        res = {"ok": False, "error_code": e.code, "message": str(e)}
    except Exception as e:  # noqa: BLE001 - never raise into the caller
        res = {"ok": False, "error_code": "INTERNAL", "message": f"{type(e).__name__}: {e}"}
    out = {**res, "schema": SCHEMA + "-result", "id": rid, "command": command}
    _audit(rid, command, args, out, time.time() - t0)
    return out


def _audit(rid, command, args, out, seconds):
    try:
        from ..shared.error_journal import journal_path
        digest = hashlib.sha256(json.dumps(args, sort_keys=True, default=str).encode()).hexdigest()[:16]
        line = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "id": rid, "command": command, "args_sha256": digest,
                "ok": bool(out.get("ok")), "error_code": out.get("error_code", ""), "seconds": round(seconds, 3)}
        with open(os.path.join(os.path.dirname(journal_path()), "agent_calls.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
    except Exception:  # noqa: BLE001 - the audit line must never hide the result
        pass


def write_result(out) -> str:
    text = json.dumps(out, default=str)
    if len(text) > MAX_RESULT_CHARS:
        text = json.dumps({"schema": SCHEMA + "-result", "id": out.get("id"), "command": out.get("command"),
                           "ok": False, "error_code": "RESULT_TOO_LARGE",
                           "message": f"result has {len(text)} characters (limit {MAX_RESULT_CHARS}); "
                                      "ask for one building"})
    t = bpy.data.texts.get(RESULT_TEXT) or bpy.data.texts.new(RESULT_TEXT)
    t.clear()
    t.write(text)
    return text


class CGML_OT_agent_call(bpy.types.Operator):
    """Run one allow-listed City Modeler agent API command from a JSON request; the JSON result is written to
    the text block cgml_agent_result"""
    bl_idname = "cgml.agent_call"
    bl_label = "Agent API Call"
    bl_options = {'INTERNAL'}

    request: StringProperty(name="Request", description="cgml-agent-call/1 JSON request", default="",
                            options={'SKIP_SAVE'})

    def execute(self, context):
        write_result(run(self.request, context.scene))
        return {'FINISHED'}


classes = (CGML_OT_agent_call,)
