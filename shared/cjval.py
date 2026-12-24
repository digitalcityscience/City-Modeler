"""The official CityJSON validator (cjval, TU Delft) on an exported file. The ``cgml_cjval`` wheel is built from
``native/cjval``. It checks the file format (schema, object links, semantics, textures), not the geometry.
Works without Blender."""
import json

VALID, WARNINGS, INVALID, NOT_RUN = "valid", "valid with warnings", "invalid", "not run"


def check_file(path) -> dict:
    """``{"cjval": state, "cjval_lines": [text]}`` for the export record: what cjval found, or why it did not run.
    Never raises: the file is already written."""
    try:
        import cgml_cjval
    except ImportError:
        return _result(NOT_RUN, ["the validator is not installed for this system"])
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
        seq = str(path).lower().endswith(".jsonl")
        if '"extensions"' in text:
            used = json.loads(text.partition("\n")[0] if seq else text).get("extensions")
            if used:  # shortcut: extension schemas are not downloaded, add it when users save such files
                return _result(NOT_RUN, [f"the file uses the CityJSON Extension {', '.join(used)}"])
        found = json.loads(cgml_cjval.check(text, seq))
    except (OSError, ValueError, AttributeError, RuntimeError) as e:
        return _result(NOT_RUN, [str(e)])
    lines = [f"{f['count']} x {check.replace('_', ' ')}: {f['first'][0][:200]}" for check, f in found.items()]
    state = (VALID if not found else WARNINGS if all(f["warning"] for f in found.values()) else INVALID)
    return _result(state, lines)


def _result(state, lines) -> dict:
    return {"cjval": state, "cjval_lines": lines}


def text(rec) -> str:
    """One line for messages."""
    lines = rec.get("cjval_lines")
    return f"cjval {rec['cjval']}" + (f" ({'; '.join(lines)})" if lines else "")
