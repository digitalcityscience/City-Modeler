"""``skip_collapsed``: a face without area is left out and noted, a surface is not touched."""
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "wg_skip", Path(__file__).resolve().parents[3] / "shared" / "writer_geometry.py")
wg = importlib.util.module_from_spec(spec)
__import__("sys").modules["wg_skip"] = wg
spec.loader.exec_module(wg)

A, B, C = (84200.0, 447500.0, 1.0), (84201.0, 447500.0, 1.0), (84201.0, 447501.0, 1.0)


@pytest.mark.parametrize("ring", [[A, B, B, A], [A, A, A, A], [A, B, (84203.0, 447500.0, 1.0), A]])
def test_collapsed_face_is_noted(ring):
    out = []
    assert wg.skip_collapsed(ring, out, feature="B1", polygon="P1")
    assert out[0]["feature"] == "B1" and out[0]["polygon"] == "P1" and out[0]["reason"]
    assert out[0]["ring"] == [list(p) for p in ring[:-1]]
    assert wg.skip_collapsed(ring, None)   # nobody asked for the list


def test_surface_is_kept():
    out = []
    assert not wg.skip_collapsed([A, B, C, A], out, feature="B1") and out == []
