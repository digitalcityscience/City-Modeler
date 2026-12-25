# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
# shared/target_file.py
"""The file an export replaces: the name of the temporary file beside it, and a plain sentence when it cannot be
written. No ``bpy``."""
import errno
import itertools
import os


def part_path(path: str) -> str:
    """An unused name beside ``path``, never longer than it: Windows refuses a path the user could save to as soon as a
    suffix is added."""
    folder, name = os.path.split(path)
    for n in itertools.count(os.getpid()):
        part = os.path.join(folder, f"~{n:x}"[-len(name):])
        if part != path and not os.path.exists(part):
            return part


def error_text(exc: OSError, path: str) -> str:
    """Why ``path`` was not written, for the user: no temporary path, no error number."""
    code = getattr(exc, "winerror", None)
    if code == 206 or exc.errno == errno.ENAMETOOLONG or (os.name == "nt" and len(path) >= 260
                                                          and isinstance(exc, FileNotFoundError)):
        why = "the path is too long"
    elif os.path.isdir(path):
        why = "a folder has this name"
    elif isinstance(exc, PermissionError):
        why = "the file is read-only or open in another program"
    elif isinstance(exc, (FileNotFoundError, FileExistsError, NotADirectoryError)):
        why = "the folder does not exist"
    elif exc.errno == errno.ENOSPC:
        why = "the disk is full"
    else:
        why = (exc.strerror or "unknown reason").rstrip(".")
    return f"Cannot write {os.path.basename(path)}: {why}."
