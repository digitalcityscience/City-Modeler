"""Remote OGC 3D Tiles as a context-building source (3DT-1).

bpy-free parts, used by ``ops/tiles3d.py``:

- ``fmt``      tileset traversal and content decoding (b3dm, glb, cmpt; numpy only)
- ``net``      HTTP fetch, cache, authentication scoped to the endpoint origin
- ``geo``      source configuration, AOI, ECEF -> scene CRS (pyproj), geometry check adapter
- ``pipeline`` one load: select tiles, download, decode, place, filter (runs in a worker thread)

Design: ``docs/3D_TILES_SOURCE.md``.
"""
