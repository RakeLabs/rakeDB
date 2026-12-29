# Introduction

**rakeDB** is a SQL workbench for data that comes as files rather than as a database:
large nested JSON/JSONL documents, CSV/TSV exports and Parquet datasets. It runs
entirely on your machine, queries with [DuckDB](https://duckdb.org), and offers a
CLI, a Python API and a browser UI.

It is designed for analysts and engineers who replace `jq`, spreadsheet sampling
and ad-hoc scripts with real SQL over dumps, API responses, logs and exports - and
for operators who need to pull the same data from SFTP or HTTP and keep an audit
trail.

## What it does

- **Reads many shapes**: JSON, JSONL/NDJSON, JSON arrays, single objects,
  id-keyed JSON maps, CSV/TSV (optionally gzip/zstd) and Parquet. Directories and
  globs may mix formats; schemas are unioned by column name.
- **Queries with full DuckDB SQL**: joins, CTEs, window functions, aggregates,
  JSON functions, array functions and `UNNEST` - while remaining read-only.
- **Works with local, SFTP and HTTP(S) sources**, including `file://` URIs and
  `?date=&pattern=&recursive=` listing options.
- **Streams and stays bounded**: windowed remote downloads, per-file execution,
  server-side pagination and staging to Parquet for selections larger than disk.
- **Exports** results to CSV, JSON, Parquet and Excel, and converts JSON dumps to
  Hive-partitioned Parquet.
- **Keeps an audit trail**: append-only JSONL with query text, source, duration,
  rows and status; secrets and credentials are never written.
- **Optionally masks PII** in output and exports.
- **Is safe by default**: read-only SQL validation, read-only sources, no plaintext
  secrets in config, authentication required before binding beyond localhost.

## Design principles

1. **Local-first** - no server or database service; DuckDB is embedded.
2. **Never load everything into memory** - DuckDB scans, Python only receives
   bounded batches.
3. **Read-only** - user SQL cannot mutate sources or the engine's state.
4. **Explicit over magic** - sources are discovered, schemas are inferred and
   reported, never assumed.
5. **One core, several faces** - CLI, web and library share `DuckDBEngine`.

## Who it is for

- Data analysts exploring large JSON/CSV dumps.
- Backend and data engineers building pipelines around file-based data.
- Support and operations teams pulling dumps from SFTP and querying them.
- Developers embedding DuckDB-based querying in their own tools.

## Requirements

Python 3.12 or newer on Windows, Linux or macOS. See
[Installation](installation.md).

## Where to go next

- [Installation](installation.md)
- [Quick start](quick-start.md)
- [Core concepts](../user-guide/overview.md)
- [SQL guide](../sql-guide/introduction.md)
