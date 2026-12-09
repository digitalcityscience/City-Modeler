"""What a geometry finding or a refused repair means and what fixes it, from ``finding_catalog.json``. No bpy.

The Edit > Geometry Findings panel, the repair buttons and ``agent_api`` read it, so a user (or an agent) gets the
same explanation for every code without knowing which of the buttons applies. Add a code there, not here.
"""
from __future__ import annotations

import json
import os

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "finding_catalog.json")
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
