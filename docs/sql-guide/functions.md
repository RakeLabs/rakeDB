# Functions and Expressions

rakeDB exposes DuckDB's function library. Browse every installed function (with
signatures and descriptions) in the web **Functions** page or via
`GET /functions.json`. This page documents the functions used throughout the
guides, each executed with `SELECT ...`.

## Aggregates

```sql
SELECT count(*) AS c, sum(x) AS s, avg(x) AS a, min(x) AS mn, max(x) AS mx
FROM (VALUES (1),(2),(3)) t(x);
-- c=3  s=6  a=2.0  mn=1  mx=3
```

Other useful aggregates: `count(DISTINCT x)`, `list(x)`, `string_agg(x, ',')`,
`median(x)`, `stddev(x)`, `arg_max(x, y)`, `bool_and`, `bool_or`.

## Window functions

```sql
SELECT x, row_number() OVER (ORDER BY x) AS rn, sum(x) OVER () AS total
FROM (VALUES (3),(1),(2)) t(x) ORDER BY x;
-- (1,1,6) (2,2,6) (3,3,6)
```

`rank`, `dense_rank`, `lag`, `lead`, `first_value`, `ntile`, `sum/avg/count OVER
(PARTITION BY ... ORDER BY ...)`.

## Strings

```sql
SELECT upper('abc'), lower('ABC');          -- ABC, abc
SELECT length('hello'), substr('hello',2,3);-- 5, ell
SELECT replace('a-b-c','-','/'), trim('  x  '); -- a/b/c, x
SELECT split_part('a,b,c', ',', 2);         -- b
SELECT string_split('a,b', ',');            -- [a, b]
SELECT 'a' || 'b';                          -- ab
```

More: `left`, `right`, `lpad`, `rpad`, `reverse`, `contains`, `starts_with`,
`ends_with`, `regexp_*`, `md5`, `sha256`, `format`.

## Numeric

```sql
SELECT abs(-5), round(3.14159, 2), floor(2.9), ceil(2.1), sqrt(16), greatest(1,5,3);
-- 5, 3.14, 2, 3, 4.0, 5
```

More: `power`, `least`, `sign`, `random`, `log`, `exp`, `mod`.

## Conditional / NULL

```sql
SELECT NULL = NULL, NULL IS NULL, coalesce(NULL,'x'), nullif(1,1);
-- NULL, true, x, NULL
SELECT CASE WHEN 1=1 THEN 'y' ELSE 'n' END, if(1=1,'y','n');
-- y, y
```

`if(cond, a, b)` is DuckDB's ternary.

## Casting

```sql
SELECT '42'::INTEGER, TRY_CAST('x' AS INTEGER), 1::VARCHAR;
-- 42, NULL, '1'
```

Use `TRY_CAST` when bad input should become NULL instead of an error.

## Dates and times

```sql
SELECT DATE_TRUNC('month', TIMESTAMP '2026-12-16 10:00:00'),   -- 2026-12-01
       strftime(TIMESTAMP '2026-12-16', '%Y-%m-%d'),           -- 2026-12-16
       strptime('2026-12-16', '%Y-%m-%d');                     -- 2026-12-16 00:00:00
```

More: `now()`, `current_date`, `date_diff`, `date_add`, `epoch`, `make_date`.

## Lists

```sql
SELECT len([1,2,3]), list_contains([1,2,3],2), list_sort([3,1,2]),
       list_distinct([1,1,2]), flatten([[1,2],[3]]), range(3);
-- 3, true, [1,2,3], [1,2], [1,2,3], [0,1,2]
```

More: `list_transform(list, lambda x: ...)`, `list_filter`, `list_aggregate`,
`list_extract`, `array_to_string`, `list_position`, `list_slice`.

## Structs

```sql
SELECT struct_pack(a := 1, b := 'x') AS s, (struct_pack(a := 1)).a AS f;
-- {a:1, b:x}, 1
```

`struct_extract(s, 'a')`, `unnest(s)`.

## JSON

```sql
SELECT json_valid('{"a":1}'), json_type('{"a":1}'),
       json_array_length('[1,2,3]'), json_keys('{"a":1,"b":2}');
-- true, OBJECT, 3, [a, b]

SELECT json_extract('{"a":{"b":2}}', '$.a.b'),        -- 2
       json_extract_string('{"a":{"b":2}}', '$.a.b'); -- 2

SELECT '{"a":1}'::JSON->'a', '{"a":1}'::JSON->>'a';   -- 1, 1
SELECT json_merge_patch('{"a":1}', '{"b":2}');        -- {"a":1,"b":2}
```

More: `to_json`, `from_json`, `json_structure`, `json_serialize`, `json_group_array`,
`json_group_object`, `->` / `->>` operators.

## Regular expressions

```sql
SELECT regexp_matches('abc123', '[0-9]+'),               -- true
       regexp_replace('a1b2', '[0-9]', 'X', 'g'),       -- aXbX
       regexp_extract('abc123', '([a-z]+)([0-9]+)', 2); -- 123
```

## User-defined and local functions

- Engine macros from `rakedb_*` table functions (see [nested JSON](nested-json.md)).
- Local functions defined in the editor are compiled to `TEMP MACRO` for that
  query only, for example `add2(x, y) = x + y`:

```sql
SELECT add2(2, 3);   -- 5
```

They are stored in the browser/caller, validated before use, and never written
to the catalog.

## Finding more functions

```bash
rakedb query "SELECT function_name, function_type FROM duckdb_functions() WHERE function_name LIKE 'json%' LIMIT 20"
```

or open the **Functions** page in the web UI.
