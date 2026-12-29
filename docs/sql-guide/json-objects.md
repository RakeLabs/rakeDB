# Working with JSON Objects

JSON objects arrive as `STRUCT`s (or as `JSON` when the shape is mixed). Access
fields with dot notation, or use JSON functions for dynamic paths.

Examples use `docs/examples/data/customers.jsonl` (3 customer profiles with
nested addresses, optional e-mail/address, arrays of phone numbers).

Run them with:

```bash
rakedb query --source docs/examples/data/customers.jsonl --format table \
  "SELECT customer_id, name.first FROM src"
```

## Accessing top-level properties

```sql
SELECT customer_id, name.first AS first, name.last AS last
FROM src ORDER BY customer_id;
```

| customer_id | first | last |
|---|---|---|
| C-1001 | Maya | Chen |
| C-1002 | Diego | Alvarez |
| C-1003 | Priya | *(NULL)* |

Missing fields are `NULL`, not errors.

## Extracting individual fields

Struct access is the fast, typed form:

```sql
SELECT customer_id, address.city AS city, address.geo.lat AS lat
FROM src ORDER BY 1;
```

| customer_id | city | lat |
|---|---|---|
| C-1001 | Portland | 45.5152 |
| C-1002 | *(NULL)* | *(NULL)* |
| C-1003 | Seattle | 47.6062 |

JSON functions are for dynamic paths or when the value is a `JSON` column:

```sql
SELECT customer_id,
       json_extract_string(to_json(address), '$.city') AS city,
       json_keys(to_json(name)) AS name_keys
FROM src ORDER BY 1;
```

```
C-1001 | Portland | [first, last]
C-1002 |          | [first, last]
C-1003 | Seattle  | [first, last]
```

`json_extract` returns JSON (`"Portland"`), `json_extract_string` returns text
(`Portland`), `->` returns JSON and `->>` returns text.

## Filtering on object properties

```sql
SELECT customer_id, tier
FROM src
WHERE active AND tier <> 'bronze'
ORDER BY 1;
```

```
C-1001 | gold
C-1002 | silver
```

`NULL` comparisons are never true in `WHERE`; use `IS NULL` when you need them.

## Selecting multiple properties

```sql
SELECT customer_id, name.first, name.last, tier, lifetime_value
FROM src ORDER BY lifetime_value DESC;
```

Or build a new object:

```sql
SELECT struct_pack(id := customer_id, contact := email) AS customer FROM src;
```

## Working with arrays inside objects

```sql
SELECT customer_id, len(phones) AS n_phones, phones[1].number AS primary_phone
FROM src ORDER BY 1;
```

```
C-1001 | 2 | +1-503-555-0101
C-1002 | 0 | NULL
C-1003 | 1 | +1-206-555-0142
```

```sql
SELECT customer_id, ph.phone.type AS type, ph.phone.number AS number
FROM src, UNNEST(phones) ph(phone)
ORDER BY 1, 2;
```

```
C-1001 | mobile | +1-503-555-0101
C-1001 | work   | +1-503-555-0199
C-1003 | mobile | +1-206-555-0142
```

`UNNEST` drops rows for empty arrays (C-1002 has no phone rows); use a `LEFT JOIN
LATERAL` if you need to keep them.

## Transforming object structures

Read-only queries create new values - they never modify the source:

```sql
-- merge two JSON documents into a new one
SELECT json_merge_patch('{"a":1}', '{"b":2}') AS merged;      -- {"a":1,"b":2}

-- inspect the shape and types (returns a JSON type map)
SELECT json_structure(to_json(address)) AS shape FROM src WHERE address IS NOT NULL LIMIT 1;

-- parse a JSON literal into a typed struct
SELECT from_json('{"a":1}', '{"a": "INTEGER"}') AS st;        -- {a: 1}
```

## Missing and NULL properties

```sql
SELECT customer_id,
       address IS NULL AS no_address,
       email IS NULL AS no_email,
       coalesce(email, 'n/a') AS email_or_default
FROM src ORDER BY 1;
```

```
C-1001 | false | false | maya.chen@example.com
C-1002 | true  | false | diego@example.com
C-1003 | false | true  | n/a
```

Inspect the keys that exist instead of guessing:

```sql
SELECT customer_id, json_keys(to_json(address)) FROM src WHERE address IS NOT NULL;
```

## Heterogeneous objects

When files have different fields, the union fills absent fields with `NULL`:

```sql
SELECT customer_id, loyalty_points FROM src;   -- NULL if no file has it
```

## Odd key names

Keys such as `:@computed_region_f5dn_yrer` (seen in NYC Open Data) are valid;
quote them:

```sql
SELECT ":@computed_region_f5dn_yrer" FROM read_json_auto('nyc_311.json');
```

## Id-keyed map documents

A JSON object whose values are records and which has at least 128 keys is
treated as a map document: `rakedb_key` plus the unioned columns become available.

```sql
SELECT rakedb_key, name FROM src ORDER BY rakedb_key;
```

Smaller objects are treated as a single wide record.

## Common mistakes

| Mistake | Fix |
|---|---|
| `address->'$.city'` on a STRUCT | `address.city`, or `to_json(address)->>'$.city'` |
| Seeing `"Portland"` with quotes | use `json_extract_string` / `->>` |
| Assuming a field always exists | `coalesce`, `IS NULL`, `json_keys` |
| Trying to `UPDATE` the source | select a transformed value instead |
