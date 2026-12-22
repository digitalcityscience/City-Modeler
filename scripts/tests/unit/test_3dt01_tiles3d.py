"""3DT-1: 3D Tiles source, bpy-free parts (format, selection, georeferencing, auth, cache).

Synthetic fixtures only (scripts/tests/tiles3d_fixtures.py); no Hamburg data until its licence is known.
Needs numpy + pyproj (skipped otherwise).
"""
import http.server
import json
import os
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts" / "tests"))

np = pytest.importorskip("numpy")
pytest.importorskip("pyproj")

from shared.tiles3d import fmt, geo, net, pipeline  # noqa: E402
import tiles3d_fixtures as fx  # noqa: E402


@pytest.fixture(scope="module")
def fixture(tmp_path_factory):
    return fx.write_fixture(str(tmp_path_factory.mktemp("tiles")))


def _cfg(url):
    return geo.custom_source(url, **fx.source_kwargs())


def _run(fixture, **kw):
    cx, cy = fixture["center"]
    req = pipeline.LoadRequest(_cfg(fixture["url"]), fx.CRS, geo.buffered(cx, cy, cx, cy, 100.0), **kw)
    return pipeline.run(req, net.Fetcher(fixture["url"], use_cache=False))


def _max_nn(a, b):
    return float(np.sqrt(((a[:, None, :] - b[None, :, :]) ** 2).sum(-1)).min(1).max())


# ------------------------------------------------------------------ selection + placement

def test_buildings_in_aoi_are_complete_and_exactly_placed(fixture):
    res = _run(fixture)
    got = {b.key: b for b in res.buildings}
    glb_key = next(k for k in got if k.startswith("glbtile.glb#"))
    names = set(got) - {glb_key} | {"BLDG_GLB"}
    assert names == fixture["inside_100m"]
    expected = dict(fixture["buildings"])
    expected[glb_key] = expected.pop("BLDG_GLB")
    for key, b in got.items():
        v, t = expected[key]
        assert len(b.triangles) == len(t)            # whole building, never clipped
        assert _max_nn(b.vertices, v) < 1e-3          # mm-exact ECEF -> EPSG:25832
        assert _max_nn(v, b.vertices) < 1e-3
    assert res.stats["buildings_outside_aoi"] == 1   # BLDG_FAR_IN_TILE: same tile, outside the AOI
    assert res.origin == (564900.0, 5934300.0, pytest.approx(fx.GROUND, abs=1e-4))   # float32 glTF positions


def test_unsupported_structures_are_reported_not_skipped_silently(fixture):
    res = _run(fixture)
    notes = res.notes.counts()
    assert notes["IMPLICIT_TILING"] == 1
    assert notes["CONTENT_PNTS"] == 1
    assert notes["COARSER_LEVEL_DROPPED"] == 1        # ADD: parent + child hold BLDG_ADD, kept once
    assert notes["FEATURE_METADATA_NOT_READ"] == 1    # glb: EXT_mesh_features ids, no property table
    assert res.stats["contents_failed"] == 1
    assert "missing.b3dm" not in json.dumps(res.notes.items)   # far tile never selected


def test_ids_attributes_and_persistence(fixture):
    got = {b.key: b for b in _run(fixture).buildings}
    a = got["BLDG_A"]
    assert a.persistent_id and a.attributes["Adresse"] == "Musterweg 1"
    assert "GrundhÃ¶he NN" in a.attributes        # raw source key; the builder repairs it
    glb_b = next(b for k, b in got.items() if k.startswith("glbtile.glb#"))
    assert glb_b.persistent_id is False


def test_textures_only_when_asked(fixture):
    plain = {b.key: b for b in _run(fixture).buildings}["BLDG_TEX"]
    assert plain.uvs is None and plain.materials[0].image is None
    tex = {b.key: b for b in _run(fixture, with_textures=True).buildings}["BLDG_TEX"]
    assert tex.uvs is not None and tex.uvs.shape == (len(tex.vertices), 2)
    assert tex.materials[0].image.startswith(b"\x89PNG") and tex.materials[0].image_ext == "png"


def test_already_present_ids_are_not_loaded_again(fixture):
    res = _run(fixture, skip_ids=frozenset({"BLDG_A"}))
    assert "BLDG_A" not in {b.key for b in res.buildings}
    assert res.stats["buildings_already_in_scene"] == 1


def test_tile_cap_stops_before_downloading(fixture):
    with pytest.raises(fmt.Unsupported) as e:
        _run(fixture, max_contents=2)
    assert e.value.code == "TOO_MANY_TILES"


