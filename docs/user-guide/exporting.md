# Exporting and Saving Results

rakeDB can export query results to CSV, JSON, Parquet and Excel, and can convert
raw JSON dumps to partitioned Parquet. It cannot write back into a source.

## CLI export

```bash
rakedb export "SELECT customer_id, email FROM src" out.csv -s /data/dumps
rakedb export "SELECT * FROM src LIMIT 1000" out.parquet -s /data/dumps
rakedb export "SELECT * FROM src" out.json -s /data/dumps
rakedb export "SELECT * FROM src LIMIT 5000" out.xlsx -s /data/dumps
```

Options include `--format` (inferred from the extension), `--source`,
`--mask-pii`, `--csv-delimiter`, `--compression` and `--no-audit` (see
`rakedb export --help`).

Behavior:

- Streaming: the result is written without loading it all into memory.
- Read-only SQL is enforced.
- Excel export uses a write-only workbook and is subject to Excel's row limit.
- Exports are audited.

## Web export

In the results toolbar use **Export** (CSV / JSON / Parquet / Excel) or
**Download**. The visible page or checked rows can also be copied as
TSV/CSV/JSON/Markdown from the grid menus.

If PII masking is enabled:

- CSV, JSON and Excel exports are masked.
- Parquet export is refused, because masking cannot be applied while preserving
  native types - exporting it would silently embed PII.

## Python export

```python
from rakedb.engine import DuckDBEngine

with DuckDBEngine() as engine:
    engine.create_view("src", "/data/dumps")
    rows = engine.export("SELECT * FROM src", "out.parquet", fmt="parquet")
    print(rows, "rows written")
```

`fmt` is one of `csv`, `json`, `parquet`, `excel`.

## Converting to partitioned Parquet

Different from export: `convert` turns each source file into Hive-partitioned
Parquet (`dt=YYYY-MM-DD`) for fast repeated queries.

```bash
rakedb convert /data/dumps -o /var/lib/rakedb/parquet
rakedb convert /data/dumps -o ./pq --background
rakedb convert /data/dumps -o ./pq --schedule daily
```

Then query it:

```sql
SELECT * FROM read_parquet('/var/lib/rakedb/parquet/**/*.parquet', hive_partitioning=true)
WHERE dt = '2026-12-05';
```

Partition date comes from the filename, a record field or mtime (configurable via
`--date-source` / converter config).

## Saved queries vs saved results

- **Saved queries** (editor Saved menu) store SQL in the catalog.
- **Saved connections** store source locations in the catalog.
- **Results** are not stored in the catalog; export them or copy them.

## Choosing a format

| Need | Format |
|---|---|
| Spreadsheet / human review | CSV or Excel |
| Another tool / API | JSON |
| Fast re-query / archival | Parquet |
| Masked output | CSV/JSON/Excel (never Parquet) |

## Verification

```bash
rakedb export "SELECT customer_id FROM src" out.csv -s tests/fixtures/sample_records.jsonl
# Exported 3 rows to out.csv (csv)
```
