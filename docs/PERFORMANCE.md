# Performance & memory

Runs within configurable memory limits; tested on hosts with **16–64 GB RAM**.
Works on large nested JSON/JSONL.

* **DuckDB** vectorized; `memory_limit` (default 4GB; raise); `threads`; spill `temp_directory`; `enable_object_cache`.
* **Streaming / vectorized**: `fetchmany`; `stream` batches; `COPY` streaming; **never read full multi-GB file into Python memory**; `maximum_object_size`.
* **No full materialization** in app; in-memory results capped `max_rows_returned`; `max_rows`.
* **Predicate + projection pushdown** on `read_json*`/`read_parquet`.
* **Server-side pagination** (web + `wrap_query_for_page` + `COUNT`).
* **Partitioned Parquet** for repeated queries; `dt=` pruning; columnar.
* **Cancellation + timeout**; `EXPLAIN`.
* **Multi-file** read in one query; `union_by_name`.
* Scaling: 400 files/day with >50k records each is a tested shape.

## Benchmark
```bash
python benchmarks/bench_large.py 1000000 ./_bench
```
Synthetic **1M+** records. Measures COUNT, nested filtered GROUP BY, streaming, convert->Parquet, Parquet COUNT, peak RSS.

## Tuning
```
engine.memory_limit: 8GB
engine.threads: 0
engine.temp_directory: /var/tmp/rakedb
engine.statement_timeout_seconds: 300
converter.row_group_size / compression / max_concurrent_files
cache.max_size_bytes / max_age_days
```


## Example regression benchmark (16 GB RAM, DuckDB 2.0.1, memory_limit 2 GB)

Illustrative timings from one development host; actual results depend on
hardware, disk and data shape.

500,000 nested records (340 MB JSONL, split into 400 day-partitioned files):

| operation | time | note |
|---|---:|---|
| explore schema (single 340 MB JSONL) | 3.3 s | 3 columns, 42 nested paths |
| `COUNT(*)` single JSONL | 3.4 s | streaming |
| `UNNEST(phones)` count | 2.7 s | 500k phones |
| filtered active phones | 10.6 s | 166,667 active |
| bucket balances aggregate | 12.7 s | 500k balances |
| streaming scan | 1.0 s | max batch 10,000 |
| multi-file directory (400 files) | 7.6 s | pre-clean into one JSONL, then read |
| day glob (200 files) | 4.0 s | |
| convert to partitioned Parquet | 4.6 s | 500k rows |
| `COUNT(*)` Parquet | ~0 s | Hive partitions, metadata |
| Parquet nested aggregate parity | 2.7 s | identical counts to JSON |
| export CSV / JSON / Parquet | 1.8 / 1.5 / 1.4 s | 500k rows |
| export Excel | 1.1 s | 5k rows |
| **peak process memory** | **806 MB** | 500k records, 2 GB DuckDB cap |

Key takeaway: permissive multi-file JSONL is pre-cleaned once into a single streaming temp file, which both recovers trailing-comma records and avoids DuckDB `union_by_name` per-file cost. Strict mode (no pre-clean) still pays ~65 ms/file for schema unification. Convert hot dumps to Parquet for 400-file/day workloads: Parquet COUNT is effectively instant and nested aggregation is ~5x faster than JSON.

Run it yourself:

```bash
python benchmarks/regression_large.py --records 500000 --workdir ./_regression
# report written to _regression/report.md
```

## JSON map documents (id-keyed dumps)