def test_geometry_check_on_loaded_meshes(fixture):
    res = _run(fixture, check_geometry=True)
    a = {b.key: b for b in res.buildings}["BLDG_A"]
    assert a.geometry_check["closed"] and not a.geometry_check["codes"]
    v, t = fx.box(0, 0, 4, 4, 4)
    open_box = geo.check_mesh(v, t[:-2])
    assert "CGML_SHELL_OPEN" in open_box["codes"] and not open_box["closed"]


# ------------------------------------------------------------------ format details

def test_bounding_volume_tests():
    r = fmt.GeoRect(0.17, 0.93, 0.171, 0.931)
    assert r.hits_region([0.1705, 0.9305, 0.2, 0.94, 0, 1])
    assert not r.hits_region([0.172, 0.93, 0.173, 0.931, 0, 1])
    assert r.hits_region([3.0, 0.93, -3.0, 0.931, 0, 1]) is False      # antimeridian split, far away
    lon, lat = 0.1705, 0.9305
    n = fmt.WGS84_A / np.sqrt(1 - fmt.WGS84_E2 * np.sin(lat) ** 2)      # geodetic -> ECEF
    c = np.array([n * np.cos(lat) * np.cos(lon), n * np.cos(lat) * np.sin(lon), n * (1 - fmt.WGS84_E2) * np.sin(lat)])
    assert fmt.ecef_to_geodetic(c)[:2] == (pytest.approx(lon, abs=1e-9), pytest.approx(lat, abs=1e-9))
    assert fmt.volume_hits({"sphere": [*c, 10.0]}, np.eye(4), r)
    with pytest.raises(fmt.Unsupported):
        fmt.volume_hits({"cylinder": [1]}, np.eye(4), r)


def test_unsupported_content_codes():
    with pytest.raises(fmt.Unsupported) as e:
        fmt.decode_content(b"i3dm" + b"\0" * 40, "x.i3dm", with_textures=False)
    assert e.value.code == "CONTENT_I3DM"
    v, t = fx.box(0, 0, 1, 1, 1)
    g = fx.glb([{"positions": v, "triangles": t, "batch": np.zeros(8)}],
               extensions_used=["KHR_draco_mesh_compression"], extensions_required=["KHR_draco_mesh_compression"])
    with pytest.raises(fmt.Unsupported) as e:
        fmt.decode_content(g, "d.glb", with_textures=False)
    assert e.value.code == "GLTF_EXTENSION_REQUIRED"
    with pytest.raises(fmt.Unsupported) as e:
        fmt.select_contents({"extensionsRequired": ["3DTILES_foo"], "root": {}}, "u", fmt.GeoRect(0, 0, 1, 1),
                            None, fmt.Notes())
    assert e.value.code == "TILESET_EXTENSION_REQUIRED"


def test_hamburg_preset_is_source_config_not_code():
    hh = geo.PRESETS[geo.DEFAULT_PRESET]
    assert hh.url == "https://www.daten-hamburg.de/gdi3d/datasource-data/LoD3_untexturiert/tileset.json"
    assert (hh.geocentric_crs, hh.height_mode, hh.vertical_crs) == ("EPSG:4936", geo.HEIGHT_AS_DELIVERED, "EPSG:7837")
    assert geo.with_url(hh, " https://example.org/t.json ").url == "https://example.org/t.json"
    with pytest.raises(ValueError):
        geo.custom_source("ftp://x/t.json").validate()
    with pytest.raises(ValueError):
        geo.custom_source("https://x/t.json", height_mode=geo.HEIGHT_TO_VERTICAL).validate()
    assert geo.buffered(0, 0, 0, 0, 1e9) == (-geo.MAX_BUFFER_M, -geo.MAX_BUFFER_M, geo.MAX_BUFFER_M, geo.MAX_BUFFER_M)


# ------------------------------------------------------------------ authentication + cache

class _Recorder(http.server.BaseHTTPRequestHandler):
    log_message = lambda *a: None  # noqa: E731

    def do_GET(self):
        srv = self.server
        srv.seen.append((self.path, self.headers.get("Authorization"), self.headers.get("X-API-Key")))
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", srv.redirect_to)
            self.end_headers()
            return
        body = srv.files.get(self.path)
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _server(files):
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
    s.files, s.seen, s.redirect_to = files, [], ""
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, f"http://127.0.0.1:{s.server_address[1]}"


