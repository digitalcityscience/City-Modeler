"""Make coincident vertices of a written CityGML tree identical (CityDoctor compares corners at 1e-8 m).

The Blender meshes hold float32 coordinates, every polygon is written from its own transform, so two polygons that
share a corner can differ in the 6th-8th decimal. City Modeler's own checks round to 0.1 mm and treat them as one
point; CityDoctor, val3dity and 3DCityDB compare exactly and call the shell open. ``snap_tree`` merges every group of
coordinates closer than ``tol`` (default 0.1 mm, the same tolerance as ``geometry_checks``) into the first one written,
in every ``gml:posList``. Only the text of the position lists changes (texture coordinates are separate elements).
"""
from __future__ import annotations

TOL_M = 1e-4
MAX_POINTS = 3_000_000   # beyond this a city-scale file: skipped (the pass is O(points))


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def snap_tree(root, tol: float = TOL_M, max_points: int = MAX_POINTS) -> dict:
    """Snap the coordinates of all ``posList`` elements under ``root`` (an ElementTree element). Returns
    ``{"points", "moved", "skipped"}``."""
    lists = [el for el in root.iter() if _local(el.tag) == "posList" and el.text]
    tokens = []
    for el in lists:
        t = el.text.split()
        dim = int(el.get("srsDimension") or 3)
        tokens.append((el, t, dim))
    n = sum(len(t) // 3 for _el, t, dim in tokens if dim == 3)
    if n == 0 or n > max_points:
        return {"points": n, "moved": 0, "skipped": n > max_points}
    pts, slot = [], []
    for li, (_el, t, dim) in enumerate(tokens):
        if dim != 3:
            continue
        for k in range(0, len(t) - 2, 3):
            pts.append((float(t[k]), float(t[k + 1]), float(t[k + 2])))
            slot.append((li, k))
    inv = 1.0 / tol
    cell = {}
    for i, (a, b, c) in enumerate(pts):
        cell.setdefault((int(a * inv // 1), int(b * inv // 1), int(c * inv // 1)), []).append(i)
    parent = list(range(len(pts)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for (ca, cb, cc), idx in cell.items():
        neigh = [cell[k] for k in ((ca + da, cb + db, cc + dc) for da in (-1, 0, 1) for db in (-1, 0, 1)
                                  for dc in (-1, 0, 1)) if k in cell]
        for i in idx:
            pi = pts[i]
            for group in neigh:
                for j in group:
                    if j > i:
                        pj = pts[j]
                        if abs(pi[0] - pj[0]) <= tol and abs(pi[1] - pj[1]) <= tol and abs(pi[2] - pj[2]) <= tol:
                            r1, r2 = find(i), find(j)
                            if r1 != r2:
                                parent[max(r1, r2)] = min(r1, r2)
    moved = 0
    for i in range(len(pts)):
        r = find(i)
        if r != i:
            li, k = slot[i]
            lj, kj = slot[r]
            new = tokens[lj][1][kj:kj + 3]
            if tokens[li][1][k:k + 3] != new:
                tokens[li][1][k:k + 3] = new
                moved += 1
    if moved:
        for el, t, _dim in tokens:
            el.text = " ".join(t)
    return {"points": n, "moved": moved, "skipped": False}
