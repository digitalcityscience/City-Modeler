# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
# citydb/update.py
"""Write one loaded feature back to 3DCityDB (T10, no bpy).

citydb-tool 1.3.0 behaviour this module is built on (local trial 2026-10-24,
see tickets/T10-selected-feature-update.md):

- ``--preview`` writes nothing; its log says ``Deleting N duplicates ... in
  preview mode`` and lists the features per type, so a dry run tells how many
  rows a real run would replace.
- A duplicate is every *active* row (``termination_date IS NULL``) whose
  objectid equals the file's ``gml:id``. ``terminate`` closes all of them (and
  their sub-features) and inserts the file as a new feature.id; ``delete``
  removes them physically; ``skip`` leaves the file out when they exist, so it
  never changes an existing feature.
- An import is not one transaction (measured 2026-12-25): the duplicates are
  terminated and committed first, then the features in batches from several
  threads. An import that breaks leaves buildings without a current version, so
  a real run goes through ``write_versions``.
- The envelope is taken from the file's ``gml:boundedBy`` unless
  ``--compute-extent`` is given, and ``creationDate`` from the file unless
  ``--creation-date`` is given.
"""

from __future__ import annotations

import re
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from . import interrupted
from .catalog import CatalogRow, InvalidId, _OBJECTID_TOKEN, _lod_text

# operator modes -> citydb-tool --import-mode
TOOL_MODES = {"TERMINATE": "terminate", "DELETE": "delete", "SKIP": "skip"}
# real runs of these modes need an explicit confirmation
CONFIRM_MODES = frozenset({"TERMINATE", "DELETE"})
DEFAULT_REASON = "Updated in Blender (CityGML add-on)"
# custom properties of the add-on that must never reach the database as generic attributes
INTERNAL_PREFIX = "cgml3_"

MODE_LABELS = {
    "TERMINATE": "terminate (keeps the old version, recommended)",
    "DELETE": "delete (removes the old version)",
    "SKIP": "skip (writes nothing if the feature exists)",
}

_DUPLICATES = re.compile(r"Deleting (\d+) duplicates? from database( in preview mode)?", re.IGNORECASE)
_SKIPPED_FILE = re.compile(r"All features to be imported are duplicates", re.IGNORECASE)
_SECTION = re.compile(r"(Preview of features to be imported|Import summary):", re.IGNORECASE)
_COUNT = re.compile(r"\]\s+([A-Za-z][\w.-]*:[A-Za-z][\w.-]*):\s+(\d+)\s*$")
_JAVA = re.compile(r"\b(java|org)\.\w|\w(Exception|Error)\b")   # for the log, not for a message
_LEVEL = re.compile(r"\[[^\]]*\b(ERROR|FATAL|WARN)\]\s*(.*)$")


def validate_objectid(objectid: str) -> str:
    objectid = (objectid or "").strip()
    if not objectid or not _OBJECTID_TOKEN.match(objectid):
        raise InvalidId(f"Invalid objectid: {objectid[:40]!r}")
    return objectid


# --------------------------------------------------------------------------- citydb-tool
def import_options(mode: str, *, preview: bool, reason: str = DEFAULT_REASON,
                   person: str = "") -> Dict[str, object]:
    """Keyword arguments for ``CityDBTool.import_citygml_to_db`` (besides file and connection).

    ``--compute-extent``: the box must follow the edited geometry, not the
    ``gml:boundedBy`` the exporter copied. ``--creation-date=now``: the new
    version starts when the old one is terminated.
    """
    if mode not in TOOL_MODES:
        raise ValueError(f"unknown update mode {mode}")
    opts: Dict[str, object] = {
        "import_mode": TOOL_MODES[mode],
        "compute_extent": True,
        "creation_date": "now",
        "preview": bool(preview),
    }
    if reason:
        opts["reason_for_update"] = reason
    if person:
        opts["updating_person"] = person
    return opts


class DatabaseChanged(Exception):
    """Somebody else wrote one of the features while this write was running."""


def _never() -> bool:
    return False


