"""DuckDB engine wrapper.

Design goals:
* Full SQL via DuckDB; streaming/vectorized reads; never load multi-GB into Python memory.
* Read-only by default: user SQL is validated to be SELECT-only; sources are read-only files.
* Query cancellation (``interrupt``) + configurable execution limits (timeout, memory, threads, max rows).
* Predicate/projection pushdown is left to DuckDB on top of read_json/read_parquet.
* Audit log emitted by callers; engine emits timing.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Self

import duckdb

from ..config import EngineConfig, JsonConfig
from ..exceptions import (
    EngineError,
    JsonParseError,
    QueryCancelledError,
    QueryTimeoutError,
    RakeDBError,
    ReadOnlyViolationError,
    SourceError,
    SourceNotFoundError,
)
from .jsonio import JsonFormat, JsonMode
from .jsonmap import DEFAULT_TOTAL_BUDGET as _JSON_MAP_TOTAL_BUDGET
from .jsonmap import KEY_COLUMN as _JSON_MAP_KEY
from .jsonmap import MAX_FILE_BYTES as _JSON_MAP_MAX_FILE_BYTES
from .jsonmap import MAX_RECORD_BYTES as _JSON_MAP_MAX_RECORD_BYTES
from .jsonmap import MIN_KEYS as _JSON_MAP_MIN_KEYS
from .jsonmap import SCALAR_COLUMN as _JSON_MAP_SCALAR
from .jsonmap import JsonMapMalformed as _JsonMapMalformed
from .jsonmap import JsonMapTooLarge as _JsonMapTooLarge
from .jsonmap import TypeSpec
from .jsonmap import infer_type as _infer_json_type
from .jsonmap import iter_json_map as _iter_json_map
from .jsonmap import merge_columns as _merge_json_columns
from .jsonmap import merge_types as _merge_json_types
from .jsonmap import top_level_shape_stream as _json_top_level_shape_stream
from .jsonmap import type_from_json as _json_type_from_json
from .jsonmap import type_to_json as _json_type_to_json
from .jsonmap import type_to_sql as _json_type_to_sql
from .macros import register_engine_macros
from .schema import SourceSchema, describe_source

# Statement types allowed in read-only mode. Built defensively across DuckDB versions.
_READONLY_NAMES = ("SELECT", "EXPLAIN", "PRAGMA", "RELATION", "LOGICAL_PLAN", "VALUES", "SHOW", "DESCRIBE")
_READONLY_STATEMENT_TYPES = {
    getattr(duckdb.StatementType, n) for n in _READONLY_NAMES if hasattr(duckdb.StatementType, n)
}

# Bump when the flattening layout or schema rules change; cached conversions
# from older versions are ignored and rebuilt.
_JSON_MAP_CACHE_VERSION = "v4"
_JSON_MAP_STORE_BUDGET = _JSON_MAP_TOTAL_BUDGET

# PRAGMA is not purely informational: some pragmas can change DuckDB settings that
# write files (profiling output, temp directory, logging, checkpointing). Allow only
# read-style pragmas; reject assignments and known mutating/file-writing names.
_BLOCKED_PRAGMAS = {
    "profiling_output", "enable_profiling", "profiling_mode", "log_query_path",
    "enable_logging", "temp_directory", "export_database", "import_database",
    "force_checkpoint", "checkpoint", "attach", "detach", "install", "load",
    "memory_limit", "threads", "max_memory", "worker_threads",
}


def _pragma_is_safe(statement: str) -> bool:
    body = re.sub(r"^\s*pragma\s+", "", statement, flags=re.IGNORECASE).strip().rstrip(";").strip()
    name = re.split(r"[\s(=]", body, maxsplit=1)[0].strip('"`').lower()
    if name in _BLOCKED_PRAGMAS:
        return False
    # Reject setting forms such as PRAGMA threads=4 or PRAGMA temp_directory='/x'.
    return not re.search(r"(?<![<>!])=(?!=)", body)


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list[Any]]
    duration_seconds: float
    row_count: int
    truncated: bool = False
    statement_type: str = "SELECT"
    sql: str = ""
    column_types: list[str] = field(default_factory=list)


@dataclass
class StreamBatch:
    columns: list[str]
    rows: list[list[Any]]


@dataclass
class PerFileQueryResult:
    """Result of running one SQL statement once per source file."""
    columns: list[str]
    rows: list[list[Any]]
    files_total: int
    files_ok: int
    files_failed: int
    errors: list[dict[str, str]]
    duration_seconds: float
    truncated: bool = False


@dataclass
class JsonRelationOptions:
    format: JsonFormat = JsonFormat.AUTO
    mode: JsonMode = JsonMode.PERMISSIVE
    union_by_name: bool = True
    null_padding: bool = True
    filename: bool = False
    hive_partitioning: bool = False
    sample_size: int | None = None
    maximum_object_size_bytes: int | None = None
    case_insensitive_keys: bool = True
    extra_sources: list[str] = field(default_factory=list)


def _sql_str(value: str) -> str:
    """Quote a string literal for SQL."""
    return "'" + value.replace("'", "''") + "'"


def _sql_literal(value: Any) -> str:
    """Render a *literal* for a variable value. Never returns raw user SQL."""
    if value is None:
        return "NULL"
    text = str(value).strip()
    if re.fullmatch(r"-?\d+", text):
        return text
    if re.fullmatch(r"-?\d+\.\d+([eE][+-]?\d+)?", text):
        return text
    if text.lower() in {"true", "false"}:
        return text.lower()
    if text.lower() == "null":
        return "NULL"
    return _sql_str(str(value))


def _sql_path_list(sources: Sequence[str]) -> str:
    if len(sources) == 1:
        return _sql_str(sources[0])
    inner = ", ".join(_sql_str(s) for s in sources)
    return f"[{inner}]"


# Above this many files DuckDB's union_by_name binding can exhaust the memory
# limit for wide records (many columns per row).
_CSV_UNION_MAX_FILES = 32
# For large groups, infer the CSV schema once from a few files and then read
# every file with explicit columns. Auto-detection opens and samples each file,
# which costs ~0.1 s per file on wide dumps and dominates many-file scans.
_CSV_EXPLICIT_MIN_FILES = 32
_CSV_SCHEMA_SAMPLE_FILES = 3


def _csv_variant(name: str) -> str:
    """Coarse filename variant used to group CSV files (e.g. ``-2026-12-05_v2``)."""
    n = name.lower()
    for comp in (".gz", ".zst", ".bz2", ".xz"):
        if n.endswith(comp):
            n = n[:-len(comp)]
            break
    for marker in (".csv", ".tsv"):
        pos = n.rfind(marker)
        if pos >= 0:
            return marker + n[pos + len(marker):]
    return n


def _group_csv_sources(sources: Sequence[str]) -> list[list[str]]:
    """Group CSV files by record variant, preserving first-seen order."""
    groups: dict[str, list[str]] = {}
    for s in sources:
        groups.setdefault(_csv_variant(Path(s).name), []).append(s)
    return list(groups.values())


def expand_sources(source: str | Sequence[str]) -> list[str]:
    """Expand local globs + directories to concrete JSON file paths.

    * glob `*.jsonl`, `**/*.json`, `dir/*.json*` -> matching files
    * directory -> recursive JSON/JSONL discovery
    * single file -> as-is
    * non-existent literal -> kept for DuckDB to error clearly
    * `sftp://` -> kept
    Multiple sources are supported. Source files are read-only.
    """
    import glob as _glob

    from ..sources.local import (
        _option_recursive,
        filter_source_files,
        split_local_options,
    )

    if isinstance(source, str):
        sources = [source]
    else:
        sources = list(source)
    expanded: list[str] = []
    for s in sources:
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", s):
            expanded.append(s)  # sftp://, http(s)://, file:// -- resolved by the engine
            continue
        base, options = split_local_options(s)
        pattern = options.get("pattern") or None
        date = options.get("date") or None
        recursive = _option_recursive(options, True)
        p = Path(base).expanduser()
        if any(ch in base for ch in "*?["):
            matches = sorted(_glob.glob(base, recursive=True))
            matched_paths = filter_source_files(
                [Path(m) for m in matches], pattern=pattern, date=date)
            if not matched_paths:
                raise SourceNotFoundError(
                    f"Glob pattern matched no files: {s!r}. "
                    f"Check the directory, date folder, or filename pattern."
                )
            expanded.extend(str(m) for m in matched_paths)
            continue
        if p.is_dir():
            from ..sources.local import discover_json_files
            selected = discover_json_files(base, recursive=recursive, pattern=pattern, date=date)
            if not selected:
                raise SourceNotFoundError(
                    f"No JSON/JSONL files found under directory: {s!r}. "
                    f"Check the folder or use a glob like {s!r}/**/*.json*."
                )
            expanded.extend(str(f) for f in selected)
            continue
        if p.is_file():
            expanded.append(str(p))
            continue
        expanded.append(base or s)  # non-existent; DuckDB will raise a clear error
    return expanded


def clean_jsonl_native(conn: duckdb.DuckDBPyConnection, sources: Sequence[str], out_path: str | Path) -> None:
    """Vectorized, streaming JSONL pre-clean: strip trailing commas, keep JSON objects.

    Reads one physical line per row using ``read_csv`` with an impossible delimiter
    and quoting disabled (supports gzip), and writes clean JSONL with COPY.
    Raises :class:`duckdb.Error` if the source cannot be read this way.
    """
    line_src = (
        f"read_csv({_sql_path_list(sources)}, delim='\\x01', quote='', escape='', "
        f"header=false, columns={{'line':'VARCHAR'}}, auto_detect=false)"
    )
    line_expr = "rtrim(trim(ltrim(line, chr(65279))), ',')"
    out = str(out_path).replace("'", "''")
    conn.execute(
        f"COPY (SELECT {line_expr} AS line FROM {line_src} "
        f"WHERE json_valid({line_expr}) AND json_type({line_expr}) = 'OBJECT') "
        f"TO '{out}' (FORMAT CSV, HEADER false, QUOTE '', DELIMITER '\n')"
    )


class DuckDBEngine:
    """Thread-safe-enough wrapper around a DuckDB connection."""

    def __init__(self, engine_config: EngineConfig | None = None, json_config: JsonConfig | None = None,
                 *, database: str = ":memory:", read_only: bool = True,
                 temp_directory: str | None = None,
                 remote_resolver: Callable[[str], Sequence[str]] | None = None):
        self.config = engine_config or EngineConfig()
        self.json_config = json_config or JsonConfig()
        self.read_only = read_only
        # Resolves sftp:// URIs to local cached file paths (see sources.remote).
        self._remote_resolver = remote_resolver
        self._lock = threading.RLock()
        self._cancelled = threading.Event()
        self._temp_files: list[Path] = []
        self._csv_header_cache: dict[tuple[str, int, float], bool] = {}
        # One inferred schema per filename variant/directory for the lifetime of
        # this engine (a query, a staging run, or a CLI command).
        self._csv_schema_cache: dict[str, tuple[bool, list[tuple[str, str]]]] = {}
        # Flattened JSON map documents (see _flatten_json_map), keyed by file
        # identity so per-file/windowed binds reuse one conversion. The tuple is
        # (jsonl path, full-data schema); conversions are also persisted under
        # the temp directory so a new engine (one per web request) reuses them.
        self._json_map_cache: dict[str, tuple[Path, list[tuple[str, TypeSpec]]]] = {}
        self._json_map_path_cache: dict[tuple[str, int, int], str] = {}
        self._json_map_cache_path: Path | None = None
        self._json_map_cache_path_ready = False
        # Bounded temp disk for map flattening: past this, flattening stops with
        # an actionable error instead of silently loading a huge document.
        self._json_map_bytes_left = _JSON_MAP_TOTAL_BUDGET
        connect_kwargs: dict[str, Any] = {}
        # Only open an existing file database read-only; otherwise DuckDB cannot create it.
        if (read_only and database not in {":memory:", ""}
                and Path(database).expanduser().exists()):
            connect_kwargs["read_only"] = True
        self._conn = duckdb.connect(database, **connect_kwargs)
        self._apply_resource_limits(temp_directory)
        register_engine_macros(self._conn)

    # ------------------------------------------------------------------ setup
    def _apply_resource_limits(self, temp_directory: str | None) -> None:
        cfg = self.config
        if cfg.threads and cfg.threads > 0:
            self._conn.execute(f"SET threads={int(cfg.threads)}")
        if cfg.memory_limit:
            self._conn.execute(f"SET memory_limit={_sql_str(str(cfg.memory_limit))}")
        self._conn.execute(f"SET max_expression_depth={int(cfg.max_expression_depth)}")
        if not cfg.preserve_insertion_order:
            self._conn.execute("SET preserve_insertion_order=false")
        if cfg.enable_object_cache:
            try:
                self._conn.execute("SET enable_object_cache=true")
            except duckdb.Error:
                pass
        # Never auto-install or auto-load DuckDB extensions (for example httpfs):
        # a read-only query could otherwise fetch arbitrary URLs directly from
        # DuckDB, bypassing the source/host allowlists and configured HTTP auth.
        for setting in ("autoinstall_known_extensions", "autoload_known_extensions"):
            try:
                self._conn.execute(f"SET {setting}=false")
            except duckdb.Error:
                pass
        tmp = temp_directory or cfg.temp_directory
        self._tmp_dir = tmp or ""
        if tmp:
            Path(tmp).mkdir(parents=True, exist_ok=True)
            self._conn.execute(f"SET temp_directory={_sql_str(str(tmp))}")
        if cfg.max_temp_size:
            try:
                self._conn.execute(f"SET max_temp_directory_size={_sql_str(str(cfg.max_temp_size))}")
            except duckdb.Error:
                # Older DuckDB builds do not expose this setting; the OS still
                # enforces the filesystem limit, and temp_directory is bounded
                # by the configured disk.
                pass
        # Never allow writes to source; keep autocommit read queries.
        self._conn.execute("SET default_null_order='nulls_last'")
        try:
            self._conn.execute("SET TimeZone='UTC'")
        except duckdb.Error:
            pass

    # --------------------------------------------------------------- internals
    @property
    def connection(self) -> duckdb.DuckDBPyConnection:
        return self._conn

    def _reject_non_readonly(self, sql: str) -> duckdb.StatementType:
        if not sql or not sql.strip():
            raise EngineError("Empty SQL statement.")
        try:
            statements = duckdb.extract_statements(sql)
        except duckdb.Error as exc:
            raise EngineError(f"Could not parse SQL: {exc}") from exc
        if not statements:
            raise EngineError("No SQL statement found.")
        first_type = statements[0].type
        for st in statements:
            if st.type not in _READONLY_STATEMENT_TYPES:
                raise ReadOnlyViolationError(
                    f"Read-only mode: statement type {st.type.name} is not allowed. "
                    f"rakeDB only permits read-only SELECT queries by default. "
                    f"(Got: {st.query.strip()[:120]})"
                )
            if st.type.name == "PRAGMA" and not _pragma_is_safe(st.query):
                raise ReadOnlyViolationError(
                    "Read-only mode: this PRAGMA can change settings or write files and is not allowed. "
                    f"(Got: {st.query.strip()[:120]})"
                )
        return first_type

    # ------------------------------------------------------------------- query
    def query(self, sql: str, params: Sequence[Any] | None = None, *, read_only: bool | None = None,
              max_rows: int | None = None, timeout_seconds: float | None = None,
              variables: Mapping[str, str] | None = None) -> QueryResult:
        """Execute a read-only query and return up to ``max_rows`` rows in memory.

        For unbounded results use :meth:`stream`. Timeout uses DuckDB ``interrupt``.
        ``variables`` are defined as DuckDB session variables before execution.
        """
        ro = self.read_only if read_only is None else read_only
        if ro:
            self._reject_non_readonly(sql)
        timeout = timeout_seconds if timeout_seconds is not None else self.config.statement_timeout_seconds
        started = time.perf_counter()
        timer: threading.Timer | None = None
        with self._lock:
            if self._cancelled.is_set():
                raise QueryCancelledError("Query was cancelled.")
            if timeout and timeout > 0:
                # The timeout interrupts DuckDB without setting the user-cancel
                # flag, so it is reported as QueryTimeoutError, not a cancel.
                timer = threading.Timer(timeout, self._interrupt_only)
                timer.daemon = True
                timer.start()
            try:
                self.apply_variables(variables)
                cur = self._conn.execute(sql, list(params) if params else None)
                columns = [d[0] for d in cur.description] if cur.description else []
                column_types = [str(d[1]) for d in cur.description] if cur.description else []
                limit = max_rows if max_rows is not None else self.config.max_rows_returned
                if limit is not None and limit >= 0:
                    rows = cur.fetchmany(limit + 1)
                    truncated = len(rows) > limit
                    rows = rows[:limit]
                else:
                    rows = cur.fetchall()
                    truncated = False
            except duckdb.InterruptException as exc:
                if self._cancelled.is_set():
                    raise QueryCancelledError("Query was cancelled.") from exc
                raise QueryTimeoutError(
                    f"Query exceeded time limit of {timeout}s and was interrupted."
                ) from exc
            except duckdb.InvalidInputException as exc:
                msg = str(exc)
                if _is_json_input_error(msg):
                    raise JsonParseError(_friendly_json_error(msg)) from exc
                raise EngineError(f"Invalid input: {msg}") from exc
            except duckdb.CatalogException as exc:
                raise EngineError(f"Catalog error: {exc}") from exc
            except duckdb.BinderException as exc:
                raise EngineError(_friendly_binder_error(str(exc))) from exc
            except duckdb.ParserException as exc:
                raise EngineError(_friendly_parser_error(str(exc))) from exc
            except duckdb.IOException as exc:
                raise EngineError(f"I/O error reading source: {exc}") from exc
            except duckdb.Error as exc:
                raise EngineError(f"DuckDB error: {exc}") from exc
            finally:
                if timer is not None:
                    timer.cancel()
        duration = time.perf_counter() - started
        return QueryResult(columns=columns, rows=[list(r) for r in rows], duration_seconds=duration,
                           row_count=len(rows), truncated=truncated, sql=sql,
                           column_types=column_types)

    def profile(self, sql: str, *, variables: Mapping[str, str] | None = None,
                max_columns: int = 200, top_values_seconds: float = 15.0) -> dict[str, Any]:
        """Per-column statistics for the full result of ``sql`` (on demand).

        The query is bound once as a temp view, one aggregate pass computes
        row/null/distinct/min/max per column, then short GROUP BY passes collect
        top values for low-cardinality columns (bounded by ``top_values_seconds``).
        """
        self._reject_non_readonly(sql)
        self.apply_variables(variables)
        started = time.perf_counter()
        view = "_rakedb_profile_src"
        with self._lock:
            self._conn.execute(f"CREATE OR REPLACE TEMP VIEW {view} AS {sql.strip().rstrip(';')}")
        desc = self._conn.execute(f"DESCRIBE SELECT * FROM {view}").fetchall()
        columns = [(str(r[0]), str(r[1])) for r in desc][:max_columns]
        if not columns:
            return {"columns": [], "rows": 0, "duration_ms": 0.0}
        aggs = ["count(*) AS _rows"]
        for i, (name, type_name) in enumerate(columns):
            c = _quote_ident(name)
            mn, mx = _minmax_expr(c, type_name)
            aggs.append(f"count({c}) AS c{i}_nn")
            aggs.append(f"approx_count_distinct(try_cast({c} AS VARCHAR)) AS c{i}_d")
            aggs.append(f"{mn} AS c{i}_min")
            aggs.append(f"{mx} AS c{i}_max")
        row = self.query("SELECT " + ", ".join(aggs) + f" FROM {view}", max_rows=1).rows[0]
        rows_total = int(row[0] or 0)
        out: list[dict[str, Any]] = []
        for i, (name, type_name) in enumerate(columns):
            nonnull = int(row[1 + 4 * i] or 0)
            distinct = int(row[2 + 4 * i] or 0)
            entry: dict[str, Any] = {
                "name": name, "type": type_name, "non_null": nonnull,
                "nulls": max(rows_total - nonnull, 0), "distinct": distinct,
                "min": None if row[3 + 4 * i] is None else str(row[3 + 4 * i]),
                "max": None if row[4 + 4 * i] is None else str(row[4 + 4 * i]),
                "top": [], "top_skipped": False,
            }
            if nonnull and distinct <= 40 and time.perf_counter() - started < top_values_seconds:
                c = _quote_ident(name)
                try:
                    res = self.query(
                        f"SELECT try_cast({c} AS VARCHAR) AS v, count(*) AS n FROM {view} "
                        f"WHERE {c} IS NOT NULL GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 5",
                        max_rows=5)
                    entry["top"] = [[str(v), int(n)] for v, n in res.rows]
                except RakeDBError:
                    entry["top_skipped"] = True
            out.append(entry)
        return {"columns": out, "rows": rows_total,
                "duration_ms": (time.perf_counter() - started) * 1000.0}

    def query_files(self, files: Sequence[str | Path], sql: str, *, max_rows: int | None = None,
                    timeout_seconds: float | None = None,
                    variables: Mapping[str, str] | None = None,
                    filename: bool = False) -> QueryResult:
        """Run one SQL statement over a bounded set of local files.

        This is the batched equivalent of :meth:`query_per_file` for scans that
        have no cross-file semantics: all files are exposed as one ``src``
        relation, so DuckDB pays relation-binding cost once per window instead
        of once per file. Callers keep memory/disk bounded by choosing the file
        list (a remote stream window).
        """
        paths = [str(p) for p in files]
        if not paths:
            raise SourceNotFoundError("No files to query.")
        opts = JsonRelationOptions(
            mode=JsonMode.coerce(self.json_config.mode),
            union_by_name=self.json_config.union_by_name,
            null_padding=self.json_config.null_padding,
            filename=filename,
            sample_size=self.config.json_sample_size,
            maximum_object_size_bytes=self.config.maximum_object_size_bytes,
            case_insensitive_keys=self.json_config.case_insensitive_keys,
        )
        self.create_view("src", paths, options=opts)
        return self.query(sql, max_rows=max_rows, timeout_seconds=timeout_seconds,
                          variables=variables)

    def query_per_file(self, source: str | Sequence[str] | None, sql: str, *, include_file: bool = True,
                       max_rows: int | None = None, stop_on_error: bool = False,
                       progress: Callable[[str, int, int], None] | None = None,
                       variables: Mapping[str, str] | None = None,
                       files: Iterable[str] | None = None, total_files: int | None = None,
                       on_file_done: Callable[[str], None] | None = None,
                       cancel_event: threading.Event | None = None) -> PerFileQueryResult:
        """Execute ``sql`` once per source file, with ``src`` bound to that file.

        Memory stays bounded to one file at a time (plus capped result rows). Errors
        are isolated per file unless ``stop_on_error``. Aggregate functions are
        computed **per file**; use normal mode for global aggregates.

        ``files`` lets a caller supply a lazy, already-bounded sequence (e.g.
        :class:`rakedb.sources.remote.RemoteFileStream`). ``on_file_done`` is
        called after each file so the caller can release/delete it.
        """
        if files is not None:
            file_iter: Iterable[str] = files
        else:
            if source is None:
                raise EngineError("query_per_file needs a source or an explicit files iterator.")
            file_iter = self._resolve_remote_sources(expand_sources(source))
        limit = max_rows if max_rows is not None else self.config.max_rows_returned
        started = time.perf_counter()
        columns: list[str] = []
        rows: list[list[Any]] = []
        errors: list[dict[str, str]] = []
        files_ok = 0
        truncated = False
        total = total_files
        if total is None and isinstance(files if files is not None else source, (list, tuple)):
            total = len(files if files is not None else source)  # type: ignore[arg-type]
        index = 0
        for index, file in enumerate(file_iter, start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise QueryCancelledError("Query was cancelled.")
            if self._cancelled.is_set():
                raise QueryCancelledError("Query was cancelled.")
            if limit is not None and len(rows) >= limit:
                truncated = True
                break
            remaining = None if limit is None else max(0, limit - len(rows))
            temp_before = len(self._temp_files)
            try:
                self.create_view("src", [file])
                result = self.query(sql, max_rows=remaining, variables=variables)
                if not columns:
                    columns = (["_rakedb_file"] if include_file else []) + list(result.columns)
                else:
                    data_cols = columns[1:] if include_file else columns
                    for name in result.columns:
                        if name not in data_cols:
                            data_cols.append(name)
                            columns.append(name)
                            # Union by name: files that lack the field get NULL.
                            for row in rows:
                                row.append(None)
                data_cols = columns[1:] if include_file else columns
                col_index = {name: i for i, name in enumerate(result.columns)}
                prefix = [file] if include_file else []
                for row in result.rows:
                    rows.append(prefix + [row[col_index[name]] if name in col_index else None
                                          for name in data_cols])
                files_ok += 1
            except QueryCancelledError:
                raise
            except RakeDBError as exc:
                errors.append({"file": file, "error": str(exc)})
                if stop_on_error:
                    raise
            finally:
                # per-file temps are no longer needed: keep disk bounded to one file
                for tmp in self._temp_files[temp_before:]:
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        pass
                del self._temp_files[temp_before:]
                if on_file_done is not None:
                    on_file_done(file)
                if progress:
                    progress(file, index, total or index)
        return PerFileQueryResult(columns=columns, rows=rows, files_total=total or index,
                                  files_ok=files_ok, files_failed=len(errors), errors=errors,
                                  duration_seconds=time.perf_counter() - started, truncated=truncated)

    def stream(self, sql: str, params: Sequence[Any] | None = None, *, batch_size: int = 2048,
               read_only: bool | None = None, variables: Mapping[str, str] | None = None) -> Iterator[StreamBatch]:
        """Stream results in batches; bounded Python memory regardless of result size."""
        ro = self.read_only if read_only is None else read_only
        if ro:
            self._reject_non_readonly(sql)
        with self._lock:
            try:
                self.apply_variables(variables)
                cur = self._conn.execute(sql, list(params) if params else None)
                columns = [d[0] for d in cur.description] if cur.description else []
                while True:
                    batch = cur.fetchmany(batch_size)
                    if not batch:
                        break
                    yield StreamBatch(columns=columns, rows=[list(r) for r in batch])
            except duckdb.InterruptException as exc:
                raise QueryCancelledError("Query was cancelled.") from exc
            except duckdb.InvalidInputException as exc:
                raise JsonParseError(_friendly_json_error(str(exc))) from exc
            except duckdb.Error as exc:
                raise EngineError(f"DuckDB error: {exc}") from exc

    # --------------------------------------------------------------- variables
    def create_macros(self, definitions: Sequence[Mapping[str, Any]] | None) -> list[str]:
        """Define session-local SQL scalar macros (never written to disk).

        Used by the web editor's "Functions" panel. Each definition is
        ``{"name": "f", "args": "x, y", "body": "x + y"}``. The body is wrapped in
        parentheses and the whole statement is re-parsed, so a definition cannot
        smuggle in a second statement.
        """
        created: list[str] = []
        for raw in definitions or []:
            if not isinstance(raw, Mapping):
                raise EngineError("Each function definition must be an object.")
            name = str(raw.get("name") or "").strip()
            args_raw = str(raw.get("args") or "").strip()
            body = str(raw.get("body") or "").strip()
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                raise EngineError(
                    f"Invalid function name {name!r}; use [A-Za-z_][A-Za-z0-9_]*."
                )
            if not body:
                raise EngineError(f"Function {name!r} needs a body, for example `x + 1`.")
            args = [a.strip() for a in args_raw.split(",") if a.strip()]
            for arg in args:
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", arg):
                    raise EngineError(
                        f"Invalid argument {arg!r} in function {name!r}; use plain names "
                        f"such as `x, y`."
                    )
            sql = f"CREATE OR REPLACE TEMP MACRO {name}({', '.join(args)}) AS ({body})"
            try:
                statements = duckdb.extract_statements(sql)
            except duckdb.Error as exc:
                raise EngineError(f"Could not parse function {name!r}: {exc}") from exc
            if len(statements) != 1:
                raise EngineError(
                    f"Function {name!r} must be a single SQL expression (no `;`)."
                )
            try:
                self._conn.execute(sql)
            except duckdb.Error as exc:
                raise EngineError(f"Could not define function {name!r}: {exc}") from exc
            created.append(name)
        return created

    def apply_variables(self, variables: Mapping[str, str] | None) -> None:
        """Define DuckDB session variables (``getvariable('name')``).

        Names are validated identifiers; values are always bound as SQL literals,
        so a variable value can never inject SQL.
        """
        if not variables:
            return
        for name, value in variables.items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(name)):
                raise EngineError(f"Invalid variable name {name!r}; use [A-Za-z_][A-Za-z0-9_]*")
            # Quote the identifier so reserved words (e.g. "limit") are valid names.
            self._conn.execute(f'SET VARIABLE "{name}" = {_sql_literal(value)}')

    # --------------------------------------------------------------- catalog
    def list_functions(self) -> list[dict[str, Any]]:
        """Available DuckDB functions and registered macros, grouped by name/type."""
        rows = self._conn.execute(
            "SELECT function_name, function_type, parameters, parameter_types, return_type, description "
            "FROM duckdb_functions() ORDER BY function_name"
        ).fetchall()
        grouped: dict[tuple[str, str], dict[str, Any]] = {}
        for name, ftype, params, ptypes, ret, desc in rows:
            key = (str(name), str(ftype))
            entry = grouped.setdefault(key, {"name": key[0], "type": key[1], "signatures": [],
                                            "return_types": set(), "description": desc})
            args = ", ".join(str(x) for x in (ptypes or []))
            sig = f"{name}({args})"
            if ret:
                sig += f" → {ret}"
                entry["return_types"].add(str(ret))
            if sig not in entry["signatures"]:
                entry["signatures"].append(sig)
            if desc and not entry["description"]:
                entry["description"] = desc
        out = []
        for entry in grouped.values():
            entry["return_types"] = sorted(entry["return_types"])
            entry["signatures"] = entry["signatures"][:12]
            out.append(entry)
        out.sort(key=lambda e: (e["name"].lower(), e["type"]))
        return out

    def session_settings(self) -> list[dict[str, Any]]:
        """Current DuckDB session settings (name/value/description)."""
        rows = self._conn.execute(
            "SELECT name, value, description FROM duckdb_settings() ORDER BY name"
        ).fetchall()
        return [{"name": r[0], "value": r[1], "description": r[2]} for r in rows]

    def session_info(self) -> dict[str, Any]:
        version = self._conn.execute("SELECT version()").fetchone()
        return {"duckdb_version": version[0] if version else "",
                "settings": self.session_settings(),
                "functions": len(self.list_functions())}

    # --------------------------------------------------------------- cancellation
    def _interrupt_only(self) -> None:
        """Interrupt the running DuckDB query without marking it user-cancelled."""
        try:
            self._conn.interrupt()
        except duckdb.Error:
            pass

    def interrupt(self) -> None:
        """Cancel the currently running query (thread-safe)."""
        self._cancelled.set()
        self._interrupt_only()

    def cancel(self) -> None:
        self.interrupt()

    # ------------------------------------------------------------------- explain
    def explain(self, sql: str, *, analyze: bool = False,
                variables: Mapping[str, str] | None = None) -> str:
        if self.read_only:
            self._reject_non_readonly(sql)
        kw = "EXPLAIN ANALYZE" if analyze else "EXPLAIN"
        self.apply_variables(variables)
        cur = self._conn.execute(f"{kw} {sql.strip().rstrip(';')}")
        rows = cur.fetchall()
        return "\n".join(str(r[-1]) for r in rows)

    # ------------------------------------------------------------- JSON sources
    def json_relation_sql(self, source: str | Sequence[str], *, options: JsonRelationOptions | None = None) -> str:
        opts = options or JsonRelationOptions(
            mode=JsonMode.coerce(self.json_config.mode),
            union_by_name=self.json_config.union_by_name,
            null_padding=self.json_config.null_padding,
            case_insensitive_keys=self.json_config.case_insensitive_keys,
            sample_size=self.config.json_sample_size,
            maximum_object_size_bytes=self.config.maximum_object_size_bytes,
        )
        sources = self._resolve_remote_sources(expand_sources(source))
        if not sources:
            raise SourceNotFoundError(f"No sources found for {source!r}")

        # CSV/TSV, Parquet and JSON/JSONL each have their own DuckDB reader.
        # A directory may mix formats, so union the groups by name.
        from ..sources.local import detect_source_format
        csv_sources = [s for s in sources if detect_source_format(s) in {"csv", "tsv"}]
        parquet_sources = [s for s in sources if detect_source_format(s) == "parquet"]
        json_sources = [s for s in sources if detect_source_format(s) in {None, "json", "jsonl"}]

        parts: list[str] = []
        if json_sources:
            parts.append(self._json_sources_relation(json_sources, opts))
        if csv_sources:
            parts.append(self._csv_relation(csv_sources, opts))
        if parquet_sources:
            parts.append(self._parquet_relation(parquet_sources, opts))
        if not parts:
            raise SourceNotFoundError(f"No readable sources found for {source!r}")
        if len(parts) == 1:
            return parts[0]
        # `rel` may be a bare table function or a parenthesized SELECT; both are valid
        # after `SELECT * FROM`, but `FROM (table_function(...))` is not.
        return "(SELECT * FROM " + " UNION ALL BY NAME SELECT * FROM ".join(parts) + ")"

    def _json_sources_relation(self, sources: Sequence[str], opts: JsonRelationOptions) -> str:
        # Group files by individually-sniffed format so a directory may mix
        # JSONL, JSON arrays, and single objects (schema union by name across groups).
        groups: dict[JsonFormat, list[str]] = {}
        for s in sources:
            fmt = self._format_for_source(s, opts.format)
            groups.setdefault(fmt, []).append(s)

        if len(groups) == 1:
            fmt, group = next(iter(groups.items()))
            return self._relation_for_format(group, fmt, opts)

        parts = [f"SELECT * FROM {self._relation_for_format(group, fmt, opts)}"
                 for fmt, group in groups.items()]
        return "(" + " UNION ALL BY NAME ".join(parts) + ")"

    def _csv_header_flag(self, path: str) -> bool | None:
        """Detect once whether a CSV's first line is a header, so every file in a
        group is read with the same rule (mixed auto-detection creates bogus,
        data-derived column names when unioning schemas by name)."""
        try:
            st = Path(path).stat()
        except OSError:
            return None
        key = (str(path), st.st_size, st.st_mtime)
        if key in self._csv_header_cache:
            return self._csv_header_cache[key]
        try:
            cur = self._conn.execute("SELECT * FROM read_csv_auto(?) LIMIT 0", [path])
            names = [d[0] for d in (cur.description or [])]
            header = bool(names) and any(not re.fullmatch(r"column\d+", n) for n in names)
        except Exception:  # noqa: BLE001 - a probe must never break the real query
            return None
        self._csv_header_cache[key] = header
        return header

    def _csv_relation(self, sources: Sequence[str], opts: JsonRelationOptions) -> str:
        """DuckDB CSV/TSV reader with the same permissive/union options as JSON."""
        parts: list[str] = []
        for group in _group_csv_sources(sources):
            parts.append(self._csv_group_relation(group, opts))
        if len(parts) == 1:
            return parts[0]
        return "(SELECT * FROM " + " UNION ALL BY NAME SELECT * FROM ".join(parts) + ")"

    def _csv_group_relation(self, group: Sequence[str], opts: JsonRelationOptions) -> str:
        """One CSV variant group, using an inferred explicit schema when large.

        DuckDB's ``read_csv_auto`` samples every file to infer types. For a
        directory of thousands of homogeneous dumps that is pure overhead. Infer
        once from a few representative files, then bind all files with
        ``auto_detect=false`` and explicit columns; the scan itself is ~40x
        faster and stays deterministic.
        """
        sample_size = int(opts.sample_size or self.config.json_sample_size)
        if len(group) >= _CSV_EXPLICIT_MIN_FILES:
            schema = self._csv_schema_for(group, opts, sample_size=sample_size)
            if schema is not None:
                header, columns = schema
                col_sql = ", ".join(f"{_sql_str(name)}: {type_sql}" for name, type_sql in columns)
                args = [
                    _sql_path_list(group),
                    f"header={'true' if header else 'false'}",
                    f"columns={{{col_sql}}}",
                    "auto_detect=false",
                    "union_by_name=false",
                ]
                from ..sources.local import detect_source_format
                if detect_source_format(Path(group[0]).name) == "tsv":
                    args.append("delim='\\t'")
                if opts.mode == JsonMode.PERMISSIVE:
                    args.append("ignore_errors=true")
                if opts.filename:
                    args.append("filename=true")
                if opts.hive_partitioning:
                    args.append("hive_partitioning=true")
                return f"read_csv({', '.join(args)})"

        args = [_sql_path_list(group)]
        # union_by_name over thousands of wide files is memory-hungry
        # (DuckDB buffers every file's schema during binding). Large groups
        # bind one schema and rely on the permissive reader; groups are then
        # combined by name below, so different record types still align.
        use_union = opts.union_by_name and len(group) <= _CSV_UNION_MAX_FILES
        args.append(f"union_by_name={'true' if use_union else 'false'}")
        args.append(f"sample_size={sample_size}")
        header_flag = self._csv_header_flag(group[0]) if len(group) > 1 else None
        if header_flag is not None:
            args.append(f"header={'true' if header_flag else 'false'}")
        if opts.mode == JsonMode.PERMISSIVE:
            args.append("ignore_errors=true")
        if opts.filename:
            args.append("filename=true")
        if opts.hive_partitioning:
            args.append("hive_partitioning=true")
        return f"read_csv_auto({', '.join(args)})"

    def _csv_schema_for(self, group: Sequence[str], opts: JsonRelationOptions,
                        *, sample_size: int) -> tuple[bool, list[tuple[str, str]]] | None:
        """Infer one CSV schema per variant/directory; cached for this engine."""
        first = Path(group[0])
        key = f"{_csv_variant(first.name)}|{first.parent}"
        cached = self._csv_schema_cache.get(key)
        if cached is not None:
            return cached
        header = self._csv_header_flag(group[0])
        if header is None:
            return None
        sample = list(group[:_CSV_SCHEMA_SAMPLE_FILES])
        probe = (
            f"read_csv_auto({_sql_path_list(sample)}, union_by_name=true, "
            f"sample_size={sample_size}, header={'true' if header else 'false'})"
        )
        try:
            rows = self._conn.execute(f"DESCRIBE SELECT * FROM {probe}").fetchall()
        except duckdb.Error:
            return None
        columns = [(str(r[0]), str(r[1])) for r in rows if r and r[0] and r[1]]
        if not columns:
            return None
        self._csv_schema_cache[key] = (header, columns)
        return header, columns

    def _parquet_relation(self, sources: Sequence[str], opts: JsonRelationOptions) -> str:
        """DuckDB Parquet reader; supports globs, Hive partitions and schema union."""
        args = [_sql_path_list(sources)]
        args.append(f"union_by_name={'true' if opts.union_by_name else 'false'}")
        if opts.filename:
            args.append("filename=true")
        if opts.hive_partitioning:
            args.append("hive_partitioning=true")
        return f"read_parquet({', '.join(args)})"

    def _resolve_remote_sources(self, sources: Sequence[str]) -> list[str]:
        """Resolve ``sftp://`` URIs to local cached files via the configured resolver."""
        out: list[str] = []
        for s in sources:
            if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", s):
                if self._remote_resolver is None:
                    raise SourceError(
                        f"Remote source {s!r} cannot be read directly. Configure credentials "
                        f"(SFTP: env RAKEDB_SFTP_PASSWORD / SSH key / agent; HTTP: RAKEDB_HTTP_TOKEN) "
                        f"and use the web Sources page or `rakedb pull` to cache it locally first."
                    )
                out.extend(str(p) for p in self._remote_resolver(s))
            else:
                out.append(s)
        return out

    def _format_for_source(self, source: str, requested: JsonFormat) -> JsonFormat:
        if requested != JsonFormat.AUTO:
            return requested
        from .jsonio import sniff_format
        if not source.startswith("sftp://") and Path(source).is_file():
            return sniff_format(source)
        return JsonFormat.JSONL if _looks_like_jsonl_path(source) else JsonFormat.AUTO

    def _relation_for_format(self, sources: Sequence[str], fmt: JsonFormat,
                             opts: JsonRelationOptions) -> str:
        if fmt == JsonFormat.AUTO or fmt == JsonFormat.OBJECT:
            mapped = self._map_relation(sources, opts)
            if mapped is not None:
                return mapped
            # let DuckDB auto-detect; read_json(format='array') fails for single objects
            return self._json_relation(sources, reader="read_json_auto", fmt_arg="", opts=opts, ignore_errors=False)

        fmt_arg = f", format={_sql_str(fmt.duckdb_format)}"
        if fmt == JsonFormat.JSONL and opts.mode == JsonMode.PERMISSIVE:
            # Multi-file: pre-clean all files into ONE JSONL first. This both prevents
            # silently dropping records from files whose lines DuckDB cannot parse
            # (e.g. trailing commas) and avoids union_by_name's per-file schema cost.
            if len(sources) > 1:
                cleaned = self._clean_jsonl(sources)
                return self._json_relation([str(cleaned)], reader="read_json", fmt_arg=fmt_arg,
                                           opts=opts, ignore_errors=False)
            # Single file: read directly when possible; pre-clean only if needed.
            direct = self._json_relation(sources, reader="read_json", fmt_arg=fmt_arg, opts=opts, ignore_errors=True)
            if self._relation_is_usable(direct):
                return self._drop_all_null(direct)
            cleaned = self._clean_jsonl(sources)
            return self._json_relation([str(cleaned)], reader="read_json", fmt_arg=fmt_arg, opts=opts, ignore_errors=False)
        return self._json_relation(sources, reader="read_json", fmt_arg=fmt_arg, opts=opts, ignore_errors=False)

    def _drop_all_null(self, relation_sql: str) -> str:
        """Drop rows where every column is NULL (malformed JSONL lines in permissive mode)."""
        cols = self._columns_of(relation_sql)
        if not cols:
            return relation_sql
        not_all_null = "NOT (" + " AND ".join(f"{_quote_ident(c)} IS NULL" for c in cols) + ")"
        return f"(SELECT * FROM {relation_sql} WHERE {not_all_null})"

    def _map_relation(self, sources: Sequence[str], opts: JsonRelationOptions) -> str | None:
        """Rows for JSON objects used as maps (id -> record), else None.

        ``{"k1": {...}, "k2": {...}}`` is a map, not a wide record. Binding it
        with read_json_auto makes DuckDB infer one column per key, which for a
        few hundred keys with nested structs takes minutes. This is shape
        driven, not domain specific: any JSON object with many object values,
        from any source, is treated the same way.

        Every candidate is judged on its own, so a directory may mix map
        documents with ordinary objects. Flattened files become typed rows
        (``rakedb_key`` + record fields, plus ``rakedb_value`` for non-object entries);
        files that are not maps stay on the normal reader.
        """
        flat_paths: list[str] = []
        schemas: list[list[tuple[str, TypeSpec]]] = []
        others: list[str] = []
        for source in sources:
            cached = self._cached_json_map(source)
            if cached is not None:
                path, columns = cached
                flat_paths.append(str(path))
                schemas.append(columns)
                continue
            if not self._looks_like_json_map(source):
                others.append(source)
                continue
            flattened = self._flatten_json_map(source)
            if flattened is None:
                others.append(source)
                continue
            path, columns = flattened
            flat_paths.append(str(path))
            schemas.append(columns)
        if not flat_paths:
            return None
        columns = _merge_json_columns(schemas)
        parts = [self._json_relation_with_schema(flat_paths, columns, opts)]
        if others:
            parts.append(self._json_relation(others, reader="read_json_auto", fmt_arg="",
                                             opts=opts, ignore_errors=False))
        if len(parts) == 1:
            return parts[0]
        return "(SELECT * FROM " + " UNION ALL BY NAME SELECT * FROM ".join(parts) + ")"

    def _looks_like_json_map(self, source: str) -> bool:
        """Shape check: top-level object with many object values.

        Values are skipped structurally, so maps whose entries are large are
        still classified without decoding them, and ordinary records stop at
        their closing brace.
        """
        from .jsonio import _open_text
        try:
            with _open_text(Path(source)) as fh:
                return _json_top_level_shape_stream(fh).is_map
        except (OSError, UnicodeDecodeError):
            return False

    def _json_map_store(self) -> Path | None:
        """Persistent directory for flattened maps (survives per-request engines)."""
        if self._json_map_cache_path_ready:
            return self._json_map_cache_path
        self._json_map_cache_path_ready = True
        # Use this engine's temp directory (the one passed to the constructor),
        # not only the config field: the web app passes it per request, and
        # both the map cache and cleanup must agree on one location.
        base_path = Path(self._tmp_dir or tempfile.gettempdir()) / "json_map_cache"
        try:
            base_path.mkdir(parents=True, exist_ok=True)
        except OSError:
            base: Path | None = None
        else:
            base = base_path
        self._json_map_cache_path = base
        return base

    @staticmethod
    def _json_map_key(source: str, st: os.stat_result) -> str:
        identity = (f"{_JSON_MAP_CACHE_VERSION}|"
                    f"{os.path.normcase(os.path.abspath(source))}|"
                    f"{st.st_size}|{st.st_mtime_ns}")
        return hashlib.sha1(identity.encode("utf-8", "surrogatepass")).hexdigest()

    def _load_json_map_cache(self, key: str, source: str,
                             st: os.stat_result) -> tuple[Path, list[tuple[str, TypeSpec]]] | None:
        store = self._json_map_store()
        if store is None:
            return None
        data = store / f"{key}.jsonl"
        meta = store / f"{key}.json"
        if not data.is_file() or not meta.is_file():
            return None
        try:
            info = json.loads(meta.read_text(encoding="utf-8"))
            if info.get("version") != _JSON_MAP_CACHE_VERSION:
                return None
            if info.get("source") != os.path.normcase(os.path.abspath(source)):
                return None
            if int(info.get("size", -1)) != st.st_size:
                return None
            if int(info.get("mtime_ns", -1)) != st.st_mtime_ns:
                return None
            raw = info.get("columns")
            if not isinstance(raw, list) or not raw:
                return None
            columns = [(str(name), _json_type_from_json(spec)) for name, spec in raw]
        except (OSError, ValueError, TypeError):
            return None
        try:
            os.utime(data, None)  # LRU touch
        except OSError:
            pass
        return data, columns

    def _write_json_map_meta(self, store: Path, key: str, source: str,
                             st: os.stat_result, columns: list[tuple[str, TypeSpec]]) -> None:
        payload = {
            "version": _JSON_MAP_CACHE_VERSION,
            "source": os.path.normcase(os.path.abspath(source)),
            "size": st.st_size,
            "mtime_ns": st.st_mtime_ns,
            "columns": [[name, _json_type_to_json(spec)] for name, spec in columns],
        }
        meta = store / f"{key}.json"
        tmp = store / f".{key}.meta.{os.getpid()}.tmp"
        try:
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(tmp, meta)
        except OSError:
            tmp.unlink(missing_ok=True)

    def _prune_json_map_store(self, keep_key: str) -> None:
        """Keep the persistent flatten cache bounded; evict least recently used."""
        store = self._json_map_store()
        if store is None:
            return
        entries: list[tuple[float, Path]] = []
        total = 0
        try:
            paths = list(store.glob("*.jsonl"))
        except OSError:
            return
        for data in paths:
            try:
                stat = data.stat()
            except OSError:
                continue
            entries.append((stat.st_mtime, data))
            total += stat.st_size
        if total <= _JSON_MAP_STORE_BUDGET:
            return
        entries.sort()
        for _, data in entries:
            if total <= _JSON_MAP_STORE_BUDGET:
                break
            if data.stem == keep_key:
                continue
            try:
                size = data.stat().st_size
                data.unlink()
                (store / f"{data.stem}.json").unlink(missing_ok=True)
                total -= size
            except OSError:
                # In use by another query (Windows); try again next time.
                continue

    def _cached_json_map(self, source: str) -> tuple[Path, list[tuple[str, TypeSpec]]] | None:
        """Return an already-flattened map (memory or disk) without sniffing."""
        try:
            st = Path(source).stat()
        except OSError:
            return None
        identity = (os.path.normcase(os.path.abspath(source)), st.st_size, st.st_mtime_ns)
        known = self._json_map_path_cache.get(identity)
        if known is not None:
            hit = self._json_map_cache.get(known)
            if hit is not None:
                return hit
        key = self._json_map_key(source, st)
        self._json_map_path_cache[identity] = key
        cached = self._json_map_cache.get(key)
        if cached is not None:
            return cached
        loaded = self._load_json_map_cache(key, source, st)
        if loaded is not None:
            self._json_map_cache[key] = loaded
            return loaded
        return None

    def _flatten_json_map(self, source: str) -> tuple[Path, list[tuple[str, TypeSpec]]] | None:
        """Stream a map document into JSONL (``rakedb_key`` + the record fields).

        Memory is bounded by one top-level entry, not the file size. The schema
        is inferred from *every* entry while writing, so heterogeneous maps do
        not lose fields the way DuckDB's sampling would. Results (data + schema)
        are cached on disk keyed by path/size/mtime, so later requests and page
        changes reuse the conversion instead of re-parsing and re-inferring.
        """
        from .jsonio import _open_text
        cached = self._cached_json_map(source)
        if cached is not None:
            return cached
        try:
            st = Path(source).stat()
        except OSError:
            return None
        key = self._json_map_key(source, st)
        try:
            source_fh = _open_text(Path(source))
        except (OSError, UnicodeDecodeError) as exc:
            raise SourceError(f"Cannot read JSON map {Path(source).name}: {exc}") from exc
        store = self._json_map_store()
        try:
            fd, name = tempfile.mkstemp(prefix=f".{key}-", suffix=".tmp", dir=store)
        except OSError:
            source_fh.close()
            return None
        out = Path(name)
        fields: dict[str, TypeSpec] = {}
        written = 0
        entries = 0
        try:
            with source_fh, os.fdopen(fd, "w", encoding="utf-8", newline="\n") as sink:
                for map_key, record in _iter_json_map(
                        source_fh, max_record_bytes=_JSON_MAP_MAX_RECORD_BYTES):
                    if self._cancelled.is_set():
                        raise QueryCancelledError("Query was cancelled.")
                    row: dict[str, Any] = {_JSON_MAP_KEY: map_key}
                    if isinstance(record, dict):
                        for key_name, value in record.items():
                            name = str(key_name)
                            if name == _JSON_MAP_KEY:
                                continue  # tool column wins; documented
                            row[name] = value
                            fields[name] = _merge_json_types(
                                fields.get(name), _infer_json_type(value))
                    else:
                        row[_JSON_MAP_SCALAR] = record
                        fields[_JSON_MAP_SCALAR] = _merge_json_types(
                            fields.get(_JSON_MAP_SCALAR), _infer_json_type(record))
                    line = json.dumps(row, ensure_ascii=False, default=str) + "\n"
                    written += len(line)
                    if written > _JSON_MAP_MAX_FILE_BYTES:
                        raise _JsonMapTooLarge(
                            f"{Path(source).name} exceeds the "
                            f"{_JSON_MAP_MAX_FILE_BYTES // (1024 ** 2)} MB per-map limit; "
                            "convert it to JSONL or Parquet first.")
                    if written > self._json_map_bytes_left:
                        raise _JsonMapTooLarge(
                            "The selected JSON maps exceed the flattening budget "
                            f"({_JSON_MAP_TOTAL_BUDGET // (1024 ** 3)} GB). Narrow the "
                            "selection or convert the maps to JSONL/Parquet.")
                    sink.write(line)
                    entries += 1
            if entries < _JSON_MAP_MIN_KEYS:
                out.unlink(missing_ok=True)
                return None
        except _JsonMapTooLarge as exc:
            out.unlink(missing_ok=True)
            raise SourceError(str(exc)) from exc
        except QueryCancelledError:
            out.unlink(missing_ok=True)
            raise
        except (_JsonMapMalformed, ValueError, TypeError, UnicodeDecodeError) as exc:
            out.unlink(missing_ok=True)
            raise SourceError(
                f"Malformed JSON map in {Path(source).name}: {exc}") from exc
        except OSError as exc:
            out.unlink(missing_ok=True)
            raise SourceError(
                f"Cannot read JSON map {Path(source).name}: {exc}") from exc
        self._json_map_bytes_left -= written
        columns: list[tuple[str, TypeSpec]] = [(_JSON_MAP_KEY, ("str",))]
        columns.extend(fields.items())
        if store is not None:
            target = store / f"{key}.jsonl"
            data: Path | None = target
            try:
                os.replace(out, target)
            except OSError:
                data = None
            if data is not None:
                self._write_json_map_meta(store, key, source, st, columns)
                self._prune_json_map_store(key)
                result = (data, columns)
                self._json_map_cache[key] = result
                return result
        self._temp_files.append(out)
        result = (out, columns)
        self._json_map_cache[key] = result
        return result

    def _json_relation_with_schema(self, sources: Sequence[str],
                                   columns: list[tuple[str, TypeSpec]],
                                   opts: JsonRelationOptions) -> str:
        col_sql = ", ".join(
            f"{_sql_str(name)}: {_sql_str(_json_type_to_sql(spec))}" for name, spec in columns)
        args = [
            _sql_path_list(sources),
            "format='newline_delimited'",
            f"columns={{{col_sql}}}",
            "auto_detect=false",
            f"maximum_object_size={int(opts.maximum_object_size_bytes or self.config.maximum_object_size_bytes)}",
        ]
        return f"read_json({', '.join(args)})"

    def _json_relation(self, sources: Sequence[str], *, reader: str, fmt_arg: str,
                       opts: JsonRelationOptions, ignore_errors: bool) -> str:
        args = [_sql_path_list(sources) + fmt_arg]
        args.append(f"union_by_name={'true' if opts.union_by_name else 'false'}")
        args.append(f"maximum_object_size={int(opts.maximum_object_size_bytes or self.config.maximum_object_size_bytes)}")
        args.append(f"sample_size={int(opts.sample_size or self.config.json_sample_size)}")
        args.append(f"case_insensitive_keys={'true' if opts.case_insensitive_keys else 'false'}")
        if opts.filename:
            args.append("filename=true")
        if opts.hive_partitioning:
            args.append("hive_partitioning=true")
        if ignore_errors:
            args.append("ignore_errors=true")
        return f"{reader}({', '.join(args)})"

    def _relation_is_usable(self, relation_sql: str) -> bool:
        """True when DuckDB inferred real columns (not just a single `json` fallback column)."""
        import duckdb as _duckdb
        try:
            cur = self._conn.execute(f"DESCRIBE SELECT * FROM {relation_sql}")
            cols = [r[0] for r in cur.fetchall()]
        except _duckdb.Error:
            return False
        return bool(cols) and cols != ["json"]

    def _clean_jsonl(self, sources: Sequence[str]) -> Path:
        """Pre-clean JSONL to a temp file: strip trailing commas, drop blank/malformed lines.

        Uses a vectorized DuckDB `read_text` pass when possible (no Python memory),
        falling back to streaming Python for gzip inputs. Returns the temp path.
        """
        import tempfile
        import uuid

        from .jsonio import prepare_jsonl

        tmp_root = Path(self._tmp_dir or tempfile.gettempdir()) / "rakedb_clean"
        tmp_root.mkdir(parents=True, exist_ok=True)
        cleaned = tmp_root / f"rakedb_{uuid.uuid4().hex}.jsonl"
        self._temp_files.append(cleaned)

        lowered = [s.lower() for s in sources]
        if any(s.endswith((".zst", ".zstd")) for s in lowered):
            raise JsonParseError(
                "Cannot pre-clean zstd-compressed JSONL (malformed lines / trailing commas). "
                "Decompress first (e.g. `zstd -d file.jsonl.zst`) or fix the malformed records."
            )
        try:
            clean_jsonl_native(self._conn, sources, cleaned)
            return cleaned
        except duckdb.Error:
            pass  # fall through to streaming Python
        prepare_jsonl(list(sources), cleaned, max_rejects_kept=self.json_config.max_rejects_kept)
        return cleaned

    def create_view(self, view_name: str, source: str | Sequence[str], *, options: JsonRelationOptions | None = None,
                    where: str | None = None, order_by: str | None = None) -> None:
        """Create a temp VIEW over a JSON source. In permissive JSONL mode, drop malformed null rows."""
        safe_name = _safe_ident(view_name)
        inner = self.json_relation_sql(source, options=options)
        where_clauses: list[str] = []
        if where:
            where_clauses.append(f"({where})")
        sql = f"CREATE OR REPLACE TEMP VIEW {safe_name} AS SELECT * FROM {inner}"
        if where_clauses:
            sql += " WHERE " + " AND ".join(where_clauses)
        if order_by:
            sql += f" ORDER BY {order_by}"
        try:
            self._conn.execute(sql)
        except duckdb.InterruptException as exc:
            if self._cancelled.is_set():
                raise QueryCancelledError("Query was cancelled.") from exc
            raise EngineError(f"Query interrupted: {exc}") from exc
        except duckdb.InvalidInputException as exc:
            if _is_json_input_error(str(exc)):
                raise JsonParseError(_friendly_json_error(str(exc))) from exc
            raise EngineError(f"Invalid input: {exc}") from exc
        except duckdb.BinderException as exc:
            raise EngineError(_friendly_binder_error(str(exc))) from exc
        except duckdb.IOException as exc:
            raise EngineError(f"I/O error reading source: {exc}") from exc
        except duckdb.Error as exc:
            raise EngineError(f"DuckDB error: {exc}") from exc

    def _columns_of(self, relation_sql: str) -> list[str]:
        try:
            cur = self._conn.execute(f"DESCRIBE SELECT * FROM {relation_sql}")
            return [r[0] for r in cur.fetchall()]
        except duckdb.Error:
            return []

    def query_json(self, source: str | Sequence[str], sql: str = "SELECT * FROM {source}", *,
                   options: JsonRelationOptions | None = None, params: Sequence[Any] | None = None,
                   max_rows: int | None = None, timeout_seconds: float | None = None) -> QueryResult:
        """Run SQL over a JSON source. ``{source}`` in sql is replaced by the relation."""
        view = "_rakedb_source"
        self.create_view(view, source, options=options)
        final_sql = sql.replace("{source}", view).replace("{src}", view)
        return self.query(final_sql, params=params, max_rows=max_rows, timeout_seconds=timeout_seconds)

    # ------------------------------------------------------------------ schema
    def describe_json(self, source: str | Sequence[str], *, options: JsonRelationOptions | None = None,
                      sample_limit: int = 50) -> SourceSchema:
        view = "_rakedb_describe"
        self.create_view(view, source, options=options)
        src_label = source if isinstance(source, str) else ", ".join(source)
        return describe_source(self._conn, view, source=src_label, sample_limit=sample_limit)

    # ------------------------------------------------------------------ export
    def export(self, sql: str, output_path: str | Path, *, fmt: str = "csv",
               params: Sequence[Any] | None = None, csv_header: bool = True,
               csv_delimiter: str = ",", json_array: bool = True, compression: str = "zstd",
               row_group_size: int = 122_880, excel_sheet: str = "results",
               read_only: bool | None = None, variables: Mapping[str, str] | None = None) -> int:
        """Export a read-only query to CSV, JSON, Parquet, or Excel. Streams; returns row count."""
        from .export import export_query
        return export_query(self, sql, output_path, fmt=fmt, params=params, csv_header=csv_header,
                            csv_delimiter=csv_delimiter, json_array=json_array, compression=compression,
                            row_group_size=row_group_size, excel_sheet=excel_sheet, read_only=read_only,
                            variables=variables)

    # ------------------------------------------------------------------- close
    def close(self) -> None:
        with self._lock:
            self._conn.close()
            for tmp in self._temp_files:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            self._temp_files.clear()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _safe_ident(name: str) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in name)
    if not cleaned or cleaned[0].isdigit():
        cleaned = "_" + cleaned
    return cleaned


