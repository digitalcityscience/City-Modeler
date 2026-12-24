"""common/code_freshness: the code id changes with the source, a changed loaded file is reported. No bpy."""
import importlib
import importlib.util
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("code_freshness_under_test", ROOT / "common" / "code_freshness.py")
cf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cf)   # common/__init__ needs the add-on package


def _write(path, text, ns):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    os.utime(path, ns=(ns, ns))


def test_id_changes_with_the_source_and_a_changed_file_is_reported(tmp_path, monkeypatch):
    pkg = tmp_path / "cf_probe_pkg"
    pkg.mkdir()
    _write(pkg / "__init__.py", "", 1_000_000_000)
    _write(pkg / "mod.py", "X = 1\n", 1_000_000_000)
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.import_module("cf_probe_pkg.mod")
    try:
        first = cf.snapshot("cf_probe_pkg")
        assert first["modules"] == 2
        first = cf.state()   # waits for the id
        assert len(first["id"]) == 8
        assert cf.changed_since_load(now=1e9) == []

        _write(pkg / "mod.py", "X = 2\n", 2_000_000_000)
        with monkeypatch.context() as m:   # the check runs while panels draw: folder listings only, no file touched
            m.setattr("builtins.open", None)
            m.setattr(os, "stat", None)
            changed = cf.changed_since_load(now=1e9 + 10)
        assert [os.path.basename(p) for p in changed] == ["mod.py"]
        assert cf.changed_since_load(now=1e9 + 10.5) == changed   # cached between checks

        for name in [n for n in sys.modules if n.startswith("cf_probe_pkg")]:
            del sys.modules[name]
        importlib.invalidate_caches()
        importlib.import_module("cf_probe_pkg.mod")
        cf.snapshot("cf_probe_pkg")
        assert cf.state()["id"] != first["id"]
        assert cf.changed_since_load(now=1e9 + 20) == []

        _write(pkg / "lazy.py", "Y = 1\n", 1_000_000_000)   # first imported after the snapshot
        importlib.invalidate_caches()
        importlib.import_module("cf_probe_pkg.lazy")
        assert cf.changed_since_load(now=1e9 + 30) == []
        later = time.time_ns() + 10**10
        _write(pkg / "lazy.py", "Y = 2\n", later)            # edited while its old code stays loaded
        assert [os.path.basename(p) for p in cf.changed_since_load(now=1e9 + 40)] == ["lazy.py"]
    finally:
        for name in [n for n in sys.modules if n.startswith("cf_probe_pkg")]:
            del sys.modules[name]
