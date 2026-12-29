# JSON Processing

rakeDB is built around flexible JSON input. This page covers the behavior; the
SQL tutorial is in the [nested JSON guide](../sql-guide/nested-json.md).

## Accepted JSON shapes

| Shape | Example |
|---|---|
| JSONL / NDJSON | one object per line |
| JSON array | `[{"a":1},{"a":2}]` |
| Single object | `{"a":1,"b":2}` |
| Concatenated objects | `{...}{...}` or comma-separated with trailing commas (permissive pre-clean) |
| Id-keyed map | `{"K1": {...}, "K2": {...}}` - flattened to `rakedb_key` + columns |

The shape is detected per file, so one directory can mix JSONL and JSON arrays.

## Strict vs permissive

`json.mode` (config) or `--strict` controls malformed input:

- **permissive** (default): malformed lines are skipped and can be reported;
  the rest of the file is still queryable.
- **strict**: any malformed record aborts the query with a clear error.

The original file is never modified - malformed lines are simply not returned.

## Schema evolution and heterogeneous records

Files in the same source may have different fields. With `union_by_name` (default
true) the engine unions them by column name; missing values become `NULL`.

```sql
SELECT customer_id, name.first, extra_field FROM src;
```

Columns that exist in only some files are still selectable.

## Nested data

Nested objects become DuckDB `STRUCT`s, arrays become `LIST`s, and mixed-type
fields may become `JSON`.

```sql
-- struct field
SELECT name.first FROM src;

-- array of structs
SELECT ph.phone.type FROM src, UNNEST(phones) ph(phone);

-- index (1-based)
SELECT phones[1].type FROM src;

-- keep the shape
SELECT list_transform(phones, lambda s: s.type) FROM src;
```

The Schema page shows the full nested tree; clicking a field inserts a valid SQL
expression into the editor.

## JSON functions and operators

DuckDB's JSON functions are available: `json_extract`, `json_extract_string`,
`json_array_length`, `json_keys`, `json_type`, `to_json`, `from_json`, `->` and
`->>`:

```sql
SELECT (to_json(name))->>'$.firstName' AS first FROM src;
SELECT json_extract_string(name, '$.firstName') AS first FROM src;
```

See [JSON objects](../sql-guide/json-objects.md) and
[JSON arrays](../sql-guide/json-arrays.md).

## Map documents

Some dumps are keyed by id rather than a list of records:

```json
{"D_1||tenant": {"name": "a"}, "D_2||tenant": {"name": "b"}}
```

rakeDB detects these and exposes `rakedb_key` plus the merged columns. The JSON
Explorer shows the same view.

## Large documents

- Files are streamed through DuckDB; they are not loaded into Python memory.
- `engine.maximum_object_size_bytes` (default 64 MiB) bounds a single object.
- `engine.json_sample_size` controls schema inference sampling.
- The JSON map flattening has per-file and total budgets and a disk cache.

## Compressed input

`.json.gz`, `.jsonl.gz`, `.ndjson.gz`, `.json.zst` are read by DuckDB. The Python
pre-clean path (used for malformed JSONL recovery) cannot read zstd; it reports a
clear error instead of guessing.

## Practical tips

- Prefer JSONL for very large dumps (arrays are slower to scan - measured ~2.8x on
  real data).
- Convert recurring JSON to Parquet when you query it repeatedly.
- Use `--strict` only when you need to guarantee every record is valid.
- Check `rakedb scan <source>` before writing complex SQL: it lists the files and
  the discovered columns.
