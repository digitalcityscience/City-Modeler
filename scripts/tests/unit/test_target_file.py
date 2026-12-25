"""The temporary file beside an export's target, and what the user reads when the target cannot be written."""
import errno
import os

import pytest

from shared.target_file import error_text, part_path


@pytest.mark.parametrize("name", ["a", "S.gml", "x" * 200 + ".gml"])
def test_part_path_is_never_longer_and_free(tmp_path, name):
    path = str(tmp_path / name)
    seen = set()
    for _ in range(3):
        part = part_path(path)
        assert len(part) <= len(path) and part != path and not os.path.exists(part) and part not in seen
        seen.add(part)
        open(part, "w").close()


@pytest.mark.parametrize("exc, why", [
    (PermissionError(errno.EACCES, "Access is denied", "C:/t/~1", None, "C:/t/ro.gml"),
     "the file is read-only or open in another program."),
    (FileNotFoundError(errno.ENOENT, "No such file"), "the folder does not exist."),
    (OSError(errno.ENAMETOOLONG, "File name too long"), "the path is too long."),
    (OSError(errno.ENOSPC, "No space left"), "the disk is full."),
    (OSError(errno.EIO, "I/O error", "C:/t/~1"), "I/O error."),
])
def test_error_text(exc, why):
    assert error_text(exc, os.path.join("C:/t", "ro.gml")) == f"Cannot write ro.gml: {why}"


def test_a_folder_with_the_name(tmp_path):
    exc = PermissionError(errno.EACCES, "Access is denied")
    assert error_text(exc, str(tmp_path)) == f"Cannot write {tmp_path.name}: a folder has this name."


@pytest.mark.skipif(os.name != "nt", reason="Windows path limit")
def test_a_long_path_is_not_a_missing_folder():
    assert error_text(FileNotFoundError(errno.ENOENT, "x"), "C:/" + "y" * 300).endswith("the path is too long.")