def write_versions(tool, path: str, conn_kw: Mapping, connect, schema: str, options: Mapping, *, end: str = "",
                   expect: Optional[Tuple[Sequence[str], Sequence[int]]] = None, on_output=None, closing=_never,
                   folder: str = "", about: Mapping = {}, ends: Optional[Iterable[int]] = None) -> Tuple[str, str, Dict[str, int]]:
    """Import the features of ``path`` and end the current rows they replace: all of it or nothing.

    The new rows are imported beside the old ones, under a reason only this write has; then one transaction ends the
    old ones (``end``: 'terminate' or 'delete' the current rows with the gml:ids that were written, '' leaves them)
    and takes that reason away. Whatever breaks before that, the new rows are deleted again. ``expect``: the
    ``(objectids, feature ids)`` that must be written and ended, nothing else; ids of deleted buildings are among
    them, and ``path`` may be empty. ``ends``: without ``expect``, the current rows the user knows of; when others would
    end too, nothing is written. ``options``: the other arguments of ``import_citygml_to_db``.
    ``closing()``: Blender is about to go, stop and take back. ``folder``, ``about``: where the record of this write is
    kept while it runs (``interrupted``) and what it says beside what is needed to end it.
    Returns ``(problem, log, {"written": n, "ended": n})``. Raises when the rows could not be taken back (connection
    lost): the record stays.
    """
    marker = f"{DEFAULT_REASON} {uuid.uuid4().hex[:12]}"
    options = {**options, "reason_for_update": marker}
    if end:
        options["import_mode"] = "import_all"
    problem, log, done, record = "Writing to the database failed", "", {}, None
    try:
        with connect() as conn:
            since = last_id(conn, schema)
        if folder:
            objectids, old = expect or ((), ())
            record = interrupted.Record(folder, {**about, "marker": marker, "since": since, "end": end, "time": time.time(),
                                                 "objectids": list(objectids), "old": list(old),
                                                 "ends": None if ends is None else list(ends)})
    except Exception as exc:   # before anything is written
        return problem, f"{type(exc).__name__}: {exc}", done
    try:
        try:
            ok = True
            if path:
                more = {"stdin": record.file} if record else {}
                ok, log = tool.import_citygml_to_db(path, **conn_kw, **options, on_output=on_output, cancelled=closing, **more)
            if ok:
                with connect() as conn:
                    done = swap_versions(conn, schema, marker, since, end, expect, ends=ends)
                problem = ""
        except DatabaseChanged:
            problem = "Somebody else changed these buildings in the database just now"
        except Exception as exc:
            log += f"\n{type(exc).__name__}: {exc}"
        if problem:
            with connect() as conn:
                # was it only the answer to the last commit that got lost?
                if done and not unfinished(conn, schema, marker, since) and not (
                        expect and replaced_rows(conn, schema, marker, (), *expect)):
                    problem = ""
                else:
                    discard_versions(conn, schema, marker, since, stopped=closing())
    except BaseException:
        if record:
            record.close()
        raise
    if record:
        record.remove()
    return problem, log, {} if problem else done


def last_id(conn, schema: str) -> int:
    """Every feature row written from now on has a higher id (so that a write finds its rows without a full scan)."""
    from .client import _psycopg
    _, sql = _psycopg()
    return conn.execute(sql.SQL("SELECT coalesce(max(id), 0) FROM {}").format(sql.Identifier(schema, "feature"))).fetchone()[0]


def _tables(schema: str):
    from .client import _psycopg
    _, sql = _psycopg()
    return sql, {"f": sql.Identifier(schema, "feature"), "c": sql.Identifier(schema, "objectclass")}


def unfinished(conn, schema: str, marker: str, since: int) -> List[Tuple[str, object, int]]:
    """``(objectid, creation date, feature id)`` of the buildings a write has written but not made the current ones yet."""
    sql, tables = _tables(schema)
    return conn.execute(sql.SQL(
        "SELECT f.objectid, f.creation_date, f.id FROM {f} f JOIN {c} c ON c.id = f.objectclass_id AND c.is_toplevel = 1 "
        "WHERE f.id > %s AND f.reason_for_update = %s AND f.termination_date IS NULL ORDER BY f.objectid").format(**tables), [since, marker]).fetchall()


def replaced_rows(conn, schema: str, marker: str, ids: Sequence[str], objectids: Sequence[str], old: Sequence[int],
                  lock: bool = False) -> List[Tuple[int, str]]:
    """``(feature id, objectid)`` of the current rows that ``ids``, written under ``marker``, replace, and of those of
    ``old`` that are no older version of ``objectids``: the deleted buildings."""
    sql, tables = _tables(schema)
    return conn.execute(sql.SQL(
        "SELECT f.id, f.objectid FROM {f} f JOIN {c} c ON c.id = f.objectclass_id AND c.is_toplevel = 1 "
        "WHERE (f.objectid = ANY(%s) OR (f.id = ANY(%s) AND NOT f.objectid = ANY(%s))) AND f.termination_date IS NULL "
        "AND f.reason_for_update IS DISTINCT FROM %s ORDER BY f.id" + (" FOR UPDATE OF f" if lock else "")).format(**tables),
        [list(ids), list(old), list(objectids), marker]).fetchall()


