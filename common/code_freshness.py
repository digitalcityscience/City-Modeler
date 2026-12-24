"""Which code is running: a short id of the add-on's loaded modules and whether one changed on disk since.

``snapshot(package)`` runs at the end of ``register()`` (so after every Reload): it hashes the source of every
module of ``package`` that is imported now and remembers each file's mtime. ``changed_since_load()`` lists the
loaded files that differ on disk now. A module imported later (lazy ``from ..x import y``) keeps its code too, so it
counts when its file is newer than the snapshot (also if it was edited just before its first import). No bpy.
"""
from __future__ import annotations

import hashlib
import os
import sys
import time

CHECK_EVERY_S = 2.0
_loaded: dict = {}                      # file path -> mtime_ns when the snapshot was taken
_state = {"id": "", "time": 0.0, "modules": 0}
_cache = {"at": 0.0, "changed": []}
_taken = {"package": "", "ns": 0}


def _sources(package: str):
    """``(module name, source path)`` of the modules of ``package`` imported now."""
    for name, mod in sorted(list(sys.modules.items())):
        path = getattr(mod, "__file__", None) if (name == package or name.startswith(package + ".")) else None
        if path and path.endswith(".py"):
            yield name, path


def snapshot(package: str) -> dict:
    """Record the modules of ``package`` loaded now; returns ``{"id", "time", "modules"}``."""
    h = hashlib.sha1()
    _loaded.clear()
    _taken.update(package=package, ns=time.time_ns())
    for name, path in _sources(package):
        try:
            st = os.stat(path)
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            continue
        _loaded[path] = st.st_mtime_ns
        h.update(name.encode())
        h.update(data)
    _state.update(id=h.hexdigest()[:8], time=time.time(), modules=len(_loaded))
    _cache.update(at=0.0, changed=[])
    return dict(_state)


def state() -> dict:
    return dict(_state)


def changed_since_load(now=None) -> list:
    """Loaded source files that changed (or vanished) on disk since the snapshot; checked at most every
    ``CHECK_EVERY_S`` (panels redraw often)."""
    now = time.monotonic() if now is None else now
    if _cache["at"] and now - _cache["at"] < CHECK_EVERY_S:
        return list(_cache["changed"])
    out = []
    for path, mtime in _loaded.items():
        try:
            if os.stat(path).st_mtime_ns != mtime:
                out.append(path)
        except OSError:
            out.append(path)
    for _name, path in _sources(_taken["package"]) if _taken["package"] else ():
        if path not in _loaded:  # imported after the snapshot
            try:
                if os.stat(path).st_mtime_ns > _taken["ns"]:
                    out.append(path)
            except OSError:
                out.append(path)
    _cache.update(at=now, changed=out)
    return list(out)
