# Working with Files and Directories

rakeDB accepts a single file, a directory, a glob, or several paths separated by
commas (in the CLI/API) - plus optional listing options.

## Accepted path forms

| Form | Example |
|---|---|
| File | `/data/dumps/day1.jsonl` |
| Directory | `/data/dumps` (recursive by default) |
| Glob | `/data/dumps/**/*.json` |
| Multiple | `a.jsonl,b.jsonl` or a list in Python |
| Local URI | `file:///data/dumps` |
| Remote | `sftp://user@host/path`, `https://host/dumps/` |

On Windows both `C:\data\dumps` and `C:/data/dumps` work.

## Listing options

Append a query string to a local path, SFTP URI or HTTP URL:

```
/data/dumps?pattern=*.jsonl&date=2026-12-05&recursive=false
```

| Option | Meaning |
|---|---|
| `pattern` | filename glob (matched against the name and the full path) |
| `date` | only files whose path or name contains this date string |
| `recursive` | `true`/`false` (default true for directories) |

The options are interpreted by rakeDB, not sent to the remote server. A `?` that
is part of a real filename glob (e.g. `file?.json`) is left alone.

## Supported file formats

| Format | Extensions | Notes |
|---|---|---|
| JSON | `.json` | object, array, concatenated values, JSON map |
| JSONL / NDJSON | `.jsonl`, `.ndjson` | one record per line; malformed lines skipped in permissive mode |
| CSV / TSV | `.csv`, `.tsv` | auto-detected header and delimiter |
| Parquet | `.parquet` | fastest for repeated queries |
| Compressed | `.json.gz`, `.jsonl.gz`, `.csv.gz`, `.json.zst`, ... | gzip/zstd handled by DuckDB readers |

Unrecognized extensions inside a directory are ignored; naming a file explicitly
still lets rakeDB try to read it.

## What discovery does

- A file is used as-is.
- A directory is walked (recursively unless `recursive=false`) and only queryable
  files are kept.
- A glob is expanded, then filtered by supported format, `pattern` and `date`.
- An exact filename pattern resolves that file directly instead of walking a huge
  tree.
- A path that matches nothing raises a clear `SourceNotFoundError`.

## Examples

```bash
# One file
rakedb query "SELECT * FROM src LIMIT 5" -s /data/day1.jsonl

# A folder, recursively
rakedb query "SELECT count(*) FROM src" -s /data/dumps

# Only one day, only JSONL
rakedb query "SELECT count(*) FROM src" -s "/data/dumps?date=2026-12-05&pattern=*.jsonl"

# Top level only
rakedb query "SELECT count(*) FROM src" -s "/data/dumps?recursive=false"

# Several explicit files
rakedb query "SELECT count(*) FROM src" -s "a.jsonl,b.jsonl"
```

Python:

```python
engine = DuckDBEngine()
engine.query_json(["/data/a.jsonl", "/data/b.jsonl"], "SELECT count(*) FROM {source}")
```

## Practical advice

- Prefer a directory + `pattern`/`date` over `dir/**/*` when the tree is huge: an
  exact pattern avoids walking it at all.
- Quote globs in your shell so rakeDB (not the shell) expands them.
- Convert recurring sources to Parquet - typically 10x faster and ~8x smaller.
- Source files are opened read-only and never modified.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `Glob pattern matched no files` | wrong directory or pattern; check quoting |
| `No JSON/JSONL files found under directory` | no supported files, or filters too narrow |
| A file is ignored | extension not recognized; name it explicitly or rename |
| Slow discovery | huge tree + wildcard; use a more specific path/pattern |

See [Troubleshooting](troubleshooting.md).
