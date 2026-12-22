"""Which code is running: a short id of the add-on's loaded modules and whether one changed on disk since.

``snapshot(package)`` runs at the end of ``register()`` (so after every Reload): it hashes the source of every
module of ``package`` that is imported now and remembers each file's mtime. ``changed_since_load()`` lists the
loaded files that differ on disk now. A module imported later (lazy ``from ..x import y``) comes from disk anyway.
No bpy.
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


def snapshot(package: str) -> dict:
    """Record the modules of ``package`` loaded now; returns ``{"id", "time", "modules"}``."""
    h = hashlib.sha1()
    _loaded.clear()
    for name, mod in sorted(list(sys.modules.items())):
        path = getattr(mod, "__file__", None) if (name == package or name.startswith(package + ".")) else None
        if not path or not path.endswith(".py"):
            continue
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
    _cache.update(at=now, changed=out)
    return list(out)