def swap_versions(conn, schema: str, marker: str, since: int, end: str,
                  expect: Optional[Tuple[Sequence[str], Sequence[int]]], part: bool = False,
                  ends: Optional[Iterable[int]] = None) -> Dict[str, int]:
    """End the old rows; those of ``marker`` are the only current ones then, and lose it. In the caller's transaction.
    ``part``: an interrupted write that did not get to all of ``expect``. Returns how many were written and ended."""
    sql, tables = _tables(schema)
    conn.read_only = False
    new = unfinished(conn, schema, marker, since)
    ids = sorted(r[0] for r in new)
    if expect is not None and not part and ids != sorted(expect[0]):
        raise RuntimeError(f"{len(new)} of {len(expect[0])} buildings were written")
    old = []
    if end:
        # locked, so that two writes of the same building cannot both end the old row
        old = [r[0] for r in replaced_rows(conn, schema, marker, ids, *(expect or ((), ())), lock=True)]
        if expect is not None and (set(old) - set(expect[1]) if part else old != sorted(expect[1])):
            raise DatabaseChanged()
        if expect is None and ends is not None and set(old) - set(ends):
            raise DatabaseChanged()
    if old and end == "delete":
        conn.execute("SELECT count(*) FROM citydb_pkg.delete_feature(%s::bigint[], %s::text)", [old, schema])
    elif old:
        # a commit writes "now" as the creation date: the old version ends when the new one starts
        started = min((r[1] for r in new if r[1]), default=None) if expect else None
        conn.execute("SELECT count(*) FROM citydb_pkg.terminate_feature(%s::bigint[], %s::text, "
                     "jsonb_strip_nulls(jsonb_build_object('termination_date', %s::timestamptz)))",
                     [old, schema, started])
    conn.execute(sql.SQL("UPDATE {f} SET reason_for_update = %s WHERE id > %s AND reason_for_update = %s").format(**tables),
                 [DEFAULT_REASON, since, marker])
    return {"written": len(new), "ended": len(old)}


def discard_versions(conn, schema: str, marker: str, since: int, stopped: bool = False) -> None:
    """``stopped``: citydb-tool was killed. What it had sent may still arrive: the lock waits for that."""
    sql, tables = _tables(schema)
    conn.read_only = False
    if stopped:
        conn.execute("SELECT set_config('lock_timeout', '20s', true)")
        conn.execute(sql.SQL("LOCK TABLE {f} IN SHARE ROW EXCLUSIVE MODE").format(**tables))
    ids = [r[0] for r in conn.execute(sql.SQL("SELECT id FROM {f} WHERE id > %s AND reason_for_update = %s").format(
        **tables), [since, marker]).fetchall()]
    if ids:
        conn.execute("SELECT count(*) FROM citydb_pkg.delete_feature(%s::bigint[], %s::text)", [ids, schema])


def failed_check(log: str, objectids: Sequence[str], what: str = "Checking the changes") -> str:
    """``what`` failed in citydb-tool; with the buildings, when there is one or its log names them."""
    named = list(objectids) if len(objectids) == 1 else [oid for oid in objectids if oid in log]
    where = "" if not named or len(named) > 3 else f" for {', '.join(named)}"
    return f"{what} failed{where}; nothing written. "


@dataclass
class ImportReport:
    """What a ``citydb import citygml`` log says."""

    duplicates: int = 0
    preview: bool = False
    skipped_file: bool = False
    counts: Dict[str, int] = field(default_factory=dict)
    problems: List[str] = field(default_factory=list)

    @property
    def imported(self) -> int:
        return sum(self.counts.values())

    def counts_text(self, limit: int = 4) -> str:
        items = sorted(self.counts.items(), key=lambda kv: (-kv[1], kv[0]))
        text = ", ".join(f"{k.split(':')[-1]} {v}" for k, v in items[:limit])
        if len(items) > limit:
            text += f", +{len(items) - limit} types"
        return text or "nothing"


def parse_import_log(text: str) -> ImportReport:
    rep = ImportReport()
    in_section = False
    for line in (text or "").splitlines():
        m = _DUPLICATES.search(line)
        if m:
            rep.duplicates += int(m.group(1))
            rep.preview = rep.preview or bool(m.group(2))
            continue
        if "preview mode" in line.lower():
            rep.preview = True
        if _SKIPPED_FILE.search(line):
            rep.skipped_file = True
            continue
        if _SECTION.search(line):
            in_section = True
            continue
        m = _COUNT.search(line) if in_section else None
        if m:
            rep.counts[m.group(1)] = rep.counts.get(m.group(1), 0) + int(m.group(2))
            continue
        m = _LEVEL.search(line)
        if m:
            text = m.group(2).strip()[:200]
            rep.problems.append("an error, see its log" if _JAVA.search(text) else text)
        in_section = False
    return rep


