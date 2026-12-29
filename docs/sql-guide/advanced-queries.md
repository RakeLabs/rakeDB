# Advanced Queries

Patterns that combine rakeDB sources with the full power of DuckDB SQL.

## Multi-file sources

```bash
# whole directory (recursive)
rakedb query "SELECT count(*) FROM src" -s /data/dumps

# one day, one pattern
rakedb query "SELECT count(*) FROM src" -s "/data/dumps?date=2026-12-05&pattern=*.jsonl"

# explicit glob (quote it)
rakedb query "SELECT count(*) FROM src" -s "/data/dumps/**/*.json"
```

All files are unioned by column name. Use `filename` in a direct `read_json_auto`
call when you need the originating file:

```sql
SELECT filename, count(*) FROM read_json_auto('/data/dumps/*.jsonl', format='newline_delimited', filename=true)
GROUP BY 1 ORDER BY 1;
```

## Per-file execution

```bash
rakedb query "SELECT count(*) AS n FROM src" -s /data/dumps --per-file
```

Or in Python:

```python
per_file = engine.query_per_file("/data/dumps", "SELECT count(*) AS n FROM src")
for row in per_file.rows:
    print(row)   # [_rakedb_file, n]
print(per_file.files_ok, per_file.files_failed, per_file.errors[:1])
```

Each file is planned and run separately, so one malformed file does not poison
the others, and rows carry `_rakedb_file`. Aggregates are **per file**.

## Chained CTE + window

```sql
WITH flat AS (
SELECT customer_id, ph.phone.type AS phone_type
FROM src, UNNEST(phones) ph(phone)
)
SELECT customer_id, phone_type, row_number() OVER (PARTITION BY customer_id ORDER BY phone_type) AS rn
FROM flat ORDER BY customer_id, phone_type;
```

```
C-1001 | mobile | 1
C-1001 | work   | 2
C-1003 | mobile | 1

```

## Self-joins

```sql
SELECT a.customer_id, b.customer_id AS other
FROM src a JOIN src b ON a.address.city = b.address.city AND a.customer_id < b.customer_id;
```

The sample has no two customers in the same city, so the result is empty - correct output, not
an error. The pattern is the same for finding duplicates:

```sql
SELECT email, count(*) AS n FROM src GROUP BY 1 HAVING count(*) > 1;
```

## Scalar subqueries

```sql
SELECT customer_id FROM src
WHERE len(phones) = (SELECT max(len(phones)) FROM src);
-- 251722345678
```

## Variables

```bash
rakedb query "SELECT getvariable('region') AS region" --var region=EU
```

```sql
SELECT * FROM src WHERE tier = getvariable('tier');
```

Values are bound by the engine, never concatenated into SQL by rakeDB.

## Saved queries

The editor's **Saved** menu stores SQL with folders and tags in the catalog. The
same data is available over HTTP (`GET /queries.json`, `POST /queries/save`,
`POST /queries/delete`) for integrations.

## Explain and profile

```bash
rakedb query "EXPLAIN SELECT * FROM src WHERE email LIKE '%@example.com'" -s /data/dumps
```

The web editor's **Explain** button renders the plan; the **Profile** tab computes
per-column statistics (min/max/top values) over the result.

## Pagination

The web UI paginates server-side. Page size is `web.page_size` (default 100),
capped by `web.max_page_size` (default 1000). The total is counted once per query,
except single-row aggregates where the count is known to be 1.

## Running queries and cancellation

- Every web run gets a run id; progress, result and cancel are addressed by it.
- **Stop** sets the cancel event and interrupts DuckDB; per-file and remote loops
  check it between files/windows.
- Finished results are kept for 30 minutes so navigating away does not lose them.

## Remote execution modes

```
sftp://user@host/path?date=...&pattern=...
mode=auto | stream | stage | direct
```

- `stream`: bounded window, best for plain scans and `LIMIT`.
- `stage`: bounded window converted to Parquet, raw deleted - full SQL semantics
  for aggregates, joins, sorts, `GROUP BY`.
- `direct`: whole selection cached locally.
- `auto`: picks based on size and free space.

## Export in the same breath

```bash
rakedb query "SELECT * FROM src WHERE state='ACTIVE'" -s /data/dumps -o active.json -f json
rakedb export "SELECT * FROM src" results.parquet -s /data/dumps
```

## Nested-array macros

```sql
SELECT count(*) FROM rakedb_lifecycle_timers('/data/dumps/*.jsonl');
```

Helpers: `rakedb_subscriptions`, `rakedb_csi_list`, `rakedb_bckt_insts`,
`rakedb_balances`, `rakedb_bucket_balances`, `rakedb_lifecycle_timers`,
`rakedb_states`.

## Heterogeneous sources

Files from different APIs are unioned by name. Fields absent from a file become
NULL:

```sql
SELECT count(*),
       count(owner),        -- GitHub-only field
       count(category),     -- product-only field
       count(complaint_type) -- NYC-only field
FROM src;
```

## JSON map documents

Objects with 128+ id-keyed records are flattened into `rakedb_key` + columns:

```sql
SELECT rakedb_key, name FROM src ORDER BY rakedb_key LIMIT 20;
```

## Practical checklist for a complex query

1. `rakedb scan <source>` to see files and columns.
2. Start with `SELECT * FROM src LIMIT 20` to inspect values.
3. Build the filter with the Schema panel's click-to-insert expressions.
4. Aggregate one level at a time (unnest -> filter -> group).
5. `EXPLAIN` if it is slow; consider Parquet for repeated runs.
6. Export or save the query when done.
