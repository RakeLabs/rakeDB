# Performance Guide

Measured guidance, not speculation. Full numbers: [PERFORMANCE.md](../PERFORMANCE.md)
- the key figures are repeated here.

## What dominates cost

1. **JSON parsing** - a 20,000-record / 30 MB public-API JSON corpus takes ~1.6-2.2 s
   per query regardless of whether it is split into 10, 100 or 1,000 files.
2. **Schema discovery** - 3.8-5 s on the same corpus. It runs whenever the
   editor refreshes the schema panel.
3. **Per-file mode** - ~63 ms per file (1,000 files ~= 62 s) because it plans a
   query per file.
4. **Remote download** - network-bound; use staging for large selections.
5. **Filesystem traversal** - only for wildcard discovery over huge trees
   (~3.7 s per walk over 122k files; exact filenames are instant).

## Format matters most

| Format | Query time (30 MB corpus) | Size |
|---|---|---|
| JSONL | ~1.6-2.2 s | 30.3 MB |
| JSON arrays | ~4.6 s | 30.3 MB |
| Parquet | ~0.13-0.16 s | 3.8 MB |

Recommendations:

- Prefer JSONL over JSON arrays for large dumps (~2.8x faster).
- Convert hot data to Parquet: `rakedb convert <path> -o ./pq` (10x+ faster,
  ~8x smaller).
- Keep file counts reasonable but do not fear many files: 1,000 files scanned
  as fast as 10.

## Query tips

- Select only the columns you need; DuckDB pushes projection down.
- Filter early (`WHERE`) and avoid wrapping the source in `SELECT *` subqueries.
- Use `LIMIT` while exploring.
- For joins across files, convert to Parquet first.
- Aggregate in one pass instead of running several similar queries.
- Use `EXPLAIN` (`--explain` / the Explain button) before tuning blindly.

## Nested data

- `UNNEST` expands arrays; a very large expansion multiplies rows.
- `list_transform` keeps the shape without row multiplication.
- Index access `phones[1]` is cheaper than unnesting when you only need
  the first element.
- Deeply nested struct access is columnar and cheap; converting whole rows to
  JSON (`to_json(src)`) is not.

## Per-file mode

Use it for isolation and per-file reports, not for speed. For 200+ files the UI
asks for confirmation. For big selections prefer a normal/global query, or
convert to Parquet and query once.

## Remote sources

- `auto` chooses stream/stage/direct based on size and free space.
- `stream` for plain scans and LIMIT queries.
- `stage` for aggregates, sorts, joins and anything needing a global pass; raw
  files are deleted as compact Parquet is written.
- `direct` only when the whole selection fits in the cache budget.
- Keep `cache.min_free_bytes` below your free disk; rakeDB refuses to fill the
  disk.

## Engine tuning

```yaml
engine:
  memory_limit: 8GB
  threads: 0            # 0 = all cores
  temp_directory: /var/tmp/rakedb   # put spill on a fast, roomy disk
  preserve_insertion_order: false  # less memory for unordered results
```

## Web UI

- Results are paginated; the whole result is never sent to the browser.
- Long runs can be left and re-attached; stop them when no longer needed.
- A single long query occupies one server thread - avoid many simultaneous
  heavy queries on a small server.

## Measuring

```bash
rakedb query "SELECT count(*) FROM src" -s <source>     # prints rows + seconds
python benchmarks/bench_large.py 100000 ./_bench
python benchmarks/real_json_perf.py --raw <raw> --work <work>
```
