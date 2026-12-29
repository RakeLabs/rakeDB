# Nested JSON Tutorial

A progression from one nested object to mixed arrays of objects, using two
datasets:

- `docs/examples/data/iot_readings.jsonl` - sensor events: a `device` object,
  a `metrics` array of objects, optional `alert_reason`.
- `docs/examples/data/api_response.json` - one API document: `meta`,
  `links`, and a `data` array whose items contain `customer`, `line_items`
  and `totals`.

Every query below was executed against these files.

## How nesting is represented

| JSON | DuckDB type | Access |
|---|---|---|
| object | `STRUCT` | `col.field` |
| array | `LIST` | `col[1]`, `UNNEST(col)`, `list_transform` |
| mixed/irregular | `JSON` | `json_extract*`, `->`, `->>` |

Schemas are discovered per source; missing fields are `NULL`.

## Level 1 - one nested object

```sql
SELECT device.id AS device, device.site AS site, recorded_at
FROM src ORDER BY recorded_at;
```

```
sensor-01 | plant-a | 2026-12-16 10:00:00+00
sensor-02 | plant-a | 2026-12-16 10:00:05+00
sensor-03 | plant-b | 2026-12-16 10:00:09+00
```

## Level 2 - multiple levels

```sql
SELECT device.id AS device, device.model AS model, device.firmware AS fw
FROM src ORDER BY device;
```

`sensor-01` and `sensor-02` are `T1000` on firmware `1.4.2`; `sensor-03` is
`T2000` on `2.0.0`.

## Level 3 - objects containing arrays

```sql
SELECT device.id AS device, m.metric.name AS metric,
       m.metric.value AS value, m.metric.unit AS unit
FROM src, UNNEST(metrics) m(metric)
ORDER BY 1, 2;
```

```
sensor-01 | humidity    | 45.0   | %
sensor-01 | temperature | 21.4   | C
sensor-02 | humidity    | 51.0   | %
sensor-02 | pressure    | 1013.2 | hPa
sensor-02 | temperature | 38.9   | C
sensor-03 | pressure    | 998.4  | hPa
```

## Level 4 - arrays containing objects containing arrays

`api_response.json` is one document: `data[]` items contain `line_items[]`.

```sql
SELECT d.item.id AS invoice, li.line.description AS descr,
       li.line.hours * li.line.rate AS amount
FROM src, UNNEST(data) d(item), UNNEST(d.item.line_items) li(line)
ORDER BY 1, 2;
```

```
101 | Consulting | 975.0
101 | Support    | 180.0
102 | Refund     | 0.0
```

## Level 5 - arrays inside arrays

```sql
SELECT device.id AS device,
       list_transform(metrics, lambda m: m.name) AS metric_names
FROM src ORDER BY device;
```

```
sensor-01 | [temperature, humidity]
sensor-02 | [temperature, humidity, pressure]
sensor-03 | [pressure]
```

`flatten(list)` collapses one level when you need a flat list.

## Level 6 - deeply nested combinations

```sql
SELECT d.item.id AS invoice,
       d.item.customer.name AS customer,
       d.item.totals.due AS due
FROM src, UNNEST(data) d(item)
ORDER BY invoice;
```

```
101 | Maya Chen    | 1247.4
102 | Diego Alvarez | -54.0
```

## Filtering on deeply nested properties

```sql
SELECT device.id AS device, recorded_at, alert_reason
FROM src WHERE alert ORDER BY recorded_at;
```

```
sensor-02 | 2026-12-16 10:00:05+00 | temperature high
```

Filter at the innermost level:

```sql
SELECT device.id AS device, max(m.metric.value) AS max_temp
FROM src, UNNEST(metrics) m(metric)
WHERE m.metric.name = 'temperature'
GROUP BY 1 ORDER BY 1;
```

```
sensor-01 | 21.4
sensor-02 | 38.9
```

## Extracting values from nested structures

```sql
-- first metric of each event
SELECT device.id, metrics[1].name, metrics[1].value FROM src ORDER BY device;

-- dynamic JSON path when the shape is irregular
SELECT device.id, json_extract_string(to_json(metrics[1]), '$.unit') AS unit
FROM src ORDER BY device;
```

## Combining multiple nested fields

```sql
SELECT d.item.id AS invoice,
       d.item.customer.name AS customer,
       d.item.totals.subtotal AS subtotal,
       d.item.totals.tax AS tax,
       d.item.paid AS paid
FROM src, UNNEST(data) d(item)
ORDER BY invoice;
```

## Aggregating across nesting levels

```sql
SELECT sum(d.item.totals.due) AS due_total,
       sum(CASE WHEN d.item.paid THEN 0 ELSE d.item.totals.due END) AS unpaid
FROM src, UNNEST(data) d(item);
```

```
1193.4 | 1247.4
```

## Irregular and inconsistent JSON

- Missing fields are `NULL` (`alert_reason` is absent for two events).
- Arrays may be empty or `NULL`; use `coalesce(x, [])`.
- A field that changes type across records may become `JSON`; use
  `json_type`/`json_extract_string` there.
- Optional nested objects (`payment: null`) require `coalesce` or an `IS NULL`
  check before dereferencing.

```sql
SELECT order_id, payment.method AS method
FROM read_json_auto('docs/examples/data/orders.jsonl')
ORDER BY order_id;      -- O-9002 has payment=null -> NULL
```

## Nested-array helper macros

The engine registers table macros for a common nested layout; they take a source
string:

```sql
SELECT count(*) FROM rakedb_subscriptions('tests/fixtures/sample_records.jsonl');   -- 4
SELECT count(*) FROM rakedb_lifecycle_timers('tests/fixtures/sample_records.jsonl');-- 3
```

These are convenience `UNNEST` wrappers; the explicit forms above are equivalent
and more flexible.

## Progressive exercises

1. Count metrics per sensor.
2. Find sensors whose average temperature is above 30.
3. List every invoice line with its invoice's customer.
4. Compute the paid vs unpaid totals.
5. Return one row per alert with the device model.

Solutions:

```sql
-- 1
SELECT device.id, count(*) FROM src, UNNEST(metrics) m(metric) GROUP BY 1 ORDER BY 1;
-- sensor-01 2 / sensor-02 3 / sensor-03 1
-- 2
SELECT device.id, avg(m.metric.value) AS avg_temp
FROM src, UNNEST(metrics) m(metric) WHERE m.metric.name = 'temperature'
GROUP BY 1 HAVING avg(m.metric.value) > 30;      -- sensor-02
-- 3
SELECT d.item.id AS invoice, d.item.customer.name AS customer, li.line.description
FROM src, UNNEST(data) d(item), UNNEST(d.item.line_items) li(line)
ORDER BY 1, 3;
-- 4
SELECT d.item.paid, sum(d.item.totals.due) FROM src, UNNEST(data) d(item) GROUP BY 1;
-- 5
SELECT device.id, device.model, alert_reason FROM src WHERE alert;
```

## Performance notes

- Struct access is cheap and stays columnar.
- `UNNEST` multiplies rows; aggregate afterwards.
- `list_transform` avoids row multiplication for reshaping.
- Index access (`x[1]`) avoids unnesting for one element.
- `to_json(src)` is an escape hatch for irregular shapes; use it sparingly.