def _quote_ident(name: str) -> str:
    """Quote an arbitrary column name for SQL (``a b`` -> ``"a b"``)."""
    return '"' + str(name).replace('"', '""') + '"'


def _minmax_expr(column: str, type_name: str) -> tuple[str, str]:
    """Native min/max for ordered types, string min/max for everything else."""
    t = (type_name or "").upper()
    ordered = ("INT", "DECIMAL", "DOUBLE", "FLOAT", "REAL", "DATE", "TIME", "BOOL", "HUGEINT")
    if any(k in t for k in ordered) and "INTERVAL" not in t:
        return f"min({column})::VARCHAR", f"max({column})::VARCHAR"
    return (f"min(try_cast({column} AS VARCHAR))", f"max(try_cast({column} AS VARCHAR))")


def _sql_lit(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _looks_like_jsonl_path(path: str) -> bool:
    p = path.lower()
    return p.endswith((".jsonl", ".ndjson", ".json.gz", ".jsonl.gz", ".ndjson.gz")) or ".jsonl" in p


def _is_jsonl_fmt(opts: JsonRelationOptions, source: str | Sequence[str]) -> bool:
    if opts.format == JsonFormat.JSONL:
        return True
    if opts.format != JsonFormat.AUTO:
        return False
    first = source if isinstance(source, str) else (source[0] if source else "")
    return _looks_like_jsonl_path(first)


def _is_json_input_error(msg: str) -> bool:
    lowered = msg.lower()
    return ("malformed json" in lowered or "parse error" in lowered
            or "json transform error" in lowered or "recursion depth" in lowered)


def _friendly_json_error(msg: str) -> str:
    base = msg.strip()
    if "JSON transform error" in msg:
        hint = (
            "\nHint: a JSON object/record has duplicate keys or a field whose type "
            "changes between records (for example a number and an object). "
            "Fix the duplicate fields, or load the file with permissive mode to "
            "skip malformed records."
        )
    else:
        hint = (
            "\nHint: run `rakedb explore <path>` to inspect schema, verify the file is valid "
            "JSON/JSONL, or use permissive mode (default) to skip malformed records. "
            "Use `rakedb query --strict` to require every record to be valid."
        )
    return base + hint


def _friendly_parser_error(msg: str) -> str:
    hint = ""
    if "Empty subscript" in msg or "[]" in msg:
        hint = (
            "\nHint: `col[]` is display notation, not SQL. Use UNNEST(col) in FROM, "
            "index with col[1] (DuckDB lists are 1-based), or list_transform(col, x -> ...). "
            "Clicking a field in the Schema pane inserts a valid expression."
        )
    return f"SQL parse error: {msg}{hint}"


def _friendly_binder_error(msg: str) -> str:
    hint = ""
    if "not found in FROM clause" in msg or "Referenced column" in msg:
        hint = "\nHint: run `rakedb explore <path>` to see available columns/nested fields; check spelling/case."
    return msg + hint





