# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
# common/temp_folders.py
"""The folders a geometry check leaves in the system's temp folder: a stored result names the file in it, so they
outlive the job. No ``bpy``: ``sweep`` runs in a thread."""
import os
import re
import shutil
import stat
import tempfile
import time

CHECK_PREFIX = "cgml_validate_"
_NAME = re.compile(r"cgml_(validate|citydoctor)_\w{8}")   # as mkdtemp makes them; the second is from older versions
MAX_AGE_S = 24 * 3600


def ours(path) -> bool:
    """A folder (no link) of a check, directly in the temp folder."""
    folder, name = os.path.split(os.path.normpath(path))
    try:
        info = os.lstat(path)
    except OSError:
        return False
    link = stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0)
    return bool(_NAME.fullmatch(name) and stat.S_ISDIR(info.st_mode) and not link
                and os.path.normcase(folder) == os.path.normcase(os.path.normpath(tempfile.gettempdir())))


def sweep(keep=()) -> int:
    """Delete those older than a day, but not the folders of the files ``keep``; returns how many went."""
    kept = {os.path.normcase(os.path.normpath(os.path.dirname(p))) for p in keep if p}
    gone, before = 0, time.time() - MAX_AGE_S
    try:
        names = os.listdir(tempfile.gettempdir())
    except OSError:
        return 0
    for name in names:
        path = os.path.join(tempfile.gettempdir(), name)
        if ours(path) and os.path.normcase(os.path.normpath(path)) not in kept and os.lstat(path).st_mtime < before:
            shutil.rmtree(path, ignore_errors=True)
            gone += not os.path.exists(path)
    return gone
