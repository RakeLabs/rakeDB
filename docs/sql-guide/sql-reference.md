# SQL Reference

This page documents the SQL constructs actually exercised by rakeDB. DuckDB's
[SQL documentation](https://duckdb.org/docs/sql/introduction) is the authoritative
reference for the full dialect.

## SELECT

```sql
SELECT [DISTINCT] select_list
FROM source [ [AS] alias ]
[ [INNER|LEFT|RIGHT|FULL] JOIN source2 ON condition ]
[ WHERE condition ]
[ GROUP BY expression [, ...] ]
[ HAVING condition ]
[ ORDER BY expression [ASC|DESC] [NULLS FIRST|LAST], ... ]
[ LIMIT n [OFFSET m] ]
```

### select list

```sql
SELECT customer_id, name.first AS first, len(phones) AS n FROM src;
```

Expressions, aliases, `*`, `src.*` and `DISTINCT` are supported.

### FROM

`src` is the source view. You can also read files directly:

```sql
FROM read_json_auto('data/*.jsonl', format='newline_delimited', ignore_errors=true);
FROM read_parquet('pq/**/*.parquet', hive_partitioning=true);
FROM read_csv_auto('data/*.csv');
```

Comma-joins and `CROSS JOIN` work:

```sql
SELECT customer_id, ph.phone.type FROM src, UNNEST(phones) ph(phone);
```

### WHERE

Any boolean expression: comparisons, `AND`/`OR`/`NOT`, `IN`, `BETWEEN`,
`LIKE`/`ILIKE`, `IS NULL`, `EXISTS`, regex functions, list predicates.

```sql
SELECT customer_id FROM src WHERE tier = 'gold' AND len(phones) > 0;
```

### GROUP BY / HAVING

```sql
SELECT s.subscription.state AS state, count(*) AS n
FROM src, UNNEST(phones) ph(phone)
GROUP BY 1
HAVING count(*) > 0
ORDER BY 2 DESC;
```

### ORDER BY / LIMIT / OFFSET

```sql
SELECT customer_id FROM src ORDER BY customer_id DESC LIMIT 5 OFFSET 2;
```

NULL ordering follows DuckDB (`NULLS LAST` by default in rakeDB).

### JOIN

```sql
SELECT a.customer_id, b.customer_id AS other
FROM src a
JOIN src b ON a.address.city = b.address.city AND a.customer_id < b.customer_id;
```

`INNER`, `LEFT`, `RIGHT`, `FULL`, `CROSS`, `SEMI`, `ANTI`, `ASOF` are DuckDB features;
the validator permits them as part of a SELECT.

### CTE (`WITH`)

```sql
WITH flat AS (
SELECT customer_id, ph.phone.type AS phone_type
FROM src, UNNEST(phones) ph(phone)
)
SELECT customer_id, count(*) AS n FROM flat GROUP BY 1 ORDER BY 2 DESC;
```

### Subqueries

```sql
SELECT customer_id FROM src
WHERE len(phones) = (SELECT max(len(phones)) FROM src);
```

Scalar, `IN`, `EXISTS` and derived-table subqueries are supported. Recursive CTEs
work if DuckDB executes them read-only.

### Set operations

```sql
SELECT 1 AS a UNION ALL SELECT 2;
SELECT customer_id FROM src UNION SELECT email FROM src;
```

`UNION [ALL]`, `INTERSECT`, `EXCEPT` are supported.

### Window functions

```sql
SELECT customer_id, phone_type,
row_number() OVER (PARTITION BY customer_id ORDER BY phone_type) AS rn
FROM (SELECT customer_id, ph.phone.type AS phone_type FROM src, UNNEST(phones) ph(phone));
```

`row_number`, `rank`, `dense_rank`, `lag`, `lead`, `sum(...) OVER (...)`, etc.

### VALUES

```sql
VALUES (1, 'a'), (2, 'b');
```

### DESCRIBE / SHOW / EXPLAIN / PRAGMA

```sql
DESCRIBE SELECT 1 AS x;
SHOW TABLES;
EXPLAIN SELECT * FROM src;
PRAGMA version;
```

`EXPLAIN ANALYZE` is also a read-only statement and is exposed by the engine's
`explain(analyze=True)`.

## Literals and types

| Type | Example |
|---|---|
| `INTEGER`/`BIGINT` | `42`, `-7` |
| `DOUBLE`/`DECIMAL` | `3.14` |
| `VARCHAR` | `'text'`, `'it''s'` |
| `BOOLEAN` | `true`, `false` |
| `NULL` | `NULL` |
| `DATE` | `DATE '2026-12-05'` |
| `TIMESTAMP` | `TIMESTAMP '2026-12-05 10:00:00'` |
| `INTERVAL` | `INTERVAL 3 HOUR` |
| `LIST` | `[1, 2, 3]`, `list_value(1, 2)` |
| `STRUCT` | `struct_pack(a := 1, b := 'x')` |
| `JSON` | `'{"a":1}'::JSON` |

Cast with `CAST(x AS TYPE)`, `x::TYPE` or `TRY_CAST`.

## Identifiers

Use `"double quotes"` for case-sensitive or special column names:

```sql
SELECT "name" FROM read_json_auto('x.json');
```

Unquoted identifiers are case-insensitive and folded to lower case by DuckDB.

## Comments

```sql
-- line comment
/* block comment */
SELECT 1; -- trailing
```

The read-only validator ignores comments and string literals when inspecting
keywords.

## Variables

```sql
SET VARIABLE region = 'EU';       -- not allowed in read-only mode as a statement
SELECT getvariable('region');
```

In rakeDB, variables are provided by the caller (`--var name=value`, web
Variables panel) and read with `getvariable('name')`.

## Unsupported

| Feature | Why |
|---|---|
| `PIVOT` / `UNPIVOT` | rejected by read-only statement-type validation |
| DDL (`CREATE`, `DROP`, `ALTER`) | read-only |
| DML (`INSERT`, `UPDATE`, `DELETE`) | read-only |
| `COPY ... TO` | read-only (use `rakedb export` / `convert`) |
| `ATTACH`/`DETACH`, `SET`, `INSTALL`, `LOAD` | read-only |
| Mutating `PRAGMA` | read-only |
| Transactions (`BEGIN`, `COMMIT`) | not needed for read-only queries |

## Common mistakes

- `SELECT * FROM src` without a source: pass `-s` or pick one in the UI.
- Referencing `src` inside `query_json` without `{source}`: use `{source}`.
- Forgetting that list indexes are **1-based** in DuckDB.
- Using `->` on a STRUCT instead of a JSON value: use `to_json(x)->>'$.field'` or plain `x.field`.
- Expecting aggregates in per-file mode to be global: they are per file by contract.
