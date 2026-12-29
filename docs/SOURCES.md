# Sources: local, SFTP, HTTP/URL

rakeDB can query data from several source types. Remote sources are streamed into a local cache, then queried with DuckDB exactly like local files.

| kind | example | notes |
|---|---|---|
| local | `C:\dumps\2026-12-05` or `dumps/**/*.jsonl` | file, folder, glob, multiple; `?pattern=&date=&recursive=` options |
| SFTP | `sftp://ops@files.example.com/dumps?date=2026-12-05&pattern=*.jsonl` | key/password/agent, recursive, date |
| HTTP/URL | `https://host/dumps/2026-12-05/` or a direct file URL | HTML autoindex listing or direct file |
| file | `file:///var/dumps/2026-12-05` | local URI form |

## Saved connections
The **Sources** page (`/sources`) stores named connections in the local SQLite catalog: name, kind, location and non-secret options. `Use` resolves the source (pulling remote data into the cache) and opens the SQL editor. Passwords, passphrases and tokens are **never** written to config or the catalog: an SFTP password supplied when saving is kept in the OS keyring (optional `keyring` package), and everything else comes from env vars/keys/agent.

## Editor source tabs
The SQL editor Source bar has tabs: **Local**, **SFTP**, **HTTP / URL**, **Saved**. Each tab can browse/pull data into the cache or save the connection; the effective source appears in the Source field and queries use it as table `src`.

## Credentials (never in config files)
* SFTP: `RAKEDB_SFTP_PASSWORD`, SSH key file (`sftp.private_key_path`), SSH agent, or OS keyring.
* HTTP: `RAKEDB_HTTP_TOKEN` (Bearer) or `RAKEDB_HTTP_USERNAME` + `RAKEDB_HTTP_PASSWORD` (Basic).
* The web forms accept a password for that request; saving an SFTP connection may keep it in the OS keyring. It is never echoed or logged.

