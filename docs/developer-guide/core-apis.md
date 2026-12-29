# Core APIs

Everything below is importable from `rakedb` subpackages and is what the CLI and
web app use internally.

## Engine

```python
from rakedb.engine import DuckDBEngine, JsonMode
from rakedb.engine.engine import JsonRelationOptions
```

### `DuckDBEngine(engine_config=None, json_config=None, *, database=":memory:", read_only=True, temp_directory=None, remote_resolver=None)`

Context manager (`with DuckDBEngine() as engine:`). `close()` always releases the
connection and temp files.

```python
with DuckDBEngine() as engine:
    result = engine.query("SELECT 42 AS answer")
```

### `engine.query(sql, params=None, *, read_only=None, max_rows=None, timeout_seconds=None, variables=None) -> QueryResult`

Executes read-only SQL. `params` are bound values (`?` placeholders). `variables`
are session variables for `getvariable()`.

```python
res = engine.query("SELECT ? AS v", params=["hello"])
res.columns, res.rows, res.column_types, res.duration_seconds, res.truncated
```

`QueryResult` fields: `columns`, `rows`, `duration_seconds`, `row_count`,
`truncated`, `statement_type`, `sql`, `column_types`.

### `engine.query_json(source, sql="SELECT * FROM {source}", *, options=None, params=None, max_rows=None, timeout_seconds=None) -> QueryResult`

Binds `source` to a temp view and replaces `{source}` / `{src}` in `sql`.

```python
engine.query_json("/data/dumps", "SELECT count(*) FROM {source}")
```

### `engine.query_files(files, sql, *, max_rows=None, timeout_seconds=None, variables=None)`

Binds an explicit list of files as `src`.

### `engine.query_per_file(source, sql, *, include_file=True, max_rows=None, stop_on_error=False, progress=None, variables=None, files=None, total_files=None, on_file_done=None, cancel_event=None) -> PerFileQueryResult`

Runs `sql` once per file. Fields: `columns`, `rows`, `files_total`, `files_ok`,
`files_failed`, `errors`, `duration_seconds`, `truncated`. `errors` entries are
`{"file": ..., "error": ...}`.

### `engine.stream(sql, params=None, *, batch_size=2048, read_only=None, variables=None) -> Iterator[StreamBatch]`

Bounded batches (`StreamBatch.columns`, `.rows`). Use for results larger than
memory.

### `engine.explain(sql, *, analyze=False, variables=None) -> str`

### `engine.profile(sql, *, variables=None, max_columns=200, top_values_seconds=15.0) -> dict`

Per-column statistics for the full result.

### `engine.export(sql, output_path, *, fmt="csv", ... ) -> int`

Streaming export to CSV/JSON/Parquet/Excel; returns the row count.

### `engine.create_view(view_name, source, *, options=None, where=None, order_by=None)`

### `engine.describe_json(source, *, options=None, sample_limit=50) -> SourceSchema`

`SourceSchema` fields: `source`, `columns` (`ColumnInfo`), `nested_fields`
(`FieldNode`), `row_count_estimate`, `sample_rows`; `to_dict()` gives the JSON
used by `GET /schema.json`.

### `engine.json_relation_sql(source, *, options=None) -> str`

Returns the DuckDB relation SQL (`read_json_auto(...)`, `read_csv_auto(...)`,
`read_parquet(...)` or a union) without executing it.

### `JsonRelationOptions`

```python
JsonRelationOptions(format=..., mode=JsonMode.PERMISSIVE, union_by_name=True,
                    null_padding=True, filename=False, hive_partitioning=False,
                    sample_size=None, maximum_object_size_bytes=None,
                    case_insensitive_keys=True, extra_sources=[])
```

## Configuration

```python
from rakedb.config import RakeDBConfig, load_config

cfg = load_config()                 # YAML + env
cfg = load_config("path/to.yaml")
cfg.web.port, cfg.engine.memory_limit, cfg.cache_dir
```

Dataclasses: `RakeDBConfig`, `EngineConfig`, `JsonConfig`, `CacheConfig`,
`SftpConfig`, `HttpConfig`, `ConverterConfig`, `AuditConfig`, `PiiConfig`,
`WebConfig`.

## Sources

```python
from rakedb.sources import (
    CacheManager, LocalSource, SftpSource, HttpSource,
    RemoteFileStream, SftpCredentials, resolve_source_uri, stage_remote_source,
)
```

- `LocalSource().list_files(path, recursive=True, pattern=None, date=None)`
- `CacheManager(cache_dir, cache_config)` - `is_unchanged`, `store`, `pin`,
  `unpin`, `discard`, `evict`, `flush`, `ensure_free_space`.
- `resolve_source_uri(uri, cache=..., mode="direct|auto|stage", ...)` returns a
  selection with `local_paths` / `local_directory`.
- `RemoteFileStream(uri, cache=..., cancel_event=...)` - `open()`, `batches()`,
  `release()`, `close()`.

## Catalog

```python
from rakedb.catalog import Catalog, SavedSource, SavedQuery

cat = Catalog(cfg.catalog_file)
cat.save_source(SavedSource(name="dumps", kind="local", config={"path": "/data"}))
cat.save_query(SavedQuery(name="daily", sql="SELECT count(*) FROM src", folder="ops"))
cat.list_sources(); cat.list_queries(); cat.delete_source(1); cat.close()
```

## Audit and PII

```python
from rakedb.audit import AuditLog
from rakedb.pii import PiiMasker

audit = AuditLog(cfg.audit, cfg.audit_dir)
audit.record(event="query", sql="SELECT 1", status="ok", user="me")
audit.tail(20); audit.prune_history(before=...); audit.delete_history({"id"}); audit.clear_history()

masker = PiiMasker(cfg.pii)
masker.mask_table(["customer_id"], [["251711234567"]]); masker.mask_obj({...}); masker.mask_text("...")
```

## Converter

```python
from rakedb.converter import convert_path, convert_paths

res = convert_path("dumps.jsonl", "./pq")
res.rows_in, res.rows_out, res.output_directory
convert_paths(["a.jsonl", "b.jsonl"], "./pq", max_concurrent_files=2)
```

## Web app

```python
from rakedb.web.app import create_app, run
from rakedb.config import load_config

app = create_app(load_config())     # FastAPI instance (for uvicorn / TestClient)
run(host="127.0.0.1", port=8099)     # or `rakedb web`
```

## Errors

```python
from rakedb.exceptions import RakeDBError, SourceNotFoundError, EngineError, QueryCancelledError

try:
    engine.query_json("/missing", "SELECT * FROM {source}")
except SourceNotFoundError as exc:
    print(exc)
```

See [Error reference](../reference/error-reference.md).
