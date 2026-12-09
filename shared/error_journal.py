"""Error journal: every failed agent_api command is written down, so the add-on learns which errors happen and how often.

Each failure becomes one JSON line in ``<Blender config>/city_modeler/error_journal.jsonl`` with a ``signature`` (the
same error from the same place always gets the same one), whether ``finding_catalog.json`` already explains it
(``known``), and what to do next:

- a developer (the add-on runs from a git checkout, ``developer_mode``) fixes it and adds the case to
  ``finding_catalog.json`` and a test, so it becomes ``known``;
- anyone else gets an issue draft (``issue_draft``): title, body, a pre-filled GitHub "new issue" link and a ``gh``
  command. Nothing is sent by the add-on: GitHub needs a person's account, and the user decides.

Paths and user names are cut from messages and tracebacks before they are stored (``redact``).
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import time
import urllib.parse

REPO = "digitalcityscience/City-Modeler"
FILE_NAME = "error_journal.jsonl"
MAX_URL = 7000           # GitHub cuts longer pre-filled issue links
MAX_LINES = 5000         # the journal is trimmed to this many entries
_ADDON_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def journal_path() -> str:
    try:
        import bpy
        base = bpy.utils.user_resource('CONFIG', path="city_modeler", create=True)
    except Exception:  # noqa: BLE001 - outside Blender (tests, tools)
        base = os.path.join(os.path.expanduser("~"), ".city_modeler")
        os.makedirs(base, exist_ok=True)
    return os.path.join(base, FILE_NAME)


def developer_mode() -> bool:
    """True when the add-on runs from a git checkout (someone who can fix it), not from an installed package."""
    return os.path.exists(os.path.join(os.path.realpath(_ADDON_DIR), ".git"))


_PATH_RE = re.compile(r"(?:[A-Za-z]:)?[\\/](?:[^\\/\s'\"<>|:]+[\\/])+([^\\/\s'\"<>|:]*)")


def redact(text: str) -> str:
    """Drop directories (they carry user names and project names); keep the file name."""
    text = str(text or "")
    home = os.path.expanduser("~")
    if home and len(home) > 3:
        text = text.replace(home, "~")
    return _PATH_RE.sub(lambda m: "…/" + m.group(1), text)


def _frames(tb_text: str) -> list:
    """``file:line in func`` of the add-on's own frames, innermost last (file names only)."""
    out = []
    for f, line, func in re.findall(r'File "([^"]+)", line (\d+), in (\S+)', tb_text or ""):
        if "city_modeler" in f.replace("\\", "/").lower() or "city-modeller" in f.lower():
            out.append(f"{os.path.basename(f)}:{line} in {func}")
    return out[-4:]


def signature(command: str, code: str, message: str, frames: list) -> str:
    """Stable id of an error: command, code, exception type and the innermost add-on frame (no line number, so a
    small edit elsewhere in the file keeps the id)."""
    exc = message.split(":", 1)[0] if code == "INTERNAL" else ""
    where = re.sub(r":\d+", "", frames[-1]) if frames else ""
    return hashlib.sha1(f"{command}|{code}|{exc}|{where}".encode()).hexdigest()[:10]


def _versions() -> dict:
    out = {"os": platform.system()}
    try:
        import bpy
        out["blender"] = bpy.app.version_string
    except Exception:  # noqa: BLE001
        pass
    try:
        import tomllib
        with open(os.path.join(_ADDON_DIR, "blender_manifest.toml"), "rb") as f:
            out["addon"] = tomllib.load(f).get("version")
    except Exception:  # noqa: BLE001
        pass
    return out


def known(code: str) -> bool:
    from . import finding_catalog
    return code != "INTERNAL" and bool(finding_catalog.error(code) or finding_catalog.finding(code))