# --------------------------------------------------------------------------- plan / confirmation
def plan_problem(mode: str, expected_ids: Sequence[int], active: Sequence[CatalogRow],
                 report: ImportReport) -> Optional[str]:
    """Why a real run must not start after the preview, or None.

    ``expected_ids`` are the rows the user confirmed. The run is refused when
    the database no longer matches them (another client changed it) or when
    citydb-tool would replace a different number of rows than it found.
    """
    active_ids = sorted(r.id for r in active)
    if not active_ids:
        return "The building is no longer in the database (removed by someone else). Nothing written"
    if mode in CONFIRM_MODES:
        if not expected_ids:
            return "No confirmed rows: open the confirmation dialog (Update / Replace)"
        if sorted(set(int(i) for i in expected_ids)) != active_ids:
            return ("The building in the database is not the version you confirmed: somebody else changed it. Nothing "
                    f"written ({describe_rows(active)})")
        if report.duplicates != len(active_ids):
            return (f"The database would replace {report.duplicates} version{'s' if report.duplicates != 1 else ''} "
                    f"but holds {len(active_ids)}. Nothing written")
    if report.problems:
        return "The database reports: " + report.problems[0]
    return None


def describe_rows(rows: Sequence[CatalogRow]) -> str:
    """``LoD2, row 175`` per version, for the end of a sentence."""
    return "; ".join(f"{_lod_text(r)}, row {r.id}" for r in sorted(rows, key=lambda r: r.id))


def confirm_lines(mode: str, name: str, versions: int, where: str) -> List[str]:
    """Text of the confirmation dialog (no password: ``where`` is user@host:port/db/schema)."""
    lines = [f"This will replace {name} in {where}."]
    what = "The current version" if versions < 2 else f"All {versions} current versions"
    lines.append(f"{what} will be {'kept as history' if mode == 'TERMINATE' else 'deleted'}; "
                 "the building in Blender becomes the new one.")
    return lines


def new_active_row(before_ids: Iterable[int], after: Sequence[CatalogRow]) -> Optional[CatalogRow]:
    """The row the update inserted: active now, not active before (newest wins)."""
    before = set(int(i) for i in before_ids)
    fresh = [r for r in after if r.id not in before]
    return max(fresh, key=lambda r: r.id) if fresh else None


# --------------------------------------------------------------------------- eligibility
def eligibility(props: Mapping[str, object], scene_key: str) -> Tuple[bool, str]:
    """``(ok, reason)`` for the update button of a root object's custom properties."""
    if props.get("cgml3_source_kind") != "citydb":
        return False, "Not loaded from 3DCityDB (load it in Open > Database)"
    fid = props.get("cgml3_db_feature_id")
    if fid in (None, ""):
        return False, "No 3DCityDB feature id on this object"
    try:
        validate_objectid(str(props.get("cgml3_objectid") or ""))
    except InvalidId:
        return False, "No objectid on this object"
    if scene_key and props.get("cgml3_source_path") != scene_key:
        return False, "Loaded from another 3DCityDB city model than the one picked in this scene"
    return True, ""


# --------------------------------------------------------------------------- export check
_GML_ID = "{http://www.opengis.net/gml/3.2}id"
_GML_ID_31 = "{http://www.opengis.net/gml}id"


def inspect_export(path: str) -> Tuple[List[str], List[str]]:
    """``(gml:ids of the top-level members, internal generic attribute names)`` of an export."""
    members: List[str] = []
    internal: List[str] = []
    depth = 0
    member_depth = -1
    name_next = False
    for event, el in ET.iterparse(path, events=("start", "end")):
        local = el.tag.rsplit("}", 1)[-1]
        if event == "start":
            depth += 1
            if local in ("cityObjectMember", "featureMember") and member_depth < 0:
                member_depth = depth
            elif member_depth > 0 and depth == member_depth + 1:
                members.append(el.get(_GML_ID) or el.get(_GML_ID_31) or "")
            name_next = local == "name" and el.tag.startswith("{http://www.opengis.net/citygml/generics")
            continue
        if name_next and (el.text or "").strip().startswith(INTERNAL_PREFIX):
            internal.append(el.text.strip())
        name_next = False
        if depth == member_depth:
            member_depth = -1
        depth -= 1
        if depth > 2:
            continue
        el.clear()
    return members, sorted(set(internal))


def export_problem(path: str, objectid: str) -> Optional[str]:
    """Why the temporary export cannot be written back, or None."""
    try:
        members, internal = inspect_export(path)
    except (OSError, ET.ParseError) as exc:
        return f"The exported file could not be read: {exc}"
    if len(members) != 1:
        return f"The export holds {len(members)} top-level features instead of 1"
    if members[0] != objectid:
        return f"The exported gml:id {members[0]!r} differs from the objectid {objectid!r}"
    if internal:
        return "The export carries add-on properties as generic attributes: " + ", ".join(internal[:5])
    return None
