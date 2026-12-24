# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Author: Virtual City Systems
# Year: 2026
# ops/citydb_cli.py
# citydb-tool wrapper (3DCityDB v5)
# - Abdeckung: --citygml-version, --config-file, --filter (CQL2), --filter-crs, --sql-filter,
#              --type-name, --lod, --lod-mode, --lod-search-depth, --sort-by, --limit, --start-index,
#              --crs, --crs-name, --transform, --no-appearances, --appearance-theme,
#              Zeitfilter (--validity, --validity-at, --validity-between, --validity-reference, --lenient-validity),
#              Ausgabeoptionen (--no-pretty-print, --xsl-transform),
#              Tiling, Threads
# - Docker: Host-Verzeichnis → /data
# Belegt durch 3DCityDB v5 Doku: Export-Optionen inkl. --sql-filter, CQL2, Pretty-Print/XSLT, Docker /data. :contentReference[oaicite:0]{index=0}

import glob
import os
import platform
import shlex
import shutil
import subprocess
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

from ..citydb.connection import CITYDB_ENV_NAMES, CityDBTarget, ServerProfile, parse_port
from ..citydb.credentials import redact
from ..common.os_utils import _is_windows, _is_linux, _is_macos, _os_label

# Entry point of the citydb-tool distribution (what citydb / citydb.bat start).
_CITYDB_MAIN_MODULE = "org.citydb.cli/org.citydb.cli.Launcher"
# Characters cmd.exe interprets even inside quotes; a .bat cannot take them safely.
_CMD_METACHARACTERS = set('&|<>^%!"\r\n')
# Running citydb-tool processes that Esc may stop. A write to the database is not in here: it is never cut half way.
_cancellable: set = set()


def stop_running() -> None:
    """Quit / Reload: stop what Esc would stop, instead of leaving it running without Blender."""
    for proc in list(_cancellable):
        proc.kill()