def record(command: str, code: str, message: str, tb_text: str = "", args=None) -> dict:
    """Append one failure; returns ``{"signature", "known", "count", "next"}`` for the command's result."""
    frames = _frames(tb_text)
    msg = redact(message)[:600]
    sig = signature(command, code, msg, frames)
    entry = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "signature": sig, "command": command, "code": code,
             "message": msg, "frames": frames, "args": redact(json.dumps(args, default=str))[:300] if args else "",
             "known": known(code), **_versions()}
    path = journal_path()
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
        _trim(path)
    except OSError:
        pass
    count = sum(1 for e in entries() if e.get("signature") == sig)
    return {"signature": sig, "known": entry["known"], "count": count, "next": next_step(entry)}


def _trim(path):
    with open(path, encoding="utf-8") as f:
        lines = f.readlines()
    if len(lines) > MAX_LINES:
        with open(path, "w", encoding="utf-8") as f:
            f.writelines(lines[-MAX_LINES:])


def next_step(entry: dict) -> str:
    if entry["known"]:
        return "Known error: follow the advice in this result (finding_catalog.json)."
    if developer_mode():
        return (f"New error {entry['signature']}: fix it in the add-on, then add the case to shared/finding_catalog.json "
                "and a test under scripts/headless so it is known next time.")
    return (f"New error {entry['signature']}: ask the user whether to report it; agent_api.report_issue"
            f"('{entry['signature']}') gives the GitHub issue text and link (nothing is sent without them).")


def entries() -> list:
    try:
        with open(journal_path(), encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]
    except (OSError, ValueError):
        return []


def summary() -> list:
    """One row per signature, most frequent first: ``{signature, command, code, message, count, first, last, known}``."""
    rows = {}
    for e in entries():
        r = rows.setdefault(e["signature"], {k: e.get(k) for k in ("signature", "command", "code", "message", "known",
                                                                     "frames")} | {"count": 0, "first": e["time"]})
        r["count"] += 1
        r["last"] = e["time"]
    return sorted(rows.values(), key=lambda r: (-r["count"], r["signature"]))


def issue_draft(sig: str) -> dict | None:
    """Title, body, labels, a pre-filled 'new issue' link, a link that searches for the same signature (report once)
    and the ``gh`` command, for one signature of the journal; None when it is not in the journal."""
    rows = [e for e in entries() if e.get("signature") == sig]
    if not rows:
        return None
    last = rows[-1]
    title = f"[{last['code']}] {last['command']}: {last['message'][:80]} (sig {sig})"
    body = "\n".join([
        "Reported from the City Modeler error journal.",
        "",
        f"- Signature: `{sig}` (seen {len(rows)} time(s), first {rows[0]['time']}, last {last['time']})",
        f"- Command: `{last['command']}`  Error code: `{last['code']}`",
        f"- Blender {last.get('blender', '?')}, add-on {last.get('addon', '?')}, {last.get('os', '?')}",
        "",
        "Message:", "```", last["message"], "```",
        "Where (add-on frames, innermost last):", "```", *(last.get("frames") or ["(none)"]), "```",
        "Arguments (paths removed):", "```", last.get("args") or "(none)", "```",
        "", "Steps to reproduce / data: <please add what you did; attach a small file if you can share it>",
    ])
    labels = "bug,from-error-journal"
    q = urllib.parse.urlencode({"title": title, "body": body, "labels": labels})
    url = f"https://github.com/{REPO}/issues/new?{q}"
    if len(url) > MAX_URL:
        q = urllib.parse.urlencode({"title": title, "body": body[:MAX_URL // 3], "labels": labels})
        url = f"https://github.com/{REPO}/issues/new?{q}"
    search = f"https://github.com/{REPO}/issues?" + urllib.parse.urlencode({"q": f"is:issue {sig}"})
    gh = f'gh issue create --repo {REPO} --title "{title}" --label bug --body-file <file with the body>'
    return {"signature": sig, "title": title, "body": body, "labels": labels.split(","), "url": url,
            "search_url": search, "gh": gh}
