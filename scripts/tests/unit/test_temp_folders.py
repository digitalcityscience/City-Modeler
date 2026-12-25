"""The sweep of old check folders deletes our own old folders in the temp folder and nothing else."""
import importlib.util
import os
import time
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "temp_folders", Path(__file__).resolve().parents[3] / "common" / "temp_folders.py")
tf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tf)


def test_only_our_old_folders_go(tmp_path, monkeypatch):
    monkeypatch.setattr(tf.tempfile, "gettempdir", lambda: str(tmp_path))
    old = time.time() - 2 * tf.MAX_AGE_S

    def folder(name, when=old):
        d = tmp_path / name
        d.mkdir(parents=True)
        (d / "validate.gml").write_text("x")
        os.utime(d, (when, when))
        return d
    gone = [folder("cgml_validate_ab12cd_8"), folder("cgml_citydoctor_abcdefgh")]
    kept = [folder("cgml_validate_stored00"), folder("cgml_validate_new00000", time.time()), folder("cgml_validate_"),
            folder("cgml_validate_my_results"), folder("cgml_job_abcdefgh"), folder("x/cgml_validate_abcdefgh")]
    file = tmp_path / "cgml_validate_file0000"
    file.write_text("x")
    os.utime(file, (old, old))
    assert tf.sweep([str(kept[0] / "validate.gml"), None]) == 2
    assert not any(d.exists() for d in gone) and all(d.exists() for d in kept) and file.exists()


def test_a_link_is_not_followed(tmp_path, monkeypatch):
    monkeypatch.setattr(tf.tempfile, "gettempdir", lambda: str(tmp_path))
    target = tmp_path / "data"
    target.mkdir()
    (target / "city.gml").write_text("x")
    link = tmp_path / "cgml_validate_abcdefgh"
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(tf, "MAX_AGE_S", -10)
    assert tf.sweep() == 0 and (target / "city.gml").exists()
