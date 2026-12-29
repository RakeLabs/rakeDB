# Architecture

rakeDB is a library + CLI + web app on top of an embedded DuckDB engine. No external database, no service. Single Python package `rakedb`.

## Layers

```
┌──────────────────────────────────────────────────────────────┐
│  CLI (Typer+Rich)        Web (FastAPI+HTMX+CodeMirror)       │
├──────────────────────────────────────────────────────────────┤
│  audit  pii  config  logging                                 │
├──────────────────────────────────────────────────────────────┤
│  converter/  (background JSON/JSONL -> partitioned Parquet)  │
├──────────────────────────────────────────────────────────────┤
│  catalog/  (SQLite: files, schemas, partitions, conversions) │
├──────────────────────────────────────────────────────────────┤
│  engine/  (DuckDBEngine, schema, nested/UNNEST, macros,      │
│           flexible JSON I/O, export, pagination, cancellation)│
├──────────────────────────────────────────────────────────────┤
│  sources/  (local + SFTP adapters, credentials, cache)       │
└──────────────────────────────────────────────────────────────┘
        DuckDB (vectorized, streaming, read-only sources)
```

## engine/

`DuckDBEngine` wraps a DuckDB connection. One in-memory database per engine; **user SQL cannot mutate source data** (sources are read-only files; read-only statement-type validation; no ATTACH/COPY/CREATE in user SQL). Registers nested UNNEST macros. Resource limits (`memory_limit`, `threads`, `temp_directory`, `max_expression_depth`, `statement_timeout_seconds`, `max_rows_returned`, `TimeZone=UTC`). Cancellation via `conn.interrupt()`. Timeout via `threading.Timer` + interrupt. Streaming `fetchmany`. `EXPLAIN`. Export (CSV/JSON/Parquet/Excel). `create_view` over JSON sources. Source relation builder (`read_json`/`read_json_auto`, format sniffing, `union_by_name`, `ignore_errors`, `maximum_object_size`, `sample_size`, `filename`, `hive_partitioning`).

**Schema inference** (`schema.py`): `DESCRIBE`, bounded sample, recursive merged nested-field tree, JSON-able output. **Nested helpers** (`nested.py`): `UNNEST`, field paths, table macros. **JSON I/O** (`jsonio.py`): JSONL/array/object/large-doc detection; strict/permissive; streaming line scan; malformed rejects; original preserved. **JSON map documents** (`jsonmap.py`): streaming flatten of id-keyed dumps with a type lattice, per-file and total budgets, and a disk cache. **Preview** (`jsonpreview.py`): bounded, breadth-first tree for the JSON Explorer. **Pagination** (`pagination.py`): server-side `LIMIT/OFFSET` + `COUNT`. **Masked export** (`masked.py`).

## sources/

`LocalSource`, `SftpSource` (Paramiko). `SftpCredentials` (resolved, non-serializable, redacted repr). `Credential` resolution: env / SSH agent / keyring / key file; **never plaintext config; never logged**. `CacheManager`: keyed store, unchanged detection (size+mtime/checksum), LRU + age eviction, atomic publish, **leases (`pin`/`unpin`) so eviction never deletes a file an active pull or query is reading**, free-space reserve (`cache.min_free_bytes`), and explicit `discard`. SFTP: key+password, known_hosts, strict host key, recursive, date, retries+backoff, `.part` resumable + atomic rename, size integrity (optional sha256), skip-unchanged.

Large remote selections never have to fit on disk. `RemoteFileStream` lists once, downloads a bounded window (`cache.stream_window_files` / `stream_window_bytes`), and releases each raw file after use. Stream mode binds one DuckDB relation per window (not per file) and infer a CSV group's schema once. `staging` converts each batch of `cache.staging_batch_files` downloaded files into one compact Parquet file and deletes the raw copies only after the Parquet batch is committed, with a resume manifest and journal, so a 5,000-file selection becomes tens of Parquet files. `resolve_source_uri(mode=direct|auto|stage)` chooses the path (auto compares the selection against free disk minus the reserve). `engine.query_per_file(..., files=...)` accepts the lazy stream so `--per-file` runs one file at a time. The web UI skips its pre-pagination `COUNT(*)` scan for ungrouped single-row aggregates (`SELECT count(*) ...`).

## catalog/

SQLite. `files`, `schemas`, `partitions`, `conversions`, `sources` and `saved_queries` (name, SQL, folder, tags; unique by name+folder). Conversion status tracked. Lightweight.

## converter/

`convert_path`/`convert_paths`. DuckDB `COPY ... TO ... (FORMAT PARQUET, PARTITION_BY (dt))`. Hive-style `dt=YYYY-MM-DD`. Background `ThreadPoolExecutor`. `ConversionScheduler`. Partitioned output queryable with `read_parquet(..., hive_partitioning=true)`. Source read-only.

## cli/

Typer app. `query`, `explore`, `pull`, `convert`, `export`, `catalog`, `audit`, `web`, `clean`, `doctor`, `version`. Rich tables + progress. read-only + audit + PII masking. 

## web/

FastAPI. Jinja2 + HTMX + CodeMirror, all assets vendored under `web/static/vendor` (no CDN, CSP `'self'`). Server-side pagination, read-only execution, optional HTTP Basic/bearer auth, CSRF origin checks, audit. Routes live in `web/app.py`; remote listing/resolution helpers in `web/remote_query.py`; templates are split into pages and HTMX fragments.

## Cross-cutting

`config.py` (YAML + `RAKEDB_*` env; reject plaintext secrets; derived paths). `logging.py` (structlog; scrub secrets). `audit.py` (append-only JSONL; scrub). `pii.py`. `exceptions.py`. `maintenance.py` (storage areas and guarded cache/staging/temp cleanup).

## Data flow (query)

CLI/web → `DuckDBEngine.query_json(source, sql)` → build `read_json*` relation → `create_view` → `_reject_non_readonly` → `conn.execute` → streaming → optional PII mask → render/export → **audit**. Never full-file into Python memory. Source untouched.

## Data flow (convert)

`convert_path` → sniff → `read_json*` permissive + drop malformed nulls → add `dt` → `COPY ... PARTITION_BY (dt)` → Parquet → catalog. Background.

## Data flow (SFTP)

`SftpSource.list_files` (recursive,date) → `CacheManager.is_unchanged` → `download` (resume+retry+integrity) → `cache.store` → local path → query.

For datasets larger than the local budget, the planner selects a mode:

* **direct** – pull the whole selection (fastest; refused up front if it would cross `cache.max_size_bytes` or the free-space reserve).
* **stage** – `RemoteFileStream` bounded window → converter to Parquet → publish → delete raw file → query the compact Parquet directory. Full SQL still works, including global `COUNT`/`GROUP BY`.
* **auto** – estimate the staged size against free disk and choose *direct* or *stage*.

Per-file queries (`--per-file`) over `sftp://` use the same bounded window and release each file as soon as its query finishes; the raw cache never holds the full selection.

See `docs/OPERATIONAL_SAFETY.md`, `docs/PERFORMANCE.md`.