Map documents are flattened once and cached (see [SOURCES.md](SOURCES.md#json-map-documents)). The first query pays detection + streaming flatten; every later page/query reads the cached JSONL with an explicit schema.

| file | size | first bind | cached bind | sample | `COUNT(*)` |
|---|---:|---:|---:|---:|---:|
| sample map, 642 keys / 34 fields | 743 KB gz / 9.9 MB | 0.55 s | 0.02 s | 0.08 s | 0.04 s |
| synthetic map, 1,500 entries × ~200 KB | 300 MB | 6.5 s | 0.12 s | 0.11 s | 0.38 s |
| map directory, 30 files / 6,000 rows | 36 MB | 0.48 s | 0.02 s | 0.02 s | 0.09 s |

Before the streaming flatten + explicit schema, each request re-inferred the map in DuckDB (~4.5 s per query on the sample map). Nested UUID-keyed sub-objects are inferred as `MAP(VARCHAR, ...)`; inferring them as structs produced 600+ columns and could exhaust memory even though the file is small.

The QA corpus (`jsonl`, `json`, map, CSV/TSV, Parquet, gzip/zstd, 300-file CSV and 30-file map directories, 300k-row CSV, 200k-row Parquet) queries in **0.1–0.5 s** per case after binding; 300k-row CSV is ~0.1–0.2 s, 200k-row Parquet ~0.02–0.07 s.

Tuning:

* `RAKEDB_JSON_MAP_BUDGET_GB` (default `8`) — total flattened bytes per query.
* The cache lives under `<engine.temp_directory>/json_map_cache` and is LRU-pruned to the same budget; it is safe to delete.
* `engine.temp_directory` should be on a fast disk with room for the flattened JSONL (roughly the uncompressed size of the map, capped at 512 MB per file).

## Remote datasets larger than the disk

Direct mode stores every file, so peak disk is the selection size. Two bounded modes avoid that:

* **Stream / per-file** (`--per-file` or the web checkbox, `sftp://` source): downloads a bounded window (`cache.stream_window_files`, `cache.stream_window_bytes`), then either runs the scan over the whole window with one DuckDB relation (stream) or once per file (per-file), and deletes each raw file. Peak raw disk is one window, not the dataset.
* **Stage** (`pull --mode stage` or the SFTP page): appends a bounded window, converts each batch of `cache.staging_batch_files` files to **one** Parquet file, and deletes the raw copies only after the Parquet batch is committed (atomic rename + journal). Peak raw disk is one window plus the compact Parquet store. Full SQL still works because the result is a normal Parquet dataset.

`auto` picks between direct and stage by comparing the selection against free disk minus `cache.min_free_bytes`.

In the web UI, **selecting** a connection never downloads data: the SFTP/HTTP source is listed (names + sizes) and the editor reflects it everywhere (source chip, file scan, schema panel). The execution mode is chosen when a query runs:

| SQL shape | auto mode | why |
|---|---|---|
| plain scan/filter (`SELECT ... FROM src [WHERE ...] [LIMIT n]`) | **stream** | per-file evaluation is equivalent; raw disk stays at one window |
| aggregate, `GROUP BY`, `ORDER BY`, `DISTINCT`, join, CTE, window | **stage** | needs all files together; compact Parquet keeps full SQL semantics |

The mode selector (`Auto` / `Stream` / `Stage` / `Direct`) overrides this per query. `Stream` is only valid when the query has no cross-file operation; it applies an outer `LIMIT`/`OFFSET` after concatenating per-window rows. Forcing `Stream` on global SQL (an aggregate, `GROUP BY`, `ORDER BY`, join, CTE or window) is automatically upgraded to **Stage** with a visible notice, so a streamed `count(*)` can never silently return per-window counts. Stream mode binds one relation per window instead of one relation per file, and large CSV groups infer their schema once (from a few representative files) and then bind every file with `auto_detect=false`. Heterogeneous files are unioned by column name (missing fields become `NULL`), matching DuckDB's `union_by_name` behavior.

A running query can be stopped from the editor (`Stop`, or `Ctrl+.`): the server interrupts DuckDB and sets a cancel flag checked by remote download, staging, streaming and per-file loops (per-file checks between files, so Stop does not wait for a whole downloaded window). The editor also polls `/query/progress?run_id=...` once a second and shows the live phase and file counts, e.g. `staging · 3,200/5,000 files · 118 s` or `per-file · 70/5,000 files · 20.9 s`. Before a per-file run over a large remote selection the editor asks for confirmation, because per-file aggregates are per-file and a full 5,000-file run takes tens of minutes.

Practical sizing for **1000 files x 100 MB (100 GB)**:

| mode | peak local disk |
|---|---|
| direct | ~100 GB + spill (not viable) |
| stream | one window, e.g. `min(256 files, 2 GB)` = **~2 GB** |
| stage (already gzip) | ~80–90 GB Parquet + window |
| stage (plain CSV/JSON) | typically **5–20 GB** Parquet + window |

Remote-mode costs on a multi-thousand-file gzip CSV selection (figures vary
with network, disk and row width):

| operation | typical cost | note |
|---|---|---|
| list files | metadata only | no download |
| direct pull | network-bound | connection pool; source-dependent throughput |
| direct `COUNT(*)` | download + parse | one view over all files; explicit schema |
| stream full coverage | windowed | one relation per query window |
| stage full selection | highest one-off cost | bounded raw window plus compact Parquet output |
| staged `COUNT(*)` (warm, saved URI) | sub-second | resumes the same store; no re-download |
| forced `Stream` on `COUNT(*)` | upgraded to Stage | returns the global count with a visible notice |
| per-file | ~0.25–0.30 s/file | semantics-first; thousands of files take tens of minutes |
| per-file `Stop` | checked between files | stops promptly, not at window boundaries |

All whole-set modes must return the same row count. `COUNT(*)` over staged
Parquet is effectively instant, so staging pays back on repeated aggregate
queries. Benchmarks: `python benchmarks/remote_modes_e2e.py --uri "sftp://..."`.

Operational guarantees:

* cache leases prevent eviction of files an active query is reading;
* a direct pull larger than the cache fails fast with guidance instead of evicting its own files;
* pulls and staging stop at `cache.min_free_bytes` instead of filling the disk;
* staging is atomic per batch and resumable from `manifest.json`; the staging key is canonical, so a typed URI and the same saved (percent-encoded) connection share one store;
* a remote `sha256sum` is opt-in (`sftp.verify_checksum`); size is always checked, and SFTP authenticates every packet;
* `engine.max_temp_size` caps DuckDB spill (`max_temp_directory_size`).

## Execution modes: whole-set vs per-file

**Whole-set (default).** All files become one DuckDB relation. Best for global analytics and the lowest overhead.

**Per-file (`--per-file`, or the web "per-file" checkbox).** Your SQL runs once per file with `src` bound to that file; each row is tagged `_rakedb_file`, errors are isolated per file, and results are capped. Use it for fault isolation, per-file breakdowns, and progress on a bad dump set. Trade-offs:

* Aggregates are computed **per file**, not globally; the editor warns before a large per-file run.
* Slower: roughly 0.1–0.30 s/file (5,000 files ≈ 8–25 min). Whole-set handles 10M records in seconds. Live progress and Stop make the cost visible and interruptible.
* DuckDB spill files can accumulate across thousands of repeated queries until the connection closes, so keep temp disk free.

## Reference measurement: 10,000,000 records · 5,000 files · 1.2 GB (1 GB limit, 2 threads)

| Operation | Time | Result |
|---|---:|---|
| Open connector + build view over 5000 files | 87 s | 219 MB peak |
| COUNT(*) | 2.0 s | 10,000,000 |
| UNNEST phones | 3.7 s | 10,000,000 |
| GROUP BY bundle | 3.9 s | 20 groups |
| Streaming all rows (100k batches) | 11.0 s | bounded batches |
| Server-side pagination (page 50k) | 2.5 s | correct |
| Predicate filter | 2.2 s | correct |
| **Peak process memory** | | **930 MB** |

Two heavy double-UNNEST/JSON-macro queries hit the constrained test environment's
spill limit (1.2 GB free RAM / ~2 GB free disk); they pass at 1.43M records within
the same 1 GB limit. On a host with 8–16 GB `memory_limit` and ample temp space,
all complete.

Script: `benchmarks/scale_5000x2000.py`.
