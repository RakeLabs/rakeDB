# Operators

All operators are DuckDB operators. Examples were executed with `SELECT ...`.

## Arithmetic

| Operator | Meaning | Example | Result |
|---|---|---|---|
| `+` | addition | `SELECT 1 + 2` | `3` |
| `-` | subtraction / negation | `SELECT 5 - 3, -2` | `2`, `-2` |
| `*` | multiplication | `SELECT 2 * 3` | `6` |
| `/` | floating division | `SELECT 7 / 2` | `3.5` |
| `//` | integer division | `SELECT 7 // 2` | `3` |
| `%` | remainder | `SELECT 7 % 2` | `1` |
| `**` | exponent | `SELECT 2 ** 10` | `1024.0` |

Precedence follows standard SQL: `*`, `/`, `%` bind tighter than `+`, `-`.
Parenthesize when in doubt.

## Comparison

| Operator | Meaning |
|---|---|
| `=` | equal |
| `<>`, `!=` | not equal |
| `<`, `<=`, `>`, `>=` | ordering |
| `IS [NOT] NULL` | null test |
| `IS [NOT] DISTINCT FROM` | null-safe equality |
| `BETWEEN a AND b` | inclusive range |
| `IN (...)` | membership |

```sql
SELECT 5 BETWEEN 1 AND 10 AS btw, 3 IN (1,2,3) AS inn;   -- true, true
SELECT NULL = NULL AS eq, NULL IS NULL AS is_null;       -- NULL, true
```

Comparisons with `NULL` return `NULL` (treated as false in `WHERE`). Use
`IS DISTINCT FROM` when NULLs must compare as values.

## Logical

| Operator | Meaning |
|---|---|
| `AND` | both true |
| `OR` | either true |
| `NOT` | negation |

Three-valued logic: `NULL AND false` is `false`; `NULL AND true` is `NULL`.

## String

| Operator | Meaning | Example |
|---|---|---|
| `\|\|` | concatenation | `'a' \|\| 'b'` -> `'ab'` |
| `LIKE` | case-sensitive pattern (`%`, `_`) | `'abc' LIKE 'a%'` -> true |
| `ILIKE` | case-insensitive pattern | `'ABC' ILIKE 'a%'` -> true |
| `SIMILAR TO` | SQL regex | `'abc' SIMILAR TO 'a.c'` |
| `GLOB` | shell-style pattern | `'abc' GLOB 'a*'` |
| `~` | POSIX regex match | `'abc' ~ 'b'` |

## JSON

| Operator | Meaning | Example |
|---|---|---|
| `->` | extract JSON value (key or index), returns JSON | `'{"a":1}'::JSON->'a'` -> `1` |
| `->>` | extract as text | `'{"a":1}'::JSON->>'a'` -> `'1'` |

They also work on `to_json(...)` results:

```sql
SELECT (to_json(name))->>'$.firstName' AS first FROM src;
```

For STRUCTs and LISTs prefer field access (`name.first`) and
indexing (`phones[1]`).

## List and struct access

| Syntax | Meaning | Example |
|---|---|---|
| `list[i]` | 1-based index | `[10,20,30][2]` -> `20` |
| `list[a:b]` | slice | `[10,20,30][1:2]` -> `[10,20]` |
| `struct.field` | struct field | `phones[1].type` |
| `list.field` | implicit map over the list (DuckDB struct list access) | `phones.type` |

Indexes are **1-based**; out-of-range indexes return `NULL`.

## Lambda

`lambda x: expression` is passed to list functions:

```sql
SELECT list_transform([1,2,3], lambda x: x * 2);   -- [2, 4, 6]
```

## Set operators

`UNION [ALL]`, `INTERSECT`, `EXCEPT` combine result sets. See the
[SQL reference](sql-reference.md).

## Bitwise

`&`, `|`, `#` (xor), `<<`, `>>` operate on integers.

## Precedence (highest to lowest, simplified)

1. `::` cast, `.` field access, `[ ]` index
2. unary `-`, `NOT`
3. `*`, `/`, `%`, `//`
4. `+`, `-`
5. `||`
6. comparison (`=`, `<`, `>`, `LIKE`, `IN`, `BETWEEN`, ...)
7. `AND`
8. `OR`

Use parentheses for readability.
