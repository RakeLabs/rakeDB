# Compatibility and Limits

## Runtime

| Item | Supported |
|---|---|
| Python | 3.12, 3.13 |
| OS | Windows, Linux, macOS |
| DuckDB | `>=1.4.0` declared; verified with 2.0.1 |
| SQLite | bundled with Python (3.49.1 here) |
| Browser | any modern browser; all JS/CSS vendored (no CDN) |

## Source formats

| Format | Extensions | Read | Notes |
|---|---|---|---|
| JSON | `.json` | yes | object, array, concatenated values |
| JSONL/NDJSON | `.jsonl`, `.ndjson` | yes | permissive or strict |
| CSV/TSV | `.csv`, `.tsv` | yes | auto header/delimiter; unioned with JSON |
| Parquet | `.parquet` | yes | fastest |
| gzip | `*.json.gz`, `*.jsonl.gz`, `*.csv.gz` | yes | DuckDB reader |
| zstd | `*.json.zst`, `*.csv.zst` | yes | DuckDB reader; Python pre-clean cannot read zstd |
| Excel | `.xlsx` | export only | not a query source |

## Source kinds

| Kind | Supported |
|---|---|
| Local file/dir/glob/multi | yes |
| `file://` URI | yes |
| SFTP | yes (Paramiko) |
| HTTP(S) | yes (httpx) |
| S3/GCS/Azure | not built in (DuckDB extensions would be needed and are not loaded) |

## SQL compatibility

- Dialect: **DuckDB SQL** - SELECT, joins, CTEs, subqueries, set operations,
  window functions, aggregates, JSON/list/struct functions, `VALUES`,
  `DESCRIBE`, `SHOW`, `EXPLAIN`, read-only `PRAGMA`.
- Read-only enforcement rejects DDL/DML/COPY/ATTACH/SET/INSTALL/LOAD and
  `PIVOT` (classified as a multi-statement type).
- Multi-statement input is validated statement by statement; all must be
  read-only.

## Data model limits

| Item | Limit / behavior |
|---|---|
| JSON object size | `engine.maximum_object_size_bytes` (64 MiB default) |
| In-memory result | `engine.max_rows_returned` (1M default); streaming bypasses |
| Web page size | 1000 max by default |
| JSON map document detection | 128+ keys minimum |
| Excel export | Excel row/column limits |
| Cache | `cache.max_size_bytes` (20 GiB) and `max_age_days` (30) |
| Staging | bounded windows; raw files deleted after Parquet commit |

## Known limitations

- Schema inference samples records (`json_sample_size`); rare shapes may appear as `JSON`.
- Permissive JSONL drops malformed lines (they are reported, not returned).
- Malformed records inside a JSON array or a huge single document cannot be partially salvaged.
- PII masking is output-side, best-effort, and not a security boundary; Parquet export is refused when masking is on.
- SFTP has no SCP fallback; zstd pre-clean is unsupported.
- `PIVOT`/`UNPIVOT` are rejected in read-only mode.
- Source allowlists are opt-in; path checks happen before execution (symlink/TOCTOU is a documented residual risk).
- The web UI requires auth beyond localhost, but has no built-in rate limiting.
- Browser-side JavaScript has no automated test coverage.
- The catalog currently has no schema migrations (`PRAGMA user_version` not used yet).

## Upgrade and migration policy

- Configuration: unknown YAML keys are rejected rather than ignored; new fields
  have defaults.
- Catalog: `CREATE TABLE IF NOT EXISTS` only. Adding columns/tables in a future
  release needs a migration; until then, back up `catalog.db` before upgrading.
- Audit log: append-only JSONL; old records remain readable.

## Versioning

The project is at 1.0.0 and follows semantic versioning intent: breaking CLI,
API, config or catalog changes get a major/minor bump and a CHANGELOG entry.
