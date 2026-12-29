# Quick Start

Five minutes from install to a nested JSON query and the web UI. Commands below
were executed against the bundled example data.

## 1. Install and check

```bash
pip install -e ".[dev]"
rakedb doctor
```

```
rakedb 1.0.0
duckdb 2.0.1; python 3.13.4
home=~/.rakedb  catalog=~/.rakedb/catalog.db  cache=~/.rakedb/cache
duckdb smoke test: [[1]]
Environment OK.
```

## 2. Explore a JSONL file

```bash
rakedb explore docs/examples/data/customers.jsonl --no-nested
```

```
Schema: docs/examples/data/customers.jsonl
rows (estimate): 3
 column         type
 customer_id    VARCHAR
 name           STRUCT("first" VARCHAR, "last" VARCHAR)
 email          VARCHAR
 address        STRUCT(street VARCHAR, city VARCHAR, state VARCHAR, zip VARCHAR,
                        geo STRUCT(lat DOUBLE, lon DOUBLE))
 phones         STRUCT("type" VARCHAR, number VARCHAR)[]
 tier           VARCHAR
 active         BOOLEAN
 lifetime_value DOUBLE
 tags           VARCHAR[]
 last_login     TIMESTAMP WITH TIME ZONE
```

Drop `--no-nested` to also print a sample nested structure.

## 3. Run SQL

`--source` (or `-s`) creates a temp view named `src`:

```bash
rakedb query "SELECT customer_id, name.first AS first, name.last AS last FROM src ORDER BY customer_id" \
  -s docs/examples/data/customers.jsonl
```

```
 customer_id first last
 C-1001      Maya  Chen
 C-1002      Diego Alvarez
 C-1003      Priya
```

## 4. Query nested arrays

```sql
SELECT customer_id, ph.phone.type AS type, ph.phone.number AS number
FROM src, UNNEST(phones) ph(phone)
ORDER BY customer_id, type;
```

```
C-1001 mobile +1-503-555-0101
C-1001 work   +1-503-555-0199
C-1003 mobile +1-206-555-0142
```

Flatten arrays with `UNNEST`, index them with `phones[1]`, or keep the shape with
`list_transform`.

## 5. Scan a source

```bash
rakedb scan docs/examples/data/customers.jsonl
```

Lists the detected JSON/JSONL/CSV file with its size and the discovered columns.
Point it at a folder or glob to scan several files; add `--no-schema` when you
only want the file list. Folders that mix files with conflicting field types can
fail schema discovery; see [Limitations](../LIMITATIONS.md#json-parsing--structure).

## 6. Convert to Parquet

```bash
rakedb convert docs/examples/data/orders.jsonl -o ./parquet
```

Partitioned Parquet is typically several times smaller and much faster to query
repeatedly:

```bash
rakedb query "SELECT count(*) AS n FROM read_parquet('./parquet/**/*.parquet', hive_partitioning=true)"
```

## 7. Export

```bash
rakedb export "SELECT customer_id FROM src" ./out.csv -s docs/examples/data/customers.jsonl
# Exported 3 rows to ./out.csv (csv)
```

## 8. Open the web UI

```bash
rakedb web          # http://127.0.0.1:8099
```

Pick a source in the Source bar, press **Run**, and browse the Results, JSON,
Text and Profile tabs. Click **Documentation** in the sidebar for the full guides.

## 9. Use it from Python

```python
from rakedb.engine import DuckDBEngine

with DuckDBEngine() as engine:
    result = engine.query_json("docs/examples/data/customers.jsonl",
                               "SELECT customer_id, len(phones) AS n FROM {source}")
    print(result.columns, result.rows)
```

## Next steps

- [Configuration](configuration.md)
- [Data sources](../user-guide/data-sources.md)
- [SQL guide](../sql-guide/introduction.md)
- [Nested JSON tutorial](../sql-guide/nested-json.md)
