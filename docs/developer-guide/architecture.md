# Architecture

rakeDB is a single Python package with a shared engine core and three front ends.

## Layers

```
+--------------------------------------------------------------+
| CLI (Typer + Rich)      Web (FastAPI + HTMX + CodeMirror)     |
+--------------------------------------------------------------+
| audit  pii  config  logging  maintenance  jsonpreview          |
+--------------------------------------------------------------+
| converter/  (JSON/JSONL -> partitioned Parquet + scheduler)   |
+--------------------------------------------------------------+
| catalog/    (SQLite: files, schemas, partitions, conversions, |
|              saved sources, saved queries)                    |
+--------------------------------------------------------------+
| engine/     (DuckDBEngine, schema, nested/UNNEST, macros,     |
|              JSON I/O, JSON map, export, pagination)          |
+--------------------------------------------------------------+
| sources/    (local + SFTP + HTTP adapters, URI resolution,     |
|              cache, staging, credentials)                     |
+--------------------------------------------------------------+
        DuckDB (embedded, vectorized, read-only sources)
```

## Key components

### `rakedb.engine.engine.DuckDBEngine`

Owns one DuckDB connection. Public surface:

- `query(sql, params=None, *, read_only=None, max_rows=None, timeout_seconds=None, variables=None)`
- `query_json(source, sql="SELECT * FROM {source}", ...)`
- `query_files(files, sql, ...)`, `query_per_file(source, sql, ...)`
- `stream(sql, ...)`, `explain(sql, ...)`, `profile(sql, ...)`
- `export(sql, output_path, fmt=...)`
- `create_view(name, source, ...)`, `describe_json(source, ...)`
- `json_relation_sql(source, ...)`
- `create_macros(definitions)`, `apply_variables(vars)`
- `list_functions()`, `session_settings()`, `session_info()`
- `interrupt()`, `cancel()`, `close()`

Read-only validation happens in `_reject_non_readonly` before execution. Errors
are translated into the `rakedb.exceptions` hierarchy.

### `rakedb.sources`

Adapters implement `SourceAdapter` (`list_files`, `read_bytes`, `download`):
`LocalSource`, `SftpSource`, `HttpSource`. `resolve.resolve_source_uri` dispatches
by URI scheme. `CacheManager` indexes downloaded files, evicts by LRU/age, and
holds leases. `RemoteFileStream` downloads bounded windows. `staging` converts
windows to Parquet.

### `rakedb.catalog.Catalog`

Thin SQLite wrapper (one connection, `RLock`, WAL). Tables: `files`, `schemas`,
`partitions`, `conversions`, `sources`, `saved_queries`.

### `rakedb.converter`

`convert_path` / `convert_paths` copy a JSON relation to Hive-partitioned
Parquet; `ConversionScheduler` runs periodic conversions.

### `rakedb.web.app.create_app`

Builds the FastAPI app: routes, auth dependency, audit, masker, run registry,
listing cache, ephemeral credentials, templates and static assets. The module also
exposes `run()` for the `rakedb-web` entry point.

### Cross-cutting

`config` (YAML + env), `logging` (structlog + scrubbing), `audit` (JSONL),
`pii` (output masking), `maintenance` (storage areas), `jsonpreview` (bounded tree).

## Query lifecycle

```
request
 -> validate source (allowlist)
 -> bind source to view (local discovery / remote resolve / staging)
 -> validate SQL is read-only
 -> optional COUNT for pagination
 -> execute with fetchmany(max_rows)
 -> optional PII masking
 -> render / export
 -> audit record
```

Cancellation: the run registry holds a cancel event and the engine; `interrupt()`
sets the flag and calls DuckDB's `conn.interrupt()`. Timeouts use a separate
interrupt-only timer so they are reported as timeouts, not user cancels.

## Concurrency model

- The web app runs synchronous endpoints in the ASGI thread pool; each request has
  its own engine and DuckDB connection.
- Shared state in the app closure is guarded by locks (`runs_lock`,
  `listing_lock`, `credentials_lock`).
- `DuckDBEngine` serializes access to its connection with an `RLock`; interrupt
  is callable from another thread without the lock.
- Cache leases prevent eviction while a query is reading a cached file.
- The catalog and audit log are safe across processes/threads (SQLite WAL +
  busy timeout, audit lock + atomic replace).

## Storage layout

| Store | Location | Purpose |
|---|---|---|
| DuckDB | in-memory per engine | query execution |
| SQLite catalog | `~/.rakedb/catalog.db` | metadata and saved items |
| cache | `~/.rakedb/cache` | downloaded remote files |
| staging | `~/.rakedb/staging` | compact Parquet |
| temp | `~/.rakedb/tmp` | DuckDB spill, JSON-map cache, cleaned JSONL |
| audit | `~/.rakedb/audit/audit.jsonl` | append-only log |

## Design decisions and trade-offs

- **Embedded DuckDB**: no service to run, but one process does all the work; very
  large queries are bounded by the machine.
- **One engine per web request**: simple isolation; connections are cheap but
  planning is repeated per request.
- **Sources resolved in the engine via an injected resolver**: keeps SFTP/HTTP out
  of the core while allowing the CLI and web to share it.
- **Read-only validation**: protects against accidental writes, at the cost of
  rejecting `PIVOT` (classified as a multi-statement type by DuckDB).
- **File-based catalog/audit**: simple and inspectable; SQLite and JSONL are the
  only persistence dependencies.
