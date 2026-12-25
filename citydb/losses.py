# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
# citydb/losses.py
"""What a new version of a building will not have although the current one in 3DCityDB has it (no bpy).

The scene does not hold everything a city model can say about a building, and nothing carries the rest over to the
new version. ``in_file`` lists what the exported file has, ``in_database`` what the current rows have; ``lost`` is the
difference in the user's words. What the user edits in Blender (surfaces, windows, installations) is not compared by
number: fewer of them is an edit, not a loss.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from typing import Dict, List, Mapping, Sequence, Tuple

_ID = "{http://www.opengis.net/gml/3.2}id"
_LOD = re.compile(r"lod(\d)(\w*)")
# written by the add-on or citydb-tool for every version, or kept in a column of their own
_IGNORED = frozenset({"boundedBy", "envelope", "creationDate", "terminationDate", "validFrom", "validTo", "identifier",
                      "reasonForUpdate", "updatingPerson", "lineage", "lastModificationDate"})
# sub-features that are edited in Blender
_EDITED = re.compile(r".*Surface|Window|Door|BuildingPart|BuildingInstallation|(Auxiliary)?Traffic(Area|Space)|Section|"
                     r"Intersection|Marking|Hole|Address")
REFERENCES, ADDRESSES, TERRAIN = "external reference", "address", "terrain line"


class Inventory:
    """``things``: counts of references, addresses and geometries by name; ``attributes``: ``(of the building itself,
    name)``; ``classes``: sub-features; ``textures``: textured rings per appearance theme."""

    def __init__(self):
        self.things, self.attributes, self.classes, self.textures = Counter(), set(), Counter(), Counter()

    def geometry(self, name: str) -> None:
        m = _LOD.match(name)
        if m is None:
            return
        level, what = m.groups()
        self.things[TERRAIN if "Terrain" in what else f"LoD{level} footprint" if level == "0" else f"LoD{level} geometry"] += 1
        if "Solid" in what:
            self.things[f"closed LoD{level} solid"] += 1


def _local(el) -> str:
    return el.tag.rsplit("}", 1)[-1]


# --------------------------------------------------------------------------- the file
def in_file(path: str) -> Dict[str, Inventory]:
    """``{gml:id: Inventory}`` of the top-level members of a CityGML 3.0 file the add-on wrote."""
    out: Dict[str, Inventory] = {}
    shared: List[ET.Element] = []
    rings: Dict[str, str] = {}   # ring id -> member, for an appearance outside the members
    depth = 0
    for event, el in ET.iterparse(path, events=("start", "end")):
        depth += 1 if event == "start" else -1
        if event == "start" or depth != 1:
            continue
        if _local(el) == "cityObjectMember" and len(el):
            inv = out[el[0].get(_ID) or ""] = Inventory()
            _feature(el[0], inv, True)
            rings.update((r.get(_ID), el[0].get(_ID)) for r in el.iter() if _local(r) == "LinearRing" and r.get(_ID))
        elif _local(el) == "appearanceMember":
            shared.append(ET.fromstring(ET.tostring(el)))
        el.clear()
    for member in shared:
        for theme, ring in _textured(member):
            if ring in rings:
                out[rings[ring]].textures[theme] += 1
    return out


def _feature(el, inv: Inventory, top: bool) -> None:
    for prop in el:
        name = _local(prop)
        if name in _IGNORED:
            continue
        child = prop[0] if len(prop) else None
        if name == "externalReference":
            inv.things[REFERENCES] += 1
        elif name == "address":
            inv.things[ADDRESSES] += 1
        elif name == "appearance":
            for theme, _ring in _textured(prop):
                inv.textures[theme] += 1
        elif _LOD.match(name):
            inv.geometry(name)
        elif name == "genericAttribute":
            inv.attributes.update((top, (e.text or "").strip()) for e in prop.iter() if _local(e) == "name")
        elif child is not None and child.get(_ID):
            inv.classes[_local(child)] += 1
            _feature(child, inv, False)
        elif child is not None or (prop.text or "").strip():
            inv.attributes.add((top, name))


def _textured(el):
    """``(theme, ring id)`` of every textured ring below ``el``."""
    for app in el.iter():
        if _local(app) != "Appearance":
            continue
        theme = next((e.text or "" for e in app if _local(e) == "theme"), "")
        for tex in app.iter():
            if _local(tex) == "ParameterizedTexture":
                yield from ((theme, (e.text or "").strip().lstrip("#")) for e in tex.iter() if _local(e) == "ring")


# --------------------------------------------------------------------------- the database
def in_database(conn, schema: str, fids: Mapping[str, int]) -> Dict[str, Inventory]:
    """``{objectid: Inventory}`` of the rows ``{objectid: feature id}``."""
    from .client import _psycopg
    _, sql = _psycopg()
    out = {oid: Inventory() for oid in fids}
    if not fids:
        return out
    name_of = {fid: oid for oid, fid in fids.items()}
    tables = {n: sql.Identifier(schema, n) for n in ("feature", "property", "objectclass", "geometry_data", "appearance",
                                                     "appear_to_surface_data", "surface_data_mapping")}
    tree = ("WITH RECURSIVE t(root, id) AS (SELECT i, i FROM unnest(%s::bigint[]) i UNION SELECT t.root, p.val_feature_id "
            "FROM t JOIN {property} p ON p.feature_id = t.id WHERE p.val_feature_id IS NOT NULL AND p.val_relation_type = 1) ")

    def ask(query):
        return conn.execute(sql.SQL(tree + query).format(**tables), [list(name_of)]).fetchall()

    for root, own, name, n, ref, address, geometry, other in ask(
            "SELECT t.root, t.id = t.root, p.name, count(*), bool_or(p.name = 'externalReference'), "
            "bool_or(p.val_address_id IS NOT NULL), bool_or(p.val_geometry_id IS NOT NULL OR p.val_implicitgeom_id IS NOT NULL), "
            "bool_or(p.val_feature_id IS NOT NULL OR p.val_appearance_id IS NOT NULL) "
            "FROM t JOIN {property} p ON p.feature_id = t.id WHERE p.parent_id IS NULL GROUP BY 1, 2, 3"):
        inv = out[name_of[root]]
        if ref:
            inv.things[REFERENCES] += n
        elif address:
            inv.things[ADDRESSES] += n
        elif geometry:
            inv.geometry(name)
        elif not other and name not in _IGNORED:
            inv.attributes.add((own, name))
    for root, classname, n in ask("SELECT t.root, c.classname, count(*) FROM t JOIN {feature} f ON f.id = t.id "
                                  "JOIN {objectclass} c ON c.id = f.objectclass_id WHERE t.id <> t.root GROUP BY 1, 2"):
        out[name_of[root]].classes[classname] += n
    for root, theme, n in ask(
            "SELECT t.root, coalesce(a.theme, ''), sum((SELECT count(*) FROM jsonb_object_keys(m.texture_mapping))) "
            "FROM t JOIN {geometry_data} g ON g.feature_id = t.id JOIN {surface_data_mapping} m ON m.geometry_data_id = g.id "
            "JOIN {appear_to_surface_data} s ON s.surface_data_id = m.surface_data_id JOIN {appearance} a ON a.id = s.appearance_id "
            "WHERE jsonb_typeof(m.texture_mapping) = 'object' GROUP BY 1, 2"):
        out[name_of[root]].textures[theme] += int(n)
    return out


# --------------------------------------------------------------------------- the difference
def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 'es' if noun.endswith('s') else 's'}"


def lost(old: Inventory, new: Inventory) -> List[str]:
    """What ``new`` does not have, most telling first."""
    out = [_count(old.things[k] - new.things[k], k) for k in (REFERENCES, ADDRESSES) if old.things[k] > new.things[k]]
    for thing in sorted(set(old.things) - set(new.things) - {REFERENCES, ADDRESSES}, key=lambda t: (t != TERRAIN, t)):
        level = re.fullmatch(r"closed (LoD\d) solid", thing)
        if level is None or f"{level[1]} geometry" in new.things:   # else the whole LoD is named
            out.append(thing)
    left, most = sum(new.textures.values()), max(old.textures.values(), default=0)
    if most and not left:
        out.append("textures")
    elif left < most:
        out.append(f"textures of {_count(most - left, 'surface')}")
    if left and len(old.textures) > len(new.textures):   # the scene has one theme, and writes it under its own name
        out.append(_count(len(old.textures) - len(new.textures), "other texture theme"))
    for name, n in sorted(old.classes.items()):
        if n > new.classes[name] and not _EDITED.fullmatch(name):
            words = re.sub(r"(?<!^)(?=[A-Z])", " ", name).lower()
            out.append(_count(n - new.classes[name], words.replace("building ", "") if words != "building unit" else words))
    names = sorted({name for _own, name in old.attributes - new.attributes})
    if names:
        out.append(f"attribute{'s' if len(names) > 1 else ''} " + ", ".join(names[:4])
                   + (f" and {len(names) - 4} more" if len(names) > 4 else ""))
    return out


def grouped(found: Sequence[Tuple[str, Sequence[str]]]) -> List[Tuple[List[str], str]]:
    """``[(names, what they lose)]``: buildings that lose the same are one entry, whatever the numbers in it are."""
    groups: Dict[tuple, List[Tuple[str, Sequence[str]]]] = defaultdict(list)
    for name, items in found:
        if items:
            groups[tuple(re.sub(r"^\d+ |(?<=textures of )\d+ |(?<=ss)es$|(?<!s)s$", "", i) for i in items)].append((name, items))
    out = []
    for members in groups.values():
        same = all(list(items) == list(members[0][1]) for _n, items in members)
        texts = members[0][1] if same else [max((items[k] for _n, items in members), key=_number)
                                            for k in range(len(members[0][1]))]
        out.append(([n for n, _i in members],
                    ", ".join(texts if same else (re.sub(r"^(\d+)", r"up to \1", t) for t in texts))))
    return sorted(out, key=lambda g: -len(g[0]))


def _number(text: str) -> int:
    m = re.search(r"\d+", text)
    return int(m[0]) if m else 0


def lines(found: Sequence[Tuple[str, Sequence[str]]], limit: int = 6, kept: bool = True) -> List[str]:
    """The text of a dialog; nothing when nothing is lost."""
    groups = grouped(found)
    if not groups:
        return []
    out = []
    for names, what in groups[:limit]:
        who = names[0] if len(names) == 1 else f"{len(names)} buildings"
        out.append("Not kept in the new version" + (f" of {who}" if len(found) > 1 else "") + f": {what}.")
    if len(groups) > limit:
        out.append(f"... and something of {sum(len(n) for n, _w in groups[limit:])} more buildings.")
    out[-1] += " They stay in the old version (history)." if kept else " The old version is deleted: they are gone."
    return out


def short(found: Sequence[Tuple[str, Sequence[str]]]) -> str:
    """The same for the end of a result line, "" when nothing is lost."""
    groups = grouped(found)
    if not groups:
        return ""
    n = sum(len(names) for names, _w in groups)
    return "not kept from the old version: " + groups[0][1] + (f" and more in {n} buildings" if len(groups) > 1
                                                               else f" (each of {n} buildings)" if n > 1 else "")
