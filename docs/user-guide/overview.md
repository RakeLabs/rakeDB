# User Guide Overview

This page explains the concepts you need before using rakeDB; the following pages
walk through each workflow.

## Core concepts

### Source

A **source** is whatever you point rakeDB at: a file, a folder, a glob, several
paths, or a remote URI (`sftp://`, `http(s)://`, `file://`). A source can also carry
listing options:

```
/data/dumps?date=2026-12-05&pattern=*.jsonl&recursive=true
```

### `src` view

When you run a query with `--source` (CLI), the Source field (web) or
`query_json()` (Python), rakeDB creates a temporary view named `src` over the
source. Your SQL then uses `src` like a table:

```sql
SELECT * FROM src LIMIT 10;
```

`source` is an alias for the same view in the web editor.

### Formats and schema inference

rakeDB detects JSON, JSONL, JSON arrays, single JSON objects, JSON map documents,
CSV/TSV and Parquet per file. Different files may have different schemas; columns
are unioned by name. The inferred schema is shown by `rakedb explore`,
`rakedb scan`, the Schema page or `GET /schema.json`.

### Read-only

User SQL is validated before execution: only read-only statements (SELECT, VALUES,
EXPLAIN, DESCRIBE, SHOW, safe PRAGMA) are allowed. Sources are never written to.

### Cache and staging

Remote files are downloaded into `~/.rakedb/cache`. For very large selections the
engine can **stage** windows as compact Parquet (`~/.rakedb/staging`) and delete the
raw files as it goes, so the selection never has to fit on disk at once.

### Per-file mode

Instead of one query over all files, per-file mode runs your SQL once per file and
tags each row with `_rakedb_file`. Aggregates become per-file values. Use it for
isolated failures or file-level reports.

### Runs, history and audit

Every query is written to the audit log (`~/.rakedb/audit/audit.jsonl`). The web
editor also tracks a running query by run id so you can leave the page and come
back, and so **Stop** can cancel it.

## The three faces

| Face | Entry point | Best for |
|---|---|---|
| CLI | `rakedb` | scripting, automation, quick checks |
| Web UI | `rakedb web` | exploring files, composing SQL, browsing results |
| Python API | `from rakedb.engine import DuckDBEngine` | embedding in applications and pipelines |

## A first end-to-end flow

1. `rakedb doctor` - verify the environment.
2. `rakedb explore <path>` - see the schema.
3. `rakedb query "SELECT ... FROM src" -s <path>` - query.
4. `rakedb convert <path> -o ./parquet` - make repeated queries fast.
5. `rakedb web` - do the same interactively.

## Next

- [Working with files](working-with-files.md)
- [Data sources](data-sources.md)
- [Querying data](querying-data.md)
- [SQL guide](../sql-guide/introduction.md)
