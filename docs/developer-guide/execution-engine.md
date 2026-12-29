# Execution Engine and Query Lifecycle

This page explains what happens inside `DuckDBEngine` between receiving SQL and
returning rows.

## 1. Entry points

`query()` is the base primitive. `query_json()`, `query_files()`,
`query_per_file()` and `stream()` all funnel into it (per-file loops over files).

## 2. Source binding

### `expand_sources(source)`

- A `scheme://` string (sftp, http, file) is kept for the resolver.
- A local path with `?pattern=&date=&recursive=` options is split first.
- Globs are expanded (`glob.glob(..., recursive=True)`) and filtered.
- Directories go through `discover_source_files`, which filters names before
  stat'ing them (an exact filename resolves directly).
- A single file passes through.
- Nothing matched -> `SourceNotFoundError`.

### `json_relation_sql(source)`

1. `expand_sources` then `_resolve_remote_sources` (sftp/http via the injected
   `remote_resolver`, which caches to local files).
2. Group files by detected format: JSON/JSONL, CSV/TSV, Parquet.
3. JSON groups are further grouped by individually sniffed format
   (`JSONL`, `ARRAY`, `OBJECT`, `AUTO`), then joined with `UNION ALL BY NAME`.
4. Large CSV groups infer one explicit schema and bind with `auto_detect=false`.
5. Returns relation SQL such as `read_json_auto(...)` or a union.

### `create_view(name, source)`

- Wraps the relation in `CREATE OR REPLACE TEMP VIEW`.
- For single-file permissive JSONL it drops all-null (malformed) rows using
  quoted column identifiers.

## 3. Validation

`_reject_non_readonly(sql)`:

- Parse with `duckdb.extract_statements`.
- Every statement's type must be in SELECT/EXPLAIN/PRAGMA/RELATION/LOGICAL_PLAN/
  VALUES/SHOW/DESCRIBE.
- PRAGMA must be read-only (no assignment, no mutating names).
- Raises `ReadOnlyViolationError` with the offending statement snippet.

## 4. Execution

`query()`:

1. Validate (unless `read_only=False`).
2. Take the engine lock.
3. If the engine was cancelled, raise `QueryCancelledError` immediately.
4. Start an interrupt-only timer when a timeout is configured.
5. Apply variables (`SET VARIABLE name = literal`; values are rendered as
   literals, never raw SQL).
6. `conn.execute(sql, params)`.
7. Read `cur.description` for columns/types.
8. `fetchmany(limit + 1)` to detect truncation, or `fetchall()` when unbounded.
9. Map DuckDB exceptions: interrupt -> cancel/timeout, invalid input -> JSON or
   engine error, catalog/binder/parser/IO -> friendly messages.
10. Cancel the timer and release the lock.

## 5. Cancellation and timeouts

- `interrupt()` sets `_cancelled` and calls `conn.interrupt()`.
- A timeout uses `_interrupt_only()` (no cancel flag), so an interrupted query
  reports `QueryTimeoutError`, while a user Stop reports `QueryCancelledError`.
- The cancel flag is sticky for the engine: once cancelled, later queries on that
  engine raise immediately. The web app creates a fresh engine per request.
- `query_per_file` accepts a `cancel_event` and checks it between files.
- Remote streaming/staging loops check the same event between windows.

## 6. Streaming

`stream()` yields `StreamBatch` objects from `fetchmany(batch_size)` while holding
the lock. The generator must be fully consumed or closed to release the lock.

## 7. Per-file execution

`query_per_file()`:

1. Obtain an iterator: the explicit `files` (possibly a `RemoteFileStream`) or
   `expand_sources(source)` resolved.
2. For each file:
   - check cancellation,
   - stop if the row cap is reached,
   - `create_view("src", [file])`,
   - `query(sql, max_rows=remaining)`,
   - merge columns by name (new columns are appended, old rows padded with NULL),
   - record errors and continue unless `stop_on_error`,
   - delete that file's temp artifacts, call `on_file_done` and `progress`.
3. Return `PerFileQueryResult`.

## 8. Pagination (web)

`engine.pagination`:

- `wrap_count(sql)` builds `SELECT count(*) FROM (<sql>)`.
- `wrap_query_for_page(sql, PageRequest)` applies LIMIT/OFFSET.
- The web route runs the count once (skipped for single-row aggregates), then the
  page query.

## 9. Web run registry

`create_app` keeps `runs[run_id] = {engine, cancel, started, progress}`:

- Registered before work starts, removed in `finally`.
- `/query/progress` reports phase/done/total/elapsed.
- `/query/cancel` sets the event, marks progress "cancelling", calls interrupt.
- Finished HTML is kept in `recent_results` (30 min, 8 entries, 2 MB each) for
  `/query/result` re-attachment.

## 10. Resource cleanup

- Engines are closed in `finally` (connection + temp files).
- Remote streams release leases and delete uncommitted downloads on failure.
- Export temp dirs are removed by a background task.
- The cache index is flushed at window/close boundaries, not per file.

## 11. Error mapping summary

| DuckDB error | rakeDB error |
|---|---|
| `InterruptException` + cancelled flag | `QueryCancelledError` |
| `InterruptException` + timer | `QueryTimeoutError` |
| `InvalidInputException` (JSON) | `JsonParseError` |
| `CatalogException` / `BinderException` / `ParserException` | `EngineError` (friendly text) |
| `IOException` | `EngineError` (I/O) |
| other `duckdb.Error` | `EngineError` |
