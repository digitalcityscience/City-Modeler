"""The CityGML 2.0/3.0 XSDs compile from the add-on's own files: every http import they make
resolves under Schema/ (remote copies or the CityGML module trees), so no check waits on the network."""
import importlib.util
import sys
import types
from pathlib import Path

import pytest

etree = pytest.importorskip("lxml.etree")
ROOT = Path(__file__).resolve().parents[3]


def _load():
    pkg = types.ModuleType("_cm_ops")
    pkg.__path__ = [str(ROOT / "ops")]
    sys.modules["_cm_ops"] = pkg
    mods = {}
    for name in ("validate_citygml2", "validate"):
        spec = importlib.util.spec_from_file_location(f"_cm_ops.{name}", ROOT / "ops" / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        mods[name] = mod
    return mods["validate_citygml2"], mods["validate"]


def test_remote_copy_maps_gml_and_citygml_modules():
    v2, _ = _load()
    assert v2.remote_copy("http://schemas.opengis.net/gml/3.2.1/gml.xsd")
    assert v2.remote_copy("http://schemas.opengis.net/citygml/building/3.0/building.xsd").endswith(
        str(Path("citygml_3/building/3.0/building.xsd")))
    assert v2.remote_copy("http://schemas.opengis.net/citygml/building/2.0/building.xsd")
    assert v2.remote_copy("http://example.org/nothing.xsd") is None
    assert v2.remote_copy("urn:oasis:names:tc:ciq:xsdschema:xAL:2.0") is None


def test_both_profiles_compile_without_network_fetch():
    v2, v3 = _load()
    missing = []
    orig = v2.remote_copy

    def recording(url):
        found = orig(url)
        if url and url.startswith("http") and not found:
            missing.append(url)
        return found

    v2.remote_copy = recording
    try:
        assert v3._build_local_schema(None)[0] is not None
        assert v2._build_local_schema_v2(None)[0] is not None
    finally:
        v2.remote_copy = orig
    assert missing == []