## File formats and dump-style names
JSON/JSONL, CSV/TSV (plain, gzip or zstd) and Parquet are supported. A top-level JSON object whose values are records (a map such as `{"id_1": {...}, "id_2": {...}}`) is streamed into rows with `rakedb_key` plus the record fields instead of one wide row with a column per key: memory is bounded by one entry, temp disk by a budget. The rule is shape-based, not tied to any data domain: at least 128 top-level keys, at least 80% of them object-valued. A smaller object (a configuration record, a single document) stays one wide row. See [JSON map documents](#json-map-documents) for the exact rules, limits and fallbacks.

Format detection looks at the first complete top-level JSON value, not at newlines, so pretty-printed objects and arrays of objects are not mistaken for JSONL. Detection also reads the *last* format marker in the name, so decorated dump files are recognized: `export_2026-12-05_366.csv-batch_2`, `export.csv-batch_1.gz`, `dump.json.gz.123.csv.gz` (CSV). Large CSV sets are grouped by record variant and unioned by column name, so thousands of wide dump files can be queried without exhausting memory.

## JSON map documents

A map document is one JSON object used as a dictionary of records, typically an id or UUID per value. Reading it as a single record would create one column per key (hundreds of columns, slow planning), so rakeDB flattens it into rows:

| JSON | relation |
|---|---|
| `{"D_1": {"name": "a", "n": 1}, ...}` (≥128 keys, ≥80% objects) | `rakedb_key` + `name`, `n` (typed) |
| `{"K1": {"n": 1}, "K2": 42}` | `rakedb_key`, `n`, `rakedb_value`; scalar entries fill `rakedb_value` |
| `{"section_1": {...}, ...}` (few keys) | one wide record, one column per section |
| nested object with ≥256 fields, or ≥32 keys of which ≥25% are id/UUID/URL-like | `MAP(VARCHAR, ...)` instead of a giant struct |
| malformed/truncated JSON, duplicate keys in one object | `JsonParseError` with an actionable message |

Guarantees:

* **Streaming:** one top-level entry is held in memory at a time; the file size does not drive memory. Detection skips values structurally, so maps with large entries (hundreds of KB or more per record) are recognized without decoding them.
* **Full schema:** the flattened schema is inferred from *every* entry while writing, not from DuckDB's sample. A field that first appears late in a large element does not get dropped. Missing fields become `NULL`.
* **Cached, not recomputed:** the flattened JSONL and its schema are cached under `<engine.temp_directory>/json_map_cache/<sha1(path|size|mtime|version)>.jsonl` + `.json`, so opening the map again, changing page, sorting or running a second query reuses the conversion (typically ~0.02–0.1 s instead of re-parsing the document). The cache is LRU-pruned; a changed file (size or mtime) is re-flattened. Deleting the directory is always safe.
* **Bounded resources:** at most 512 MB of flattened data per file, 64 MB for a single entry, and 8 GB per query by default. Override the total with `RAKEDB_JSON_MAP_BUDGET_GB=16`. A map that exceeds a limit fails with a clear `SourceError` (suggesting JSONL/Parquet) instead of silently dropping rows or exhausting RAM.
* **Cancellation:** Stop is checked for every entry written, so it stops during flattening, not only after the file is converted.

The flattened source keeps `rakedb_key` as the first column. If a record itself contains a field named `rakedb_key`, the tool column wins (that record field is not duplicated). Records that are not objects are preserved as `rakedb_value`, so a map with a mix of record and scalar values loses no data.

## Cache
`~/.rakedb/cache` by default. Downloads are resumable (`.part` + atomic rename), retried with backoff, size/checksum verified where possible, and unchanged files are skipped (size+mtime or ETag/Last-Modified). LRU + age eviction (`cache.max_size_bytes`, `cache.max_age_days`).

## Large datasets: bounded windows and staging

A direct pull needs every file on disk at once. For a very large remote selection that is not acceptable, so `pull` and the SFTP page offer three modes:

| mode | raw disk | keeps | semantics |
|---|---|---|---|
| `direct` (default) | whole selection | raw files | full SQL |
| `stage` | one bounded window | compact Parquet | full SQL (`COUNT`, `GROUP BY`, joins) |
| `auto` | bounded | direct or Parquet | chosen from free disk |

```bash
# Convert batches of files to Parquet as they arrive and delete the raw copies.
rakedb pull sftp://ops@host/dumps --date 2026-12-05 --mode stage
rakedb query "SELECT count(*) FROM src" -s sftp://ops@host/dumps --date 2026-12-05 --per-file
```

`--per-file` on an `sftp://` source now genuinely streams: it downloads `cache.stream_window_files` (and at most `cache.stream_window_bytes`), runs the query once per file, then deletes each raw file. Aggregates are per file; use `--mode stage` for a global aggregate.

Safety behavior:

* The cache **leases** files in use, so LRU eviction can never delete a file mid-query.
* A direct pull larger than `cache.max_size_bytes` fails immediately with guidance instead of evicting its own files.
* `cache.min_free_bytes` (default 1 GiB) is reserved on the target filesystem; pulls and staging refuse to cross it.
* Staging writes to a temporary `.incoming` directory, publishes atomically, and keeps a `manifest.json` so an interrupted run resumes without re-downloading completed files.
* DuckDB spill is bounded with `engine.max_temp_size` (map to `max_temp_directory_size`).

Relevant settings: `cache.stream_window_files`, `cache.stream_window_bytes`,
`cache.staging_batch_files`, `cache.staging_batch_bytes`, `cache.staging_row_group_size`,
`cache.min_free_bytes`, `cache.staging_directory`, `cache.staging_partition_by_date`,
`engine.max_temp_size`. Staging compacts each batch into one Parquet file so a
5,000-file selection becomes tens of files, not thousands.

## Querying a URI directly
```
rakedb query "SELECT count(*) FROM src" -s sftp://ops@host/dumps --date 2026-12-05
rakedb query "SELECT count(*) FROM src" -s https://host/dumps/2026-12-05/
rakedb pull https://host/dumps/2026-12-05/ --pattern "*.jsonl"
```

URI query parameters: `date`, `pattern`, `recursive=0` (for `sftp://`, `http(s)://` and local paths).
