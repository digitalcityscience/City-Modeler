"""Which code is running: a short id of the add-on's loaded modules and whether one changed on disk since.

``snapshot(package)`` runs at the end of ``register()`` (so after every Reload): it remembers size and mtime of the
source of every module of ``package`` that is imported now; a thread then hashes the sources (opening 190 files takes
about 0.4 s), and ``state()`` waits for that id. ``changed_since_load()`` lists the loaded files that differ on disk
now. A module imported later (lazy ``from ..x import y``) keeps its code too, so it counts when its file is newer than
the snapshot (also if it was edited just before its first import). No bpy.
"""
from __future__ import annotations

import hashlib
import os
import sys
import threading
import time

CHECK_EVERY_S = 5.0
_loaded: dict = {}                      # file path -> (mtime_ns, size) when the snapshot was taken
_state = {"id": "", "time": 0.0, "modules": 0}   # "id" is filled by _hasher
_hasher: threading.Thread | None = None
_cache = {"at": 0.0, "changed": []}
_taken = {"package": "", "ns": 0}


def _sources(package: str) -> list:
    """``(module name, source path)`` of the modules of ``package`` imported now."""
    names = [n for n in list(sys.modules) if n == package or n.startswith(package + ".")]
    paths = ((n, getattr(sys.modules.get(n), "__file__", None)) for n in sorted(names))
    return [(n, p) for n, p in paths if p and p.endswith(".py")]


def _stamps(paths) -> dict:
    """``{path: (mtime_ns, size)}`` of the files that exist. One listing per folder: on Windows it already holds both
    values, while ``os.stat`` opens every file (190 files: 35 ms)."""
    wanted: dict = {}
    for path in paths:
        folder, name = os.path.split(path)
        wanted.setdefault(folder, {})[name] = path
    out = {}
    for folder, names in wanted.items():
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.name in names:
                        st = entry.stat()
                        out[names[entry.name]] = (st.st_mtime_ns, st.st_size)
        except OSError:
            pass   # folder gone or unreadable: its files are missing from the result
    return out


def _hash(sources: list, state: dict) -> None:
    h = hashlib.sha1()
    for name, path in sources:
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            continue
        h.update(name.encode())
        h.update(data)
    state["id"] = h.hexdigest()[:8]


def snapshot(package: str) -> dict:
    """Record the modules of ``package`` loaded now; returns ``{"id", "time", "modules"}`` without waiting for the
    id (empty until the hash is done, see ``state``)."""
    global _state, _hasher
    _taken.update(package=package, ns=time.time_ns())
    sources = _sources(package)
    _loaded.clear()
    _loaded.update(_stamps(p for _n, p in sources))
    _state = {"id": "", "time": time.time(), "modules": len(_loaded)}
    _cache.update(at=0.0, changed=[])
    _hasher = threading.Thread(target=_hash, args=(sources, _state), name="cgml3-code-id", daemon=True)
    _hasher.start()
    return dict(_state)


def state() -> dict:
    """What ``snapshot`` recorded, with the code id."""
    if _hasher is not None:
        _hasher.join()
    return dict(_state)


def changed_since_load(now=None) -> list:
    """Loaded source files that changed (or vanished) on disk since the snapshot; checked at most every
    ``CHECK_EVERY_S`` (panels redraw often)."""
    now = time.monotonic() if now is None else now
    if _cache["at"] and now - _cache["at"] < CHECK_EVERY_S:
        return list(_cache["changed"])
    later = [p for _n, p in _sources(_taken["package"]) if p not in _loaded] if _taken["package"] else []
    stamps = _stamps([*_loaded, *later])
    out = [p for p, stamp in _loaded.items() if stamps.get(p) != stamp]
    out += [p for p in later if p not in stamps or stamps[p][0] > _taken["ns"]]   # imported after the snapshot
    _cache.update(at=now, changed=out)
    return list(out)
