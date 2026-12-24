"""shared/cjval.py: what the export record says about a file. Needs the wheel of native/cjval for this system."""
import importlib.util
import json
import platform
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("cjval_under_test", ROOT / "shared" / "cjval.py")
cjval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cjval)
SAMPLE = ROOT / "test_files" / "CityJSON" / "3dbag_delft_5.city.json"
SEQ = ROOT / "test_files" / "CityJSON" / "cj05_seq_small.city.jsonl"


@pytest.fixture
def wheel():
    tag = {"win32": "win", "darwin": "macosx"}.get(sys.platform, "linux")
    found = [w for w in (ROOT / "native" / "cjval" / "dist").glob("*.whl")
             if tag in w.name and platform.machine().lower() in w.name]
    if not found:
        pytest.skip("no wheel for this system")
    return found[0]


@pytest.fixture
def installed(wheel, tmp_path_factory, monkeypatch):
    import zipfile
    site = tmp_path_factory.mktemp("site")
    zipfile.ZipFile(wheel).extractall(site)
    monkeypatch.syspath_prepend(str(site))


def test_official_file_is_valid_and_damage_is_named(installed, tmp_path):
    assert cjval.check_file(SAMPLE) == {"cjval": "valid", "cjval_lines": []}
    doc = json.loads(SAMPLE.read_text(encoding="utf-8"))
    child = next(o for o in doc["CityObjects"].values() if o.get("parents"))
    child["parents"] = ["nobody"]
    out = tmp_path / "broken.city.json"
    out.write_text(json.dumps(doc), encoding="utf-8")
    rec = cjval.check_file(out)
    assert rec["cjval"] == "invalid" and "parents children consistency" in rec["cjval_lines"][0]
    out.write_text("{", encoding="utf-8")
    assert cjval.check_file(out)["cjval"] == "invalid"


def test_sequence_counts_every_line(installed, tmp_path):
    assert cjval.check_file(SEQ)["cjval"] == "valid with warnings"
    head, *lines = SEQ.read_text(encoding="utf-8").splitlines()
    feature = json.loads(lines[0])
    next(iter(feature["CityObjects"].values()))["type"] = "Bulding"
    out = tmp_path / "broken.city.jsonl"
    out.write_text("\n".join([head, *lines, *[json.dumps(feature)] * 3, "{"]), encoding="utf-8")
    rec = cjval.check_file(out)
    assert rec["cjval"] == "invalid"
    assert any(line.startswith("1 x json syntax") for line in rec["cjval_lines"])
    schema = next(line for line in rec["cjval_lines"] if " x schema" in line)
    assert int(schema.split()[0]) >= 3 and f"line {len(lines) + 2}" in schema


def test_not_run_says_why(installed, tmp_path):
    doc = json.loads(SAMPLE.read_text(encoding="utf-8"))
    doc["extensions"] = {"Noise": {"url": "https://example.org/noise.ext.json", "version": "1.0"}}
    out = tmp_path / "ext.city.json"
    out.write_text(json.dumps(doc), encoding="utf-8")
    rec = cjval.check_file(out)
    assert rec["cjval"] == "not run" and "Noise" in rec["cjval_lines"][0]
    assert cjval.text(rec).startswith("cjval not run (")


def test_without_the_module(monkeypatch):
    monkeypatch.setitem(sys.modules, "cgml_cjval", None)
    assert cjval.check_file(SAMPLE)["cjval"] == "not run"
