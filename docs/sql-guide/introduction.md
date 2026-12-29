# SQL Guide

rakeDB runs full SQL over your sources. The query language is standard analytical
SQL (SELECT with joins, CTEs, subqueries, window functions, aggregates, JSON,
list and struct functions), executed by the embedded engine.

## How SQL is executed

1. A source is bound to a temp view (`src`, plus `source` as an alias in the web UI).
2. The SQL is parsed and every statement is checked by `_reject_non_readonly`.
3. DuckDB executes it; rows are fetched in bounded batches.
4. The result is rendered, exported or audited.

## Verified statement types

| Statement | Status |
|---|---|
| `SELECT` (joins, CTEs, subqueries, windows, set operations, `UNION`, `VALUES`) | supported |
| `WITH ... SELECT` | supported |
| `VALUES (...)` | supported |
| `DESCRIBE` | supported |
| `EXPLAIN` | supported |
| `SHOW` | supported |
| `PRAGMA` read-only forms (e.g. `PRAGMA version`) | supported |
| `PIVOT` | **rejected** (DuckDB classifies it as a multi-statement type in read-only validation) |
| `INSERT`, `UPDATE`, `DELETE`, `CREATE`, `DROP`, `ALTER`, `COPY`, `ATTACH`, `SET`, `INSTALL`, `LOAD` | rejected by read-only mode |

Mutating `PRAGMA`s (setting `threads`, `temp_directory`, profiling output, ...) are
also rejected. rakeDB is a query tool, not a database editor.

## Conventions in this guide

- `src` is the view created from a source.
- Examples use `tests/fixtures/sample_records.jsonl`, a 3-record JSONL file with
  nested structs and arrays (the repository's synthetic corpus).
- Every example marked **verified** was executed against the shipped build.
- Outputs are abbreviated with `...` where noted.
- Timestamps are UTC.

## The sample dataset

```json
{
  "customer_id": "C-1001",
  "name": {"first": "Maya", "last": "Chen"},
  "email": "maya.chen@example.com",
  "address": {"street": "12 Harbor Rd", "city": "Portland", "state": "OR",
              "geo": {"lat": 45.5152, "lon": -122.6784}},
  "phones": [{"type": "mobile", "number": "+1-503-555-0101"},
             {"type": "work", "number": "+1-503-555-0199"}],
  "tier": "gold",
  "active": true,
  "lifetime_value": 4820.5,
  "tags": ["vip", "renewal"],
  "last_login": "2026-12-01T08:15:00Z"
}
```

The file has three customer records with nested addresses, optional e-mail/address and arrays of phone numbers.

## Reading order

1. [SQL reference](sql-reference.md) - statements and clauses.
2. [Operators](operators.md).
3. [Functions](functions.md).
4. [JSON objects](json-objects.md), [JSON arrays](json-arrays.md), [nested JSON](nested-json.md).
5. [Advanced queries](advanced-queries.md).
6. [Examples](examples.md).