def test_credentials_go_only_to_the_endpoint_origin(tmp_path):
    other, other_url = _server({"/child.json": b"{}", "/c.bin": b"other"})
    home, home_url = _server({"/tileset.json": b"{}", "/c.bin": b"home"})
    home.redirect_to = other_url + "/c.bin"
    try:
        auth = net.Auth(net.AUTH_BEARER, token="s3cr3t-token")
        f = net.Fetcher(home_url + "/tileset.json", auth, cache_root=str(tmp_path))
        f.get(home_url + "/c.bin")
        f.get(other_url + "/child.json")
        f.get(home_url + "/redirect")            # 302 to the other origin
        assert home.seen[0] == ("/c.bin", "Bearer s3cr3t-token", None)
        assert all(h is None for _, h, _ in other.seen), other.seen     # neither direct nor via redirect
        assert f.stats["authenticated_requests"] == 2   # /c.bin and /redirect, both on the home origin
        assert home.seen[-1] == ("/redirect", "Bearer s3cr3t-token", None)
        hdr = net.Fetcher(home_url + "/tileset.json", net.Auth(net.AUTH_HEADERS, headers={"X-API-Key": "k-123"}),
                          use_cache=False)
        hdr.get(home_url + "/c.bin")
        assert home.seen[-1][2] == "k-123"
    finally:
        home.shutdown()
        other.shutdown()


def test_no_credentials_over_plain_http_except_localhost():
    with pytest.raises(ValueError):
        net.Fetcher("http://example.org/tileset.json", net.Auth(net.AUTH_BEARER, token="t"))
    net.Fetcher("http://127.0.0.1:9/tileset.json", net.Auth(net.AUTH_BEARER, token="t"), use_cache=False)
    with pytest.raises(ValueError):
        net.Fetcher("https://example.org/t.json", net.Auth(net.AUTH_BASIC, username="u"))


def test_cache_is_isolated_per_credential(tmp_path):
    home, url = _server({"/tileset.json": b'{"root": {}}', "/c.bin": b"data"})
    try:
        def fetcher(token):
            a = net.Auth(net.AUTH_BEARER, token=token) if token else None
            return net.Fetcher(url + "/tileset.json", a, cache_root=str(tmp_path))
        f1, f1b, f2, pub = fetcher("one"), fetcher("one"), fetcher("two"), fetcher(None)
        assert f1._ns_auth == f1b._ns_auth != f2._ns_auth
        assert pub._ns_auth == "public" and f1._ns_auth.startswith("auth-")
        assert "one" not in f1._ns_auth
        f1.get(url + "/c.bin")
        f1b.get(url + "/c.bin")
        assert f1b.stats["cache_hits"] == 1
        f2.get(url + "/c.bin")
        pub.get(url + "/c.bin")
        assert f2.stats["cache_hits"] == 0 and pub.stats["cache_hits"] == 0
        assert sum(1 for p, *_ in home.seen if p == "/c.bin") == 3
        for dirpath, _, files in os.walk(tmp_path):         # no secret on disk
            for n in files:
                assert b"one" not in open(os.path.join(dirpath, n), "rb").read() or n == "c.bin"
    finally:
        home.shutdown()


def test_changed_tileset_version_clears_its_cache(tmp_path):
    home, url = _server({"/t/tileset.json": b'{"asset": {"tilesetVersion": "1"}, "root": {}}', "/t/c.bin": b"v1"})
    try:
        f = net.Fetcher(url + "/t/tileset.json", cache_root=str(tmp_path))
        f.root_tileset()
        assert f.get(url + "/t/c.bin") == b"v1"
        home.files["/t/tileset.json"] = b'{"asset": {"tilesetVersion": "2"}, "root": {}}'
        home.files["/t/c.bin"] = b"v2"
        g = net.Fetcher(url + "/t/tileset.json", cache_root=str(tmp_path))
        g.root_tileset()
        assert g.get(url + "/t/c.bin") == b"v2"
    finally:
        home.shutdown()


def test_secrets_are_redacted_and_hidden():
    a = net.Auth(net.AUTH_BASIC, username="me", password="pw-xyz")
    assert "pw-xyz" not in repr(a)
    hdr = a.http_headers()["Authorization"]
    assert net.redact(f"failed with pw-xyz and {hdr}", a) == "failed with *** and ***"
    assert net.Auth.from_secret(net.AUTH_BASIC, a.to_secret()).password == "pw-xyz"
    k1 = net.credential_key("https://h.example/a/tileset.json", net.AUTH_BEARER)
    assert k1 == net.credential_key("https://h.example:443/b/other.json", net.AUTH_BEARER)
    assert k1 != net.credential_key("https://other.example/a/tileset.json", net.AUTH_BEARER)
    with pytest.raises(ValueError):
        net.Auth(net.AUTH_HEADERS, headers={"Bad Header": "v"}).validate()