def _quote_cql_literal(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _build_objectid_cql2_filter(feature_ids: Optional[List[str]]) -> Optional[str]:
    ids = [str(item).strip() for item in (feature_ids or []) if str(item).strip()]
    if not ids:
        return None

    return f"objectId IN ({','.join(_quote_cql_literal(item) for item in ids)})"

class CityDBTool:
    """
    prefs:
      - use_docker: bool
      - docker_image: str
      - citydb_exe: str
    """

    def __init__(self, prefs):
        self.prefs = prefs

    def _addon_root(self) -> str:
        return os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))

    def _resolve_executable(self, exe: str) -> str:
        exe = (exe or "").strip()
        if not exe or os.path.isabs(exe):
            return exe

        has_path_part = (
            exe.startswith(".")
            or os.path.sep in exe
            or (os.path.altsep and os.path.altsep in exe)
        )
        addon_candidate = os.path.abspath(os.path.join(self._addon_root(), exe))

        if has_path_part or os.path.exists(addon_candidate):
            return addon_candidate

        return exe

    # ---------------- intern ----------------
    def log_debug(self, msg: str):
        """Silent by default (was debug print)."""
        return

    def log_info(self, msg: str):
        """Log info message to Blender's info area"""
        print(f"CityGML INFO: {msg}")

    def log_warning(self, msg: str):
        """Log warning message to Blender's info area"""
        print(f"CityGML WARNING: {msg}")

    def log_error(self, msg: str):
        """Log error message to Blender's info area"""
        print(f"CityGML ERROR: {msg}")

    def backend_label(self) -> str:
        return "3DCityDB v5 (citydb-tool)"

    def _run(
        self,
        args: List[str],
        cwd: Optional[str]=None,
        timeout: Optional[int]=None,
        env: Optional[Dict[str, str]]=None,
        on_output: Optional[Callable[[str], None]]=None,
        cancelled: Optional[Callable[[], bool]]=None,
    ) -> Tuple[bool, str]:
        """Run citydb-tool without a shell.

        ``env`` carries the CITYDB_* connection variables for this one child
        process. Command and output are redacted before they reach any log.
        With ``on_output`` every (redacted) output line is handed over as it
        arrives and ``cancelled()`` stops the process (T09 background jobs).
        """
        secrets = [env.get("CITYDB_PASSWORD")] if env else []
        self.log_info(f"Backend: {self.backend_label()}")
        self.log_info(f"OS: {_os_label()}")
        self.log_debug(f"Running command: {redact(' '.join(args), secrets)}")

        if _is_windows() and args and os.path.splitext(args[0])[1].lower() in ('.bat', '.cmd'):
            # A custom launcher script: cmd.exe re-parses its arguments, so refuse what it would interpret.
            unsafe = [a for a in args[1:] if _CMD_METACHARACTERS & set(a)]
            if unsafe:
                return False, (
                    "Refusing to pass arguments with cmd.exe special characters (& | < > ^ % ! \") "
                    "to a .bat launcher. Point the add-on preference 'citydb executable' to the "
                    "bundled citydb-tool so it is started through Java directly."
                )

        child_env = None
        if env:
            child_env = {k: v for k, v in os.environ.items() if k not in CITYDB_ENV_NAMES}
            child_env.update({k: v for k, v in env.items() if v is not None})
        if on_output is not None:
            try:
                return self._run_streaming(args, cwd, child_env, timeout, secrets, on_output, cancelled)
            except FileNotFoundError as e:
                return False, f"citydb-tool not found: {e}"
            except Exception as e:
                return False, redact(f"Exec-Error: {e}", secrets)
        try:
            cp = subprocess.run(
                args,
                cwd=cwd,
                env=child_env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout if timeout and timeout > 0 else None,
                shell=False,
            )
            return (cp.returncode == 0), redact(cp.stdout or "", secrets)
        except subprocess.TimeoutExpired as e:
            return False, redact(f"Timeout: {e}", secrets)
        except FileNotFoundError as e:
            hint = ""
            if _is_windows():
                hint = (" Hinweis (Windows): Stellen Sie sicher, dass der Pfad zu citydb.bat "
                        "in den Add-on-Einstellungen korrekt gesetzt ist.")
            else:
                hint = (" Hinweis (Linux/macOS): Stellen Sie sicher, dass 'citydb' im PATH liegt "
                        "oder der vollständige Pfad in den Add-on-Einstellungen angegeben ist. "
                        "Prüfen Sie auch die Ausführungsrechte (chmod +x).")
            return False, f"Datei nicht gefunden: {e}.{hint}"
        except PermissionError as e:
            hint = ""
            if not _is_windows():
                hint = " Tipp: chmod +x auf das citydb-Skript ausführen."
            return False, f"Berechtigung verweigert: {e}.{hint}"
        except Exception as e:
            return False, redact(f"Exec-Error: {e}", secrets)

    @staticmethod
    def _run_streaming(args, cwd, child_env, timeout, secrets, on_output, cancelled) -> Tuple[bool, str]:
        """``_run`` with line-by-line output and cancellation (worker threads only)."""
        proc = subprocess.Popen(
            args, cwd=cwd, env=child_env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            shell=False, bufsize=1, encoding="utf-8", errors="replace",
        )
        if cancelled is not None:
            _cancellable.add(proc)
        lines: List[str] = []

        def _read():
            for line in proc.stdout:
                line = redact(line.rstrip("\r\n"), secrets)
                lines.append(line)
                try:
                    on_output(line)
                except Exception:
                    pass

        reader = threading.Thread(target=_read, name="citydb-tool-output", daemon=True)
        reader.start()
        t0 = time.monotonic()
        stopped = ""
        while proc.poll() is None:
            if cancelled is not None and cancelled():
                stopped = "Cancelled"
            elif timeout and timeout > 0 and time.monotonic() - t0 > timeout:
                stopped = f"Timeout after {timeout} s"
            if stopped:
                proc.kill()
                break
            time.sleep(0.05)
        proc.wait()
        _cancellable.discard(proc)
        reader.join(timeout=5)
        if stopped:
            lines.append(stopped)
            return False, "\n".join(lines)
        return proc.returncode == 0, "\n".join(lines)

    @staticmethod
    def _bundled_lib_dir(exe: str) -> Optional[str]:
        """``lib`` folder when ``exe`` is the launcher of a citydb-tool distribution."""
        if not exe or os.path.basename(exe).lower() not in ("citydb", "citydb.bat"):
            return None
        lib = os.path.join(os.path.dirname(os.path.abspath(exe)), "lib")
        if glob.glob(os.path.join(lib, "citydb-cli-*.jar")):
            return lib
        return None

    @staticmethod
    def _java_executable() -> Optional[str]:
        """java from JAVA_HOME, else from PATH (same lookup as the citydb launcher)."""
        java_home = os.environ.get("JAVA_HOME", "").strip().strip('"')
        name = "java.exe" if _is_windows() else "java"
        if java_home:
            candidate = os.path.join(java_home, "bin", name)
            if os.path.isfile(candidate):
                return candidate
        return shutil.which("java")

    def _base_native(self) -> List[str]:
        """Erstellt den Basis-Befehl für die native Ausführung.

        The bundled citydb-tool is started through Java directly (exactly what
        citydb / citydb.bat do), so no shell ever parses filter values.
        A custom executable is run as configured.
        """
        exe = self._resolve_executable(getattr(self.prefs, "citydb_exe", ""))
        lib = self._bundled_lib_dir(exe)
        if lib:
            java = self._java_executable()
            if java:
                opts = []
                for var in ("JAVA_OPTS", "CITYDB_OPTS"):
                    opts += shlex.split(os.environ.get(var, ""), posix=not _is_windows())
                return [java, *opts, "--module-path", lib, "--module", _CITYDB_MAIN_MODULE]
            self.log_warning("Java not found (JAVA_HOME / PATH) - falling back to the citydb launcher script")
        if exe:
            # Benutzer hat einen Pfad konfiguriert
            if not _is_windows() and not os.access(exe, os.X_OK) and os.path.isfile(exe):
                self.log_warning(f"citydb-Skript ist nicht ausführbar: {exe} – Versuche trotzdem...")
            return [exe]
        # Fallback-Defaults pro Betriebssystem
        if _is_windows():
            return ["citydb.bat"]
        else:
            # Linux/macOS: 'citydb' muss im PATH liegen oder als vollständiger Pfad angegeben werden
            return ["citydb"]

    def _base_docker(self, mount_dir: str) -> List[str]:
        image = (self.prefs.docker_image or "").strip() or "ghcr.io/3dcitydb/citydb-tool:latest"
        # `-e NAME` without a value: Docker copies the value from its own environment,
        # so the password never appears on the docker command line either.
        env_flags = [flag for name in CITYDB_ENV_NAMES for flag in ("-e", name)]
        return ["docker", "run", "--rm", *env_flags, "-v", f"{mount_dir}:/data", image]

    def _conn(
        self,
        host: str,
        port: str,
        db: str,
        user: str,
        password: Optional[str],
        db_schema: Optional[str]=None,
        sslmode: Optional[str]=None,
    ) -> Tuple[List[str], Dict[str, str]]:
        """Connection as (secret-free arguments, environment for the child process)."""
        target = CityDBTarget(
            ServerProfile(host=host, port=parse_port(port), user=user, sslmode=sslmode or "prefer"),
            database=db,
            schema=db_schema or "citydb",
        )
        return target.citydb_tool_args(), target.citydb_tool_env(password)

    # ---------------- öffentlich ----------------

    def version(self) -> Tuple[bool, str]:
        base = self._base_native() if not self.prefs.use_docker else self._base_docker(os.getcwd())
        return self._run(base + ["--version"])

    def export_citygml_to_file(
        self,
        infile: str,
        outfile: str,
        *,
        extra_args: Optional[List[str]] = None
    ) -> Tuple[bool, str]:
        """
        Export CityGML mit Filteroptionen in eine neue Datei.
        """
        base = self._base_native() if not self.prefs.use_docker else self._base_docker(os.path.dirname(infile))
        cmd = base + ["export", "citygml", "-i", infile, "-o", outfile]
        
        if extra_args:
            cmd.extend(extra_args)
            
        print("Running citydb-tool command:", " ".join(cmd))
        return self._run(cmd)

    def import_citygml_to_db(
        self,
        infile: str,
        *,
        host: str, port: str, db: str, user: str, password: str,
        db_schema: Optional[str]=None,
        config_file: Optional[str]=None,
        # Import-Optionen
        import_mode: Optional[str]=None,         # import_all|skip|delete|terminate
        threads: Optional[int]=None,
        compute_extent: bool=False,
        transform: Optional[str]=None,            # "swap-xy" oder "m0,...,m11"
        preview: bool=False,                      # dry run: nothing is written (T10)
        # Metadata
        creation_date: Optional[str]=None,        # "now" or ISO date/time
        updating_person: Optional[str]=None,
        reason_for_update: Optional[str]=None,
        lineage: Optional[str]=None,
        # Filter
        type_names: Optional[List[str]]=None,     # ["bldg:Building","brid:Bridge"]
        feature_ids: Optional[List[str]]=None,    # GML-IDs: ["ID_001","ID_002"]
        bbox: Optional[str]=None,                 # "xmin,ymin,xmax,ymax[,srid]"
        bbox_mode: Optional[str]=None,            # intersects|contains|on_tile
        limit: Optional[int]=None,
        start_index: Optional[int]=None,
        # Appearance
        no_appearances: bool=False,
        appearance_themes: Optional[List[str]]=None,
        # CityGML-spezifisch
        xsl_transform: Optional[str]=None,
        import_xal_source: bool=False,
        # Upgrade 2.0/1.0
        use_lod4_as_lod3: bool=False,
        map_lod0_roof_edge: bool=False,
        map_lod1_surface: bool=False,
        # Logging
        log_level: Optional[str]=None,
        log_file: Optional[str]=None,
        sslmode: Optional[str]=None,
        on_output: Optional[Callable[[str], None]]=None,
        cancelled: Optional[Callable[[], bool]]=None,
    ) -> Tuple[bool, str]:
        """
        citydb import citygml [OPTIONS] <file>
        Unterstützt: Filter (--type-name, --id, --bbox, --limit, --start-index),
                     Appearance (--no-appearances, --appearance-theme),
                     Import-Optionen (--import-mode, --threads, --compute-extent, --transform),
                     CityGML-Optionen (--xsl-transform, --import-xal-source),
                     Upgrade-Optionen (--use-lod4-as-lod3, --map-lod0-roof-edge, --map-lod1-surface)
        """
        in_abs = os.path.abspath(infile)
        in_dir = os.path.dirname(in_abs)
        in_name = os.path.basename(in_abs)

        if self.prefs.use_docker:
            base = self._base_docker(in_dir)
            in_arg = f"/data/{in_name}"
        else:
            base = self._base_native()
            in_arg = in_abs

        cmd = ["import", "citygml", in_arg]

        if config_file:
            cf_abs = os.path.abspath(config_file)
            if self.prefs.use_docker:
                if os.path.dirname(cf_abs) != in_dir:
                    return False, "Config-Datei muss im selben gemounteten Ordner wie die Eingabedatei liegen."
                cmd += ["--config-file", f"/data/{os.path.basename(cf_abs)}"]
            else:
                cmd += ["--config-file", cf_abs]

        # Import-Optionen
        if import_mode:
            cmd += ["--import-mode", import_mode]
        if threads and threads > 0:
            cmd += ["--threads", str(threads)]
        if compute_extent:
            cmd += ["--compute-extent"]
        if transform:
            cmd += ["--transform", transform]
        if preview:
            cmd += ["--preview"]

        # Metadata
        if creation_date:
            cmd += ["--creation-date", creation_date]
        if updating_person:
            cmd += ["--updating-person", updating_person]
        if reason_for_update:
            cmd += ["--reason-for-update", reason_for_update]
        if lineage:
            cmd += ["--lineage", lineage]

        # Filter
        if type_names:
            cmd += ["--type-name", ",".join(type_names)]
        if feature_ids:
            cmd += ["--id", ",".join(feature_ids)]
        if bbox:
            cmd += ["--bbox", bbox]
        if bbox_mode:
            cmd += ["--bbox-mode", bbox_mode]
        if limit and limit > 0:
            cmd += ["--limit", str(limit)]
        if start_index and start_index > 0:
            cmd += ["--start-index", str(start_index)]

        # Appearance
        if no_appearances:
            cmd += ["--no-appearances"]
        if appearance_themes:
            cmd += ["--appearance-theme", ",".join(appearance_themes)]

        # CityGML-spezifisch
        if xsl_transform:
            xs_abs = os.path.abspath(xsl_transform)
            if self.prefs.use_docker:
                if os.path.dirname(xs_abs) != in_dir:
                    return False, "The XSL stylesheet must be located in the same mounted folder as the input file."
                cmd += ["--xsl-transform", f"/data/{os.path.basename(xs_abs)}"]
            else:
                cmd += ["--xsl-transform", xs_abs]
        if import_xal_source:
            cmd += ["--import-xal-source"]

        # Upgrade-Options (CityGML 2.0/1.0)
        if use_lod4_as_lod3:
            cmd += ["--use-lod4-as-lod3"]
        if map_lod0_roof_edge:
            cmd += ["--map-lod0-roof-edge"]
        if map_lod1_surface:
            cmd += ["--map-lod1-surface"]

        # Logging
        if log_level:
            cmd += ["--log-level", log_level]
        if log_file:
            cmd += ["--log-file", log_file]

        conn_args, env = self._conn(host, port, db, user, password, db_schema=db_schema, sslmode=sslmode)
        stream = {"on_output": on_output, "cancelled": cancelled} if on_output is not None else {}
        return self._run(base + cmd + conn_args, cwd=in_dir, env=env, **stream)

    def delete_features_from_db(
        self,
        *,
        host: str,
        port: str,
        db: str,
        user: str,
        password: str,
        db_schema: Optional[str] = None,
        delete_mode: str = "delete",
        type_names: Optional[List[str]] = None,
        feature_ids: Optional[List[str]] = None,
        cql2_filter: Optional[str] = None,
        sql_filter: Optional[str] = None,
        limit: Optional[int] = None,
        start_index: Optional[int] = None,
        log_level: Optional[str] = None,
        log_file: Optional[str] = None,
        preview: bool = False,
        sslmode: Optional[str] = None,
        # progress only: a delete is not cancelled half way (the upload after it would be missing)
        on_output: Optional[Callable[[str], None]] = None,
    ) -> Tuple[bool, str]:
        # Windows command-line length limit (32767 chars for CreateProcess, ~8191 via a .bat).
        # Split large ID lists into batches to avoid WinError 206.
        _MAX_IDS_PER_BATCH = 200

        ids = [str(item).strip() for item in (feature_ids or []) if str(item).strip()]
        if len(ids) > _MAX_IDS_PER_BATCH and not cql2_filter:
            all_logs: list[str] = []
            for batch_start in range(0, len(ids), _MAX_IDS_PER_BATCH):
                batch = ids[batch_start:batch_start + _MAX_IDS_PER_BATCH]
                batch_num = batch_start // _MAX_IDS_PER_BATCH + 1
                total_batches = (len(ids) + _MAX_IDS_PER_BATCH - 1) // _MAX_IDS_PER_BATCH
                self.log_info(f"Delete batch {batch_num}/{total_batches} ({len(batch)} IDs)")
                ok, log = self.delete_features_from_db(
                    host=host, port=port, db=db, user=user, password=password,
                    db_schema=db_schema, delete_mode=delete_mode,
                    type_names=type_names, feature_ids=batch,
                    sql_filter=sql_filter, limit=limit, start_index=start_index,
                    log_level=log_level, log_file=log_file, preview=preview,
                    sslmode=sslmode, on_output=on_output,
                )
                all_logs.append(log)
                if not ok:
                    return False, "\n".join(all_logs)
            return True, "\n".join(all_logs)

        base = self._base_native() if not self.prefs.use_docker else self._base_docker(os.getcwd())
        cmd = ["delete"]

        if delete_mode:
            cmd += ["--delete-mode", delete_mode]
        if preview:
            cmd += ["--preview"]
        if type_names:
            cmd += ["--type-name", ",".join(type_names)]

        combined_filter = cql2_filter
        objectid_filter = _build_objectid_cql2_filter(ids if ids else None)
        if objectid_filter:
            if combined_filter:
                combined_filter = f"({combined_filter}) AND ({objectid_filter})"
            else:
                combined_filter = objectid_filter
        if combined_filter:
            cmd += ["--filter", combined_filter]
        if sql_filter:
            cmd += ["--sql-filter", sql_filter]
        if limit and limit > 0:
            cmd += ["--limit", str(limit)]
        if start_index and start_index > 0:
            cmd += ["--start-index", str(start_index)]
        if log_level:
            cmd += ["--log-level", log_level]
        if log_file:
            cmd += ["--log-file", log_file]

        conn_args, env = self._conn(host, port, db, user, password, db_schema=db_schema, sslmode=sslmode)
        stream = {"on_output": on_output} if on_output is not None else {}
        return self._run(base + cmd + conn_args, env=env, **stream)

    def export_db_to_citygml(
        self,
        output: str,
        *,
        host: str, port: str, db: str, user: str, password: str,
        db_schema: Optional[str]=None,
        # Version
        citygml_version: str = "3.0",
        # Config
        config_file: Optional[str]=None,
        # General export
        crs: Optional[str]=None,
        crs_name: Optional[str]=None,
        transform: Optional[str]=None,  # "swap-xy" oder "m0,...,m11"
        threads: Optional[int]=None,
        # Query & filter
        cql2_filter: Optional[str]=None,
        filter_crs: Optional[str]=None,
        sql_filter: Optional[str]=None,
        feature_ids: Optional[List[str]]=None,
        type_names: Optional[List[str]]=None,   # ["bldg:Building","brid:Bridge"]
        lod: Optional[List[str]]=None,          # ["1","2","3"]
        lod_mode: Optional[str]=None,           # or|and|minimum|maximum
        lod_search_depth: Optional[str]=None,   # "0..n"|"all"
        sort_by: Optional[List[str]]=None,
        limit: Optional[int]=None,
        start_index: Optional[int]=None,
        # Temporal validity
        validity: Optional[str]=None,           # latest|at|between|terminated|terminated_at|all
        validity_at: Optional[str]=None,        # "YYYY-MM-DD" oder ISO timestamp
        validity_between: Optional[str]=None,   # "startISO,endISO"
        validity_reference: Optional[str]=None, # "transaction"|"validity"
        lenient_validity: bool=False,
        # Appearance
        no_appearances: bool=False,
        appearance_themes: Optional[List[str]]=None,
        # Output formatting
        no_pretty_print: bool=False,
        xsl_transform: Optional[str]=None,
        log_level: Optional[str]=None, 
        log_file: Optional[str]=None,
        # Tiling
        tile_matrix: Optional[str]=None,        # "cols,rows"
        tile_dimension: Optional[str]=None,     # "width[unit],height[unit]"
        tile_extent: Optional[str]=None,        # "xmin,ymin,xmax,ymax[,srid]"
        tile_origin: Optional[str]=None,        # "top_left"|"bottom_left"
        sslmode: Optional[str]=None,
        on_output: Optional[Callable[[str], None]]=None,
        cancelled: Optional[Callable[[], bool]]=None,
    ) -> Tuple[bool, str]:
        """
        citydb export citygml -o <output> --citygml-version <ver> [OPTIONS]
        Relevant flags see documentation: Filter including --sql-filter, CQL2; Pretty-Print/XSLT; Temporal filter (configuration and CLI). :contentReference[oaicite:1]{index=1}
        """

        out_abs = os.path.abspath(output)
        out_dir = os.path.dirname(out_abs) or os.getcwd()
        out_name = os.path.basename(out_abs)

        if self.prefs.use_docker:
            base = self._base_docker(out_dir)
            out_arg = f"/data/{out_name}"
        else:
            base = self._base_native()
            out_arg = out_abs

        cmd = ["export", "citygml", "-o", out_arg, "--citygml-version", citygml_version]

        # general
        if threads and threads > 0:
            cmd += ["--threads", str(threads)]
        if crs:
            cmd += ["--crs", crs]
        if crs_name:
            cmd += ["--crs-name", crs_name]
        if transform:
            cmd += ["--transform", transform]

        # config
        if config_file:
            cf_abs = os.path.abspath(config_file)
            if self.prefs.use_docker:
                if os.path.dirname(cf_abs) != out_dir:
                    return False, "The configuration file must be located in the same mounted folder as the output file."
                cmd += ["--config-file", f"/data/{os.path.basename(cf_abs)}"]
            else:
                cmd += ["--config-file", cf_abs]

        # filter
        if type_names:
            cmd += ["--type-name", ",".join(type_names)]
        combined_filter = cql2_filter.strip() if cql2_filter else None
        objectid_filter = _build_objectid_cql2_filter(feature_ids)
        if objectid_filter:
            if combined_filter:
                combined_filter = f"({combined_filter}) AND ({objectid_filter})"
            else:
                combined_filter = objectid_filter
        if combined_filter:
            cmd += ["--filter", combined_filter]
        if filter_crs:
            cmd += ["--filter-crs", filter_crs]
        if sql_filter:
            cmd += ["--sql-filter", sql_filter]
        if lod:
            cmd += ["--lod", ",".join(lod)]
        if lod_mode:
            cmd += ["--lod-mode", lod_mode]
        if lod_search_depth:
            cmd += ["--lod-search-depth", lod_search_depth]
        if sort_by:
            cmd += ["--sort-by", ",".join(sort_by)]
        if limit and limit > 0:
            cmd += ["--limit", str(limit)]
        if start_index and start_index > 0:
            cmd += ["--start-index", str(start_index)]

        # temporal validity
        if validity:
            cmd += ["--validity", validity]
        if validity_at:
            cmd += ["--validity-at", validity_at]
        if validity_between:
            cmd += ["--validity-between", validity_between]
        if validity_reference:
            cmd += ["--validity-reference", validity_reference]
        if lenient_validity:
            cmd += ["--lenient-validity"]

        # appearance
        if no_appearances:
            cmd += ["--no-appearances"]
        if appearance_themes:
            cmd += ["--appearance-theme", ",".join(appearance_themes)]

        # output formatting
        if no_pretty_print:
            cmd += ["--no-pretty-print"]
        if xsl_transform:
            xs_abs = os.path.abspath(xsl_transform)
            if self.prefs.use_docker:
                if os.path.dirname(xs_abs) != out_dir:
                    return False, "XSL-Stylesheet must be located in the same mounted folder as the output file."
                cmd += ["--xsl-transform", f"/data/{os.path.basename(xs_abs)}"]
            else:
                cmd += ["--xsl-transform", xs_abs]

        # tiling
        if tile_matrix:
            cmd += ["--tile-matrix", tile_matrix]
        if tile_dimension:
            cmd += ["--tile-dimension", tile_dimension]
        if tile_extent:
            cmd += ["--tile-extent", tile_extent]
        if tile_origin:
            cmd += ["--tile-origin", tile_origin]

        if log_level:
            cmd += ["--log-level", log_level]
        if log_file:
            cmd += ["--log-file", log_file]
        conn_args, env = self._conn(host, port, db, user, password, db_schema=db_schema, sslmode=sslmode)
        stream = {"on_output": on_output, "cancelled": cancelled} if on_output is not None else {}
        return self._run(base + cmd + conn_args, cwd=out_dir, env=env, **stream)
