"""Convert hot dumps to partitioned Parquet in the background for faster repeated queries.

Layout (Hive-style partitioning)::

    <output>/dt=2026-12-05/<file>.parquet
    <output>/dt=2026-12-05/...  (one or more row-groups)

Query back with ``read_parquet('<output>/**/*.parquet', hive_partitioning=true)``.

Source dumps are treated as read-only; output is a separate directory.
Streaming via DuckDB COPY; multi-GB inputs are not loaded into Python memory.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import duckdb

from ..config import ConverterConfig, JsonConfig
from ..engine.jsonio import JsonFormat, JsonMode, sniff_format
from ..exceptions import ConversionError, SourceNotFoundError

if TYPE_CHECKING:
    from ..catalog import Catalog

_DATE_RE_DEFAULT = re.compile(r"(\d{4}-\d{2}-\d{2})")
_UNKNOWN_DATE = "unknown"


@dataclass
class ConversionResult:
    source_path: str
    output_path: str
    rows_in: int
    rows_out: int
    partitions: list[str]
    duration_seconds: float
    partitioned: bool
    status: str = "done"
    error: str | None = None


@dataclass
class _BackgroundHandle:
    futures: list[Future] = field(default_factory=list)

    def wait(self, timeout: float | None = None) -> list[ConversionResult]:
        return [f.result(timeout=timeout) for f in self.futures]


def _safe_stem(p: Path) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", p.stem)


def _extract_date(source: Path, *, date_source: str, date_regex: str, record_date_field: str,
                  fallback_date: str) -> str:
    rx = re.compile(date_regex) if date_regex else _DATE_RE_DEFAULT
    if date_source == "filename":
        m = rx.search(source.name) or rx.search(str(source))
        if m:
            return m.group(1)
    elif date_source == "mtime":
        return time.strftime("%Y-%m-%d", time.gmtime(source.stat().st_mtime))
    # record-based handled by SQL; default fallback
    return fallback_date or _UNKNOWN_DATE


def convert_path(source: str | Path, output_dir: str | Path, *, converter_config: ConverterConfig | None = None,
                 json_config: JsonConfig | None = None, catalog: Catalog | None = None,
                 fmt: JsonFormat | None = None, mode: JsonMode | None = None,
                 table_name: str | None = None,
                 connection: duckdb.DuckDBPyConnection | None = None) -> ConversionResult:
    """Convert a single JSON/JSONL/CSV file to partitioned Parquet.

    ``connection`` lets a caller batch many files over one DuckDB connection
    (remote staging); the connection is not closed here.
    """
    cfg = converter_config or ConverterConfig()
    src = Path(source).expanduser()
    if not src.is_file():
        raise SourceNotFoundError(f"Source dump not found: {src}")
    out = Path(output_dir).expanduser()
    out.mkdir(parents=True, exist_ok=True)

    started = time.perf_counter()
    conv_id: int | None = None
    if catalog is not None:
        conv_id = catalog.start_conversion(str(src), str(out), partitioned=cfg.partition_by_date)

    owns_conn = connection is None
    conn = connection or duckdb.connect()
    cleaned_path: Path | None = None
    try:
        conn.execute("SET TimeZone='UTC'")
        from ..sources.local import is_csv_file
        detected_fmt = fmt or (JsonFormat.AUTO if is_csv_file(src.name) else sniff_format(src))
        jmode = mode or JsonMode.coerce((json_config or JsonConfig()).mode)
        reader, cleaned_path = _reader_sql(conn, src, detected_fmt, jmode, json_config)

        _row = conn.execute(f"SELECT COUNT(*) FROM {reader}").fetchone()
        rows_in = int(_row[0]) if _row else 0

        stem = _safe_stem(src)
        # per-source subdirectory to avoid collisions across inputs (unique even for same stem)
        if table_name:
            target_subdir = out
        else:
            import hashlib
            tag = hashlib.md5(str(src.resolve()).encode("utf-8")).hexdigest()[:8]
            target_subdir = out / f"{stem}_{tag}"
        target_subdir.mkdir(parents=True, exist_ok=True)

        select_cols = "*"
        partition_clause = ""
        if cfg.partition_by_date:
            date_value = _extract_date(src, date_source=cfg.date_source, date_regex=cfg.date_regex,
                                       record_date_field=cfg.record_date_field, fallback_date=cfg.fallback_date)
            part_col = _safe_ident(cfg.date_column or "dt")
            if cfg.date_source == "record" and cfg.record_date_field:
                field = _field_expr(cfg.record_date_field)
                date_expr = f"COALESCE(strftime(TRY_CAST({field} AS TIMESTAMP), '%Y-%m-%d'), {_sql_str(cfg.fallback_date or _UNKNOWN_DATE)})"
            else:
                date_expr = _sql_str(date_value)
            select_cols = f"*, {date_expr} AS {part_col}"
            partition_clause = f", PARTITION_BY ({part_col})"

        copy_target = target_subdir if partition_clause else target_subdir / "data.parquet"
        target = str(copy_target).replace("'", "''")
        sql = (
            f"COPY (SELECT {select_cols} FROM {reader}) TO '{target}' "
            f"(FORMAT PARQUET, COMPRESSION {_sql_str(cfg.compression)}, ROW_GROUP_SIZE {int(cfg.row_group_size)}, OVERWRITE_OR_IGNORE true{partition_clause})"
        )
        conn.execute(sql)

        partitions = sorted({str(p.parent) for p in target_subdir.rglob('*.parquet')})
        rows_out = _count_parquet(str(target_subdir))
        duration = time.perf_counter() - started
        result = ConversionResult(source_path=str(src), output_path=str(target_subdir), rows_in=rows_in,
                                  rows_out=rows_out, partitions=partitions, duration_seconds=duration,
                                  partitioned=cfg.partition_by_date)
        if catalog is not None:
            if conv_id is not None:
                catalog.finish_conversion(conv_id, status="done", rows_in=rows_in, rows_out=rows_out)
            for part in partitions:
                catalog.record_partition(_partition_record(part, str(src), target_subdir))
        return result
    except Exception as exc:
        if catalog is not None and conv_id is not None:
            catalog.finish_conversion(conv_id, status="failed", error=str(exc))
        if isinstance(exc, ConversionError):
            raise
        raise ConversionError(f"Failed to convert {src}: {exc}") from exc
    finally:
        if owns_conn:
            conn.close()
        if cleaned_path is not None:
            try:
                cleaned_path.unlink(missing_ok=True)
            except OSError:
                pass


def convert_paths(sources: Sequence[str | Path], output_dir: str | Path, *, converter_config: ConverterConfig | None = None,
                  json_config: JsonConfig | None = None, catalog: Catalog | None = None,
                  background: bool = False, progress: Callable[[ConversionResult], None] | None = None,
                  max_concurrent_files: int | None = None) -> list[ConversionResult] | _BackgroundHandle:
    """Convert many files. ``background=True`` returns a handle immediately (runs in a thread pool)."""
    cfg = converter_config or ConverterConfig()
    concurrency = max_concurrent_files or cfg.max_concurrent_files
    srcs = list(sources)

    def _one(s: str | Path) -> ConversionResult:
        res = convert_path(s, output_dir, converter_config=cfg, json_config=json_config, catalog=catalog)
        if progress:
            progress(res)
        return res

    if background:
        executor = ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="rakedb-convert")
        handle = _BackgroundHandle()
        handle.futures = [executor.submit(_one, s) for s in srcs]
        # don't shutdown(wait=True); caller waits on handle. Keep executor alive via closure.
        threading.Thread(target=lambda: executor.shutdown(wait=True), daemon=True).start()
        return handle

    if concurrency > 1 and len(srcs) > 1:
        with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="rakedb-convert") as executor:
            return list(executor.map(_one, srcs))
    return [_one(s) for s in srcs]


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _reader_sql(conn: duckdb.DuckDBPyConnection, src: Path, fmt: JsonFormat, mode: JsonMode,
                json_config: JsonConfig | None) -> tuple[str, Path | None]:
    """Build a streaming reader for one file. Returns (sql, temp_cleaned_path_or_None)."""
    import tempfile
    import uuid

    from ..engine.engine import clean_jsonl_native

    jc = json_config or JsonConfig()
    path = str(src).replace("'", "''")
    from ..sources.local import is_csv_file
    if is_csv_file(src.name):
        csv_args = [f"'{path}'", "union_by_name=true", "sample_size=20480"]
        if mode == JsonMode.PERMISSIVE:
            csv_args.append("ignore_errors=true")
        return f"read_csv_auto({', '.join(csv_args)})", None
    fmt_arg = "" if fmt in (JsonFormat.AUTO, JsonFormat.OBJECT) else f", format='{fmt.duckdb_format}'"
    base_args = [
        f"'{path}'{fmt_arg}", "union_by_name=true",
        f"maximum_object_size={int(getattr(jc, 'maximum_object_size_bytes', 67108864))}", "sample_size=20480",
        f"case_insensitive_keys={'true' if jc.case_insensitive_keys else 'false'}",
    ]
    permissive = mode == JsonMode.PERMISSIVE and fmt == JsonFormat.JSONL
    if not permissive:
        return f"read_json({', '.join(base_args)})", None

    direct = f"read_json({', '.join(base_args + ['ignore_errors=true'])})"
    try:
        cols = [r[0] for r in conn.execute(f"DESCRIBE SELECT * FROM {direct}").fetchall()]
    except duckdb.Error:
        cols = []
    if cols and cols != ["json"]:
        not_all_null = "NOT (" + " AND ".join(
            f'"{c.replace(chr(34), chr(34) * 2)}" IS NULL' for c in cols) + ")"
        return f"(SELECT * FROM {direct} WHERE {not_all_null})", None

    # trailing commas / all-malformed: pre-clean to temp JSONL (vectorized, streaming)
    tmp_dir = Path(tempfile.gettempdir()) / "rakedb_clean"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    cleaned = tmp_dir / f"rakedb_convert_{uuid.uuid4().hex}.jsonl"
    try:
        clean_jsonl_native(conn, [str(src)], cleaned)
    except duckdb.Error:
        from ..engine.jsonio import prepare_jsonl
        prepare_jsonl([str(src)], cleaned, max_rejects_kept=jc.max_rejects_kept)
    cleaned_lit = str(cleaned).replace("'", "''")
    args = [f"'{cleaned_lit}', format='newline_delimited'", "union_by_name=true",
            f"maximum_object_size={int(getattr(jc, 'maximum_object_size_bytes', 67108864))}", "sample_size=20480"]
    return f"read_json({', '.join(args)})", cleaned


def _count_parquet(target: str) -> int:
    conn = duckdb.connect()
    try:
        _row0 = conn.execute(f"SELECT COUNT(*) FROM read_parquet('{target}/**/*.parquet', hive_partitioning=true)").fetchone()
        return int(_row0[0]) if _row0 else 0
    except duckdb.Error:
        return 0
    finally:
        conn.close()


def _sql_str(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _safe_ident(name: str) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in name)
    if not cleaned or cleaned[0].isdigit():
        cleaned = "_" + cleaned
    return cleaned


def _field_expr(name: str) -> str:
    """Build a quoted SQL field reference; supports nested ``a.b`` struct paths."""
    parts = [p for p in str(name).split(".") if p]
    if not parts:
        return _safe_ident(name)
    return ".".join('"' + p.replace('"', '""') + '"' for p in parts)


def _partition_record(part_dir: str, source: str, target_subdir: Path):
    from ..catalog import PartitionRecord
    partition: dict = {}
    for piece in Path(part_dir).parts:
        if "=" in piece:
            k, v = piece.split("=", 1)
            partition[k] = v
    return PartitionRecord(parquet_path=part_dir, source_path=source, partition=partition, row_count=None)



