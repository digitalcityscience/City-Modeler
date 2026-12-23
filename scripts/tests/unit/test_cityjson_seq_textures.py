"""CityJSONSeq: each feature carries the textures it uses, renumbered like its vertices (no Blender)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from shared.cityjson_writer import features, validate_document, validate_feature  # noqa: E402


def _building(v0, tex, uv0):
    quad = [[[v0, v0 + 1, v0 + 2, v0 + 3]]]
    return {"type": "Building", "geometry": [{
        "type": "MultiSurface", "lod": "2", "boundaries": quad + [[[v0, v0 + 3, v0 + 2]]],
        "texture": {"Default": {"values": [[[tex, uv0, uv0 + 1, uv0 + 2, uv0 + 3]], [[None]]]}}}]}


def _doc():
    verts = [[x, y, 0] for x in (0, 10) for y in (0, 1)] + [[x, y, 0] for x in (20, 30) for y in (0, 1)]
    return {"type": "CityJSON", "version": "2.0", "transform": {"scale": [0.001] * 3, "translate": [0, 0, 0]},
            "metadata": {}, "vertices": verts,
            "CityObjects": {"A": _building(0, 0, 0), "B": _building(4, 1, 4)},
            "appearance": {"textures": [{"type": "PNG", "image": "appearance/a.png"},
                                        {"type": "JPG", "image": "appearance/b.jpg"}],
                           "vertices-texture": [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0.5], [1, 0.5], [1, 1], [0, 1]]}}


def test_document_with_textures_is_valid():
    assert validate_document(_doc()) == []


def test_each_feature_has_its_own_textures():
    header, feats = features(_doc())
    assert "appearance" not in header
    by_id = {f["id"]: f for f in feats}
    b = by_id["B"]
    assert b["appearance"]["textures"] == [{"type": "JPG", "image": "appearance/b.jpg"}]
    assert b["appearance"]["vertices-texture"] == [[0, 0.5], [1, 0.5], [1, 1], [0, 1]]
    vals = b["CityObjects"]["B"]["geometry"][0]["texture"]["Default"]["values"]
    assert vals == [[[0, 0, 1, 2, 3]], [[None]]]   # texture 1 -> 0, uv 4..7 -> 0..3, untextured stays
    for f in feats:
        assert validate_feature(header, f) == []


def test_broken_texture_index_is_caught():
    doc = _doc()
    doc["CityObjects"]["A"]["geometry"][0]["texture"]["Default"]["values"][0][0][0] = 5
    assert validate_document(doc)
