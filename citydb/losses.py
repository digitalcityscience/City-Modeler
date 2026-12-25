# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
# citydb/losses.py
"""What a new version of a building will not have although the current one in 3DCityDB has it (no bpy).

The scene does not hold everything a city model can say about a building, and nothing carries the rest over to the
new version. Nothing here lists what may get lost: ``in_database`` reads every property row of the current version
(name, type, unit, code list, how often), ``in_file`` the same of the exported file, and ``lost`` names every row the
file has no counterpart for. A kind nobody thought of is named like any other. Another value is an edit, not a loss,
and so are fewer surfaces, windows or installations: they are edited in Blender.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from typing import Dict, List, Mapping, Sequence, Tuple

_ID = "{http://www.opengis.net/gml/3.2}id"
_HREF = "{http://www.w3.org/1999/xlink}href"
_LOD = re.compile(r"lod(\d)(\w*)")
# new for every version: the write itself, or the time the version starts and ends
_IGNORED = frozenset({"boundedBy", "creationDate", "terminationDate"})
# sub-features that are edited in Blender
_EDITED = re.compile(r".*Surface|Window|Door|BuildingPart|BuildingInstallation|(Auxiliary)?Traffic(Area|Space)|Section|"
                     r"Intersection|Marking|Hole|Address")
REFERENCES, ADDRESSES, TERRAIN = "external reference", "address", "terrain line"
# the types of generic attributes in a file, as 3DCityDB calls them
_TYPES = {"StringAttribute": "String", "IntAttribute": "Integer", "DoubleAttribute": "Double", "DateAttribute": "Timestamp",
          "UriAttribute": "URI", "MeasureAttribute": "Measure", "CodeAttribute": "Code"}
# columns of an address, and the element they are in a file
_ADDRESS = {"street": "Thoroughfare", "house_number": "Number", "po_box": "PostOfficeBox", "zip_code": "PostCode",
            "city": "Locality", "state": "AdministrativeArea", "country": "Country", "free_text": "FreeTextAddress",
            "multi_point": "multiPoint"}


class Row(Counter):
    """How often one property is there: ``n``, with a ``unit``, with a ``code list``, and per ``type ...``."""


class Inventory:
    """``rows``: ``{(class, "" for the building itself; name): Row}``; ``things``: counts of references, addresses and
    geometries by name; ``classes``: sub-features; ``textures``: textured rings per appearance theme; ``themes``,
    ``looks``: of its appearances; ``models``: ``{LoD: {surface | opening | installation | part | shape: n}}``."""

    def __init__(self):
        self.things, self.classes, self.textures = Counter(), Counter(), Counter()
        self.rows, self.models = defaultdict(Row), defaultdict(Counter)
        self.themes, self.looks = set(), set()

    def geometry(self, name: str) -> None:
        m = _LOD.match(name)
        if m is None:
            self.things[name] += 1
            return
        level, what = m.groups()
        self.things[TERRAIN if "Terrain" in what else f"LoD{level} footprint" if level == "0" else f"LoD{level} geometry"] += 1
        if "Solid" in what:
            self.things[f"closed LoD{level} solid"] += 1

    def row(self, cls: str, name: str, n: int = 1, units: int = 0, lists: int = 0, kind: str = "") -> None:
        row = self.rows[cls, name]
        row.update({"n": n, "unit": units, "code list": lists})
        if kind:
            row["type " + kind] += n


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
            _feature(el[0], inv, "")
            rings.update((r.get(_ID), el[0].get(_ID)) for r in el.iter() if _local(r) == "LinearRing" and r.get(_ID))
        elif _local(el) == "appearanceMember":
            shared.append(ET.fromstring(ET.tostring(el)))
        el.clear()
    for member in shared:
        for inv in out.values():
            _looks(member, inv)
        for theme, ring in _textured(member):
            if ring in rings:
                out[rings[ring]].textures[theme] += 1
    return out


def _feature(el, inv: Inventory, cls: str) -> None:
    for prop in el:
        name = _local(prop)
        child = prop[0] if len(prop) else None
        if name in _IGNORED:
            continue
        if name == "address" and child is not None:
            inv.things[ADDRESSES] += 1
            there = {_local(e) for e in child.iter() if any((t or "").strip() for t in e.itertext())}
            inv.things.update(f"address {c}" for c, element in _ADDRESS.items() if element in there)
        elif name == "appearance":
            _looks(prop, inv)
            for theme, _ring in _textured(prop):
                inv.textures[theme] += 1
        elif _LOD.match(name) or child is not None and child.tag.startswith("{http://www.opengis.net/gml"):
            inv.geometry(name)
        elif child is not None and child.get(_ID):
            inv.classes[_local(child)] += 1
            _feature(child, inv, _local(child))
        else:
            _property(prop, inv, cls, "")


def _property(prop, inv: Inventory, cls: str, parent: str) -> None:
    """One property, and those inside its value: 3DCityDB has a row for each."""
    child, name = prop[0] if len(prop) else None, _local(prop)
    if name == "genericAttribute" and child is not None:
        name = next((e.text or "" for e in child if _local(e) == "name"), "").strip()
        value = next((e for e in child if _local(e) == "value"), child)
        listed = value.get("codeSpace") or any(_local(e) == "codeSpace" for e in child)
        inv.row(cls, parent + name, 1, bool(value.get("uom")), bool(listed), _TYPES.get(_local(child), _local(child)))
        for e in child:   # the members of a set
            if _local(e) == "genericAttribute":
                _property(e, inv, cls, name + "/")
    elif name == "externalReference":
        inv.things[REFERENCES] += 1
    elif child is not None or (prop.text or "").strip() or prop.get(_HREF):
        inv.row(cls, parent + name, 1, bool(prop.get("uom")), bool(prop.get("codeSpace")))
        for e in child if child is not None else ():
            _property(e, inv, cls, name + "/")


def _looks(el, inv: Inventory) -> None:
    """Themes, and what an appearance says about its surfaces beside the targets, as the columns of 3DCityDB are named."""
    for app in el.iter():
        if _local(app) == "Appearance":
            inv.themes.update((e.text or "").strip() for e in app if _local(e) == "theme")
            for data in app.iter():
                if _local(data) == "surfaceData" and len(data):
                    inv.looks.add(_local(data[0]))
                    inv.looks.update(_local(e).lower() for e in data[0] if (e.text or "").strip() or len(e))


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
    tables = {n: sql.Identifier(schema, n) for n in ("feature", "property", "objectclass", "datatype", "namespace", "address",
                                                     "geometry_data", "appearance", "appear_to_surface_data", "surface_data",
                                                     "surface_data_mapping")}
    # inst: the installation a part of the building belongs to
    tree = ("WITH RECURSIVE t(root, id, inst) AS (SELECT i, i, NULL::bigint FROM unnest(%s::bigint[]) i UNION SELECT t.root, "
            "p.val_feature_id, coalesce(t.inst, CASE WHEN p.name ILIKE '%%installation' THEN p.val_feature_id END) "
            "FROM t JOIN {property} p ON p.feature_id = t.id WHERE p.val_feature_id IS NOT NULL AND p.val_relation_type = 1), "
            "f AS (SELECT t.*, CASE WHEN t.id = t.root THEN '' ELSE c.classname END AS cls FROM t JOIN {feature} o ON o.id = t.id "
            "JOIN {objectclass} c ON c.id = o.objectclass_id) ")

    def ask(query):
        return conn.execute(sql.SQL(tree + query).format(**tables), [list(name_of)]).fetchall()

    for root, cls, name, kind, address, geometry, n, units, lists in ask(
            "SELECT f.root, f.cls, concat_ws('/', pp.name, p.name), CASE WHEN n.alias = 'gen' THEN d.typename ELSE '' END, "
            "p.val_address_id IS NOT NULL, p.val_geometry_id IS NOT NULL OR p.val_implicitgeom_id IS NOT NULL, "
            "count(*), count(p.val_uom), count(p.val_codespace) FROM f JOIN {property} p ON p.feature_id = f.id "
            "LEFT JOIN {property} pp ON pp.id = p.parent_id LEFT JOIN {namespace} n ON n.id = p.namespace_id "
            "LEFT JOIN {datatype} d ON d.id = p.datatype_id WHERE p.val_appearance_id IS NULL "
            "AND (p.val_feature_id IS NULL OR p.val_relation_type IS DISTINCT FROM 1) GROUP BY 1, 2, 3, 4, 5, 6"):
        inv = out[name_of[root]]
        if name == "externalReference":
            inv.things[REFERENCES] += n
        elif address:
            inv.things[ADDRESSES] += n
        elif geometry:
            inv.geometry(name)
        elif name not in _IGNORED:
            inv.row(cls, name, n, units, lists, kind)
    # what 3DCityDB keeps in columns of the feature
    for root, cls, identifier, space, start, end, lineage in ask(
            "SELECT f.root, f.cls, count(o.identifier), count(o.identifier_codespace), count(o.valid_from), count(o.valid_to), "
            "count(o.lineage) FROM f JOIN {feature} o ON o.id = f.id GROUP BY 1, 2"):
        for name, n, lists in (("identifier", identifier, space), ("validFrom", start, 0), ("validTo", end, 0), ("lineage", lineage, 0)):
            if n:
                out[name_of[root]].row(cls, name, n, 0, lists)
    for root, *counts in ask("SELECT f.root, " + ", ".join(f"count(nullif(a.{c}::text, ''))" for c in _ADDRESS) + " FROM f JOIN {property} p "
                             "ON p.feature_id = f.id JOIN {address} a ON a.id = p.val_address_id GROUP BY 1"):
        out[name_of[root]].things.update({f"address {c}": n for c, n in zip(_ADDRESS, counts) if n})
    for root, cls, n in ask("SELECT root, cls, count(DISTINCT id) FROM f WHERE cls <> '' GROUP BY 1, 2"):
        out[name_of[root]].classes[cls] += n
    for root, level, what, n in ask(
            "SELECT f.root, substring(p.name from '^lod([0-9])'), CASE WHEN f.inst IS NOT NULL THEN 'installation' WHEN f.cls = '' "
            "THEN 'shape' WHEN f.cls ~ 'Window|Door' THEN 'opening' WHEN f.cls ~ 'Surface$' THEN 'surface' ELSE 'part' END, "
            "count(DISTINCT coalesce(f.inst, f.id)) FROM f JOIN {property} p ON p.feature_id = f.id WHERE p.name ~ '^lod[0-9]' "
            "AND p.name !~ 'Terrain' GROUP BY 1, 2, 3"):
        out[name_of[root]].models[f"LoD{level}"][what] += n
    for root, theme, kind, columns, n in ask(
            "SELECT f.root, coalesce(a.theme, ''), c.classname, array(SELECT DISTINCT k FROM unnest(array_agg(to_jsonb(d))) j, "
            "jsonb_object_keys(jsonb_strip_nulls(j)) k), sum(CASE WHEN jsonb_typeof(m.texture_mapping) = 'object' THEN "
            "(SELECT count(*) FROM jsonb_object_keys(m.texture_mapping)) ELSE 0 END) "
            "FROM f JOIN {geometry_data} g ON g.feature_id = f.id JOIN {surface_data_mapping} m ON m.geometry_data_id = g.id "
            "JOIN {surface_data} d ON d.id = m.surface_data_id JOIN {objectclass} c ON c.id = d.objectclass_id "
            "JOIN {appear_to_surface_data} s ON s.surface_data_id = d.id JOIN {appearance} a ON a.id = s.appearance_id "
            "GROUP BY 1, 2, 3"):
        inv = out[name_of[root]]
        inv.themes.add(theme)
        inv.looks.add(kind)
        inv.looks.update(re.sub("^(x3d|tex|gt)_", "", c).replace("_", "") for c in columns
                         if c not in ("id", "objectclass_id", "objectid", "tex_image_id"))
        if n:
            inv.textures[theme] += int(n)
    return out


# --------------------------------------------------------------------------- the difference
def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 'es' if noun.endswith('s') else 's'}"


def _names(names) -> str:
    names = sorted(names)
    return ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")


def lost(old: Inventory, new: Inventory) -> List[str]:
    """What ``new`` does not have, a whole LoD first."""
    out = []
    for level, parts in sorted(old.models.items(), reverse=True):
        if level != "LoD0" and f"{level} geometry" not in new.things:
            shown = [_count(parts[k], k) for k in ("surface", "opening", "installation", "part") if parts[k]]
            out.append(f"{level} model: " + ", ".join(shown or [_count(parts["shape"], "shape")]))
    out += [_count(old.things[k] - new.things[k], k) for k in (REFERENCES, ADDRESSES) if old.things[k] > new.things[k]]
    for thing in sorted(set(old.things) - set(new.things) - {REFERENCES, ADDRESSES}, key=lambda t: (t != TERRAIN, t)):
        level = re.search(r"LoD[1-9]", thing)
        if level is not None and f"{level[0]} geometry" not in new.things:   # the whole LoD is named
            continue
        if thing.startswith("address ") and not new.things[ADDRESSES]:
            continue
        out.append(thing.replace("_", " "))
    left, most = sum(new.textures.values()), max(old.textures.values(), default=0)
    if most and not left:
        out.append("textures")
    elif left < most:
        out.append(f"textures of {_count(most - left, 'surface')}")
    if left and len(old.textures) > len(new.textures):   # the scene has one theme, and writes it under its own name
        out.append(_count(len(old.textures) - len(new.textures), "other texture theme"))
    themes = {t for t in old.themes - new.themes if t}
    if themes:
        out.append(f"appearance theme name{'s' if len(themes) > 1 else ''} {_names(themes)}")
    looks = old.looks - new.looks - ({"ParameterizedTexture"} if most else set())
    if looks and not (most and not left):
        out.append(f"appearance setting{'s' if len(looks) > 1 else ''} {_names(looks)}")
    for name, n in sorted(old.classes.items()):
        if n > new.classes[name] and not _EDITED.fullmatch(name):
            words = re.sub(r"(?<!^)(?=[A-Z])", " ", name).lower()
            out.append(_count(n - new.classes[name], words.replace("building ", "") if words != "building unit" else words))
    return out + _lost_rows(old, new)


def _lost_rows(old: Inventory, new: Inventory) -> List[str]:
    names, fewer, facts = set(), Counter(), defaultdict(set)
    for (cls, name), was in old.rows.items():
        now = new.rows.get((cls, name), Row())
        # a surface that was deleted in Blender took its attributes with it
        n = was["n"] - now["n"] - max(0, old.classes[cls] - new.classes[cls])
        parent = old.rows.get((cls, name.split("/")[0])) if "/" in name else None
        if parent is not None and not new.rows.get((cls, name.split("/")[0])):
            continue   # named with what it belongs to
        shown = f"{cls} {name}".strip()
        if n > 0:
            if now["n"]:
                fewer[shown] += n
            else:
                names.add(shown)
        elif n == 0 and now["n"]:
            kinds = [k for k in was if k.startswith("type ") and was[k] > now[k]]
            if kinds:
                facts["type"].add(shown)
            else:
                for k in ("unit", "code list"):
                    if was[k] > now[k]:
                        facts[k].add(shown)
    out = [f"attribute{'s' if len(names) > 1 else ''} {_names(names)}"] if names else []
    out += [_count(n, f"{name} value") for name, n in sorted(fewer.items())[:4]]
    if len(fewer) > 4:
        out.append(_count(sum(fewer.values()) - sum(n for _k, n in sorted(fewer.items())[:4]), "other value"))
    return out + [f"{fact} of {_names(of)}" for fact, of in facts.items()]


_NUMBER = re.compile(r"(?<!\w)\d+(?= [a-z])")


def _alike(text: str) -> str:
    """``text`` without its numbers and their plurals."""
    return re.sub(r"# ([^,;:]*?)(?:(?<=ss)es|(?<!s)s)?(?=[,;:]|$)", r"# \1", _NUMBER.sub("#", text))


def _most(texts: Sequence[str]) -> str:
    """One text for several that are ``_alike``: with the greatest of each number."""
    if len(set(texts)) == 1:
        return texts[0]
    parts = [max(column, key=_number) for column in zip(*(t.split(", ") for t in texts))]
    return _NUMBER.sub(lambda m: "up to " + m[0], ", ".join(parts), count=1)


def _number(text: str) -> int:
    m = _NUMBER.search(text)
    return int(m[0]) if m else 0


def grouped(found: Sequence[Tuple[str, Sequence[str]]]) -> List[Tuple[List[str], str]]:
    """``[(names, what they lose)]``: buildings that lose the same are one entry, whatever the numbers in it are. Those
    that lose a whole LoD come first."""
    groups: Dict[tuple, List[Tuple[str, Sequence[str]]]] = defaultdict(list)
    for name, items in found:
        if items:
            groups[tuple(_alike(i) for i in items)].append((name, items))
    out = []
    for key, members in groups.items():
        texts = [_most([items[k] for _n, items in members]) for k in range(len(key))]
        out.append((" model: " not in key[0], [n for n, _i in members], ("; " if any(", " in t for t in texts) else ", ").join(texts)))
    return [(names, text) for _whole, names, text in sorted(out, key=lambda g: (g[0], -len(g[1])))]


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
