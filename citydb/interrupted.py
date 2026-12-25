# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
# citydb/interrupted.py
"""The record of a write to 3DCityDB that is under way, for the case that Blender does not live to end it (no bpy).

``update.write_versions`` makes one small JSON file per write in ``<Blender config>/city_modeler/db_writes`` and removes
it when the write has ended either way. A file that is still there belongs to a write that nobody ended: its rows are
in the database under a reason only this write has (``marker``), beside the versions they were to replace. The next job
that connects to the city model asks what to do with them (``ops.interrupted_citydb``).

The open file is also the standard input of citydb-tool, which goes on without Blender: as long as one of them holds
it, the write still runs. (citydb-tool in Docker does not hold it.) No password, no user name is in it.
"""

from __future__ import annotations

import json
import os
from typing import Dict, List

SUFFIX = ".json"


class Record:
    """``with`` nothing: ``remove`` it when the write has ended, else ``close`` it and it stays."""

    def __init__(self, folder: str, facts: Dict[str, object]):
        os.makedirs(folder, exist_ok=True)
        self.path = os.path.join(folder, str(facts["marker"]).rsplit(" ", 1)[-1] + SUFFIX)
        self.file = open(self.path, "w+", encoding="utf-8")
        try:
            json.dump(facts, self.file)
            self.file.flush()
            os.fsync(self.file.fileno())
            _lock(self.file)
        except BaseException:
            self.remove()
            raise

    def close(self) -> None:
        self.file.close()

    def remove(self) -> None:
        self.close()
        forget(self.path)


def _lock(file) -> bool:
    """Windows needs no lock: nobody can rename a file that is open."""
    if os.name == "nt":
        return True
    import fcntl
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def held(path: str) -> bool:
    """A process still writes."""
    try:
        if os.name == "nt":
            os.rename(path, path)
            return False
        with open(path, encoding="utf-8") as fh:
            return not _lock(fh)
    except FileNotFoundError:
        return False
    except OSError:
        return True


def forget(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def records(folder: str) -> List[Dict[str, object]]:
    """Every record that can be read, with its ``path``, oldest first."""
    out = []
    try:
        names = [n for n in os.listdir(folder) if n.endswith(SUFFIX)]
    except OSError:
        return out
    for name in names:
        path = os.path.join(folder, name)
        try:
            with open(path, encoding="utf-8") as fh:
                rec = json.load(fh)
            out.append({"objectids": [], "old": [], "prints": {}, "time": 0, **rec, "marker": str(rec["marker"]),
                        "since": int(rec["since"]), "end": str(rec["end"]), "path": path})
        except (OSError, ValueError, KeyError, TypeError) as exc:   # power cut while it was written: nothing had begun
            print(f"[3DCityDB] unreadable record of a write: {path} ({type(exc).__name__})")
    return sorted(out, key=lambda r: r["time"])


def of_model(rec: Dict[str, object], port: int, database: str, schema: str) -> bool:
    """May be about this city model. The host is not compared (localhost, 127.0.0.1): its rows prove it."""
    return (rec.get("port"), rec.get("database"), rec.get("schema")) == (port, database, schema)
