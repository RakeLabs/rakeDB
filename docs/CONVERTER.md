# Background JSON/JSONL -> partitioned Parquet

```
rakedb convert /path/to/dumps -o /var/lib/rakedb/parquet
rakedb convert /path/to/dumps -o ... --background
rakedb convert /path/to/dumps -o ... --schedule daily
rakedb query "SELECT * FROM read_parquet('/var/lib/rakedb/parquet/**/*.parquet', hive_partitioning=true) WHERE dt='2026-12-05'"
```

## What it does
Streams source (read-only) through DuckDB; **never loads multi-GB into Python memory**. Permissive JSONL drops malformed lines + not-all-null rows. Union-by-name schema evolution. Adds `dt` partition column. `COPY ... (FORMAT PARQUET, COMPRESSION zstd, ROW_GROUP_SIZE ..., PARTITION_BY (dt))`. 

**Hive-style layout:**
```
<output>/<source_stem>_<hash>/dt=2026-12-05/<file>.parquet
```
`dt` from `date_source`: `filename` (regex `(\d{4}-\d{2}-\d{2})`), `record` (`record_date_field`), `mtime`; fallback `unknown`. `no_partition`. compression. 

## Background
`background=True` / `--background` returns immediately; `ThreadPoolExecutor`; `_BackgroundHandle.wait()`. Per-file unique output subdir. Tracked in catalog (`conversions` queued/running/done/failed; `partitions`). 

## Optional daily scheduler
`ConversionScheduler`. `rakedb convert --schedule daily|hourly`. Discovers new `*.jsonl/*.json/*.ndjson`, tracks seen (size+mtime), converts, runs `run_once` + loop. Also drive via cron/systemd:
```
# systemd timer / cron:
0 2 * * * rakedb convert /dumps -o /var/lib/rakedb/parquet
```
schedule `off` disables. 

## Catalog
`rakedb catalog conversions`, `rakedb catalog partitions`. 

## Why faster repeated queries
Partitioned Parquet + projection/predicate pushdown + columnar + `dt=` partition pruning + stats. 
