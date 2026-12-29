# Data Transformation

rakeDB exposes DuckDB's SQL, so transformation is normal SQL over `src`. All
examples below were executed against `tests/fixtures/sample_records.jsonl`.

## Projection and aliases

```sql
SELECT customer_id AS phone, name.first AS first_name
FROM src
ORDER BY phone;
```

## Filtering

```sql
SELECT customer_id FROM src
WHERE tier = 'ACTIVE'
ORDER BY customer_id;
```

Use `=`, `<>`, `<`, `>`, `IN`, `BETWEEN`, `LIKE`, `ILIKE`, `IS NULL`, and combine
with `AND`/`OR`/`NOT`.

## Grouping and aggregation

```sql
SELECT ph.phone.state AS state, count(*) AS n
FROM src, UNNEST(phones) ph(phone)
GROUP BY 1
ORDER BY 2 DESC;
```

```
ACTIVE     2
TERMINATED 1
SUSPENDED  1
```

Common aggregates: `count`, `sum`, `avg`, `min`, `max`, `count(DISTINCT x)`,
`list(x)`, `string_agg(x, ',')`.

## CTEs and window functions

```sql
WITH flat AS (
  SELECT customer_id, ph.phone.type AS bdl
  FROM src, UNNEST(phones) ph(phone)
)
SELECT customer_id, bdl,
       row_number() OVER (PARTITION BY customer_id ORDER BY bdl) AS rn
FROM flat
ORDER BY customer_id, bdl;
```

## Conditional logic

```sql
SELECT customer_id,
       CASE WHEN len(phones) > 1 THEN 'multi' ELSE 'single' END AS kind
FROM src
ORDER BY customer_id;
```

## Casting and type conversion

```sql
SELECT customer_id, CAST(len(phones) AS VARCHAR) AS n_text FROM src;
SELECT TRY_CAST('not-a-number' AS BIGINT) AS safe_null;
```

## List transformations

```sql
SELECT customer_id, list_transform(phones, lambda s: s.type) AS refs FROM src;
```

`len(list)`, `list_filter`, `list_contains`, `list_sort`, `list_distinct`,
`list_aggregate` are also available from DuckDB.

## Struct extraction

```sql
SELECT customer_id, json_keys(to_json(name)) AS keys FROM src ORDER BY customer_id;
```

## Dates and times

```sql
SELECT created_date::TIMESTAMP AS ts, date_trunc('day', created_date::TIMESTAMP) AS day
FROM src;
```

(`created_date` exists in date-bearing sources; the fixture uses `startTime`
inside lifecycle objects.)

## Joins and subqueries

```sql
SELECT a.customer_id, b.customer_id AS other
FROM src a JOIN src b ON a.email = b.email AND a.customer_id < b.customer_id;

SELECT customer_id FROM src
WHERE len(phones) = (SELECT max(len(phones)) FROM src);
```

## Deduplication

```sql
SELECT DISTINCT ON (customer_id) * FROM src ORDER BY customer_id, email;
SELECT * FROM (SELECT *, row_number() OVER (PARTITION BY customer_id ORDER BY email) rn FROM src) WHERE rn = 1;
```

## Write the result somewhere

`SELECT` results can be exported, not written back:

```bash
rakedb export "SELECT customer_id FROM src" out.csv -s tests/fixtures/sample_records.jsonl
rakedb convert tests/fixtures/day1/records.jsonl -o ./parquet
```

Read-only mode means no `INSERT`/`UPDATE`/`CREATE TABLE` in user SQL.

## Where to go next

- [SQL reference](../sql-guide/sql-reference.md)
- [Functions](../sql-guide/functions.md)
- [Advanced queries](../sql-guide/advanced-queries.md)
