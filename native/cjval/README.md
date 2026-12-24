# cgml_cjval

[cjval](https://github.com/cityjson/cjval), the official CityJSON validator (MIT, `LICENSE-cjval`), as a Python module.
The published `cjvalpy` stops at Python 3.11 and an old cjval, so City Modeler builds its own. `shared/cjval.py` uses it
after every CityJSON export.

One wheel per system serves Python 3.11 and newer. The GitHub workflow `.github/workflows/cjval-wheels.yml` builds and
tests all four (Windows, Linux, macOS arm64 and Intel) when this folder changes; download its artifacts. By hand:

    python -m pip wheel ./native/cjval --no-deps -w native/cjval/dist        # Windows, macOS; needs Rust
    docker run --rm -v "$PWD/native/cjval:/io" ghcr.io/pyo3/maturin:latest \
        build --release --locked --compatibility manylinux_2_28 -o /io/dist   # Linux; runs on glibc 2.28 and newer

Commit the wheels in `dist/`; `scripts/fetch_deps.py --python-only` copies them into `wheels/` and lists them in
`blender_manifest.toml`. Built so far: Windows x64, Linux x64. Without a wheel for the system the Save tab says "not run".

New cjval version: raise it twice in `Cargo.toml`, run `cargo update`, build again, delete the old wheel.
