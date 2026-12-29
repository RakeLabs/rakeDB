# Case Study: Querying a Large JSON Filesystem

A realistic e-commerce order record used as a single-file practice corpus, plus
the design for querying a much larger production directory.

![rakeDB SQL editor - run the case-study queries here](../../images/screenshots/editor.jpeg)

*The rakeDB web SQL editor. Paste any query from `queries/` here with
`sample-record.json` selected as the source to see the same results in the
Results, JSON, Text and Profile tabs.*


## Production scenario vs. practice exercise

These are deliberately different things:

| | Production scenario (hypothetical) | Practice exercise (in this repo) |
|---|---|---|
| Files | 500 JSON files | **1** JSON file |
| Records per file | ~250 | **1** representative record |
| File size | ~5 MB each | ~4 KB |
| Total size | ~2.5 GB | tiny |
| Total records | ~125,000 | 1 |

The production figures are **scenario assumptions, not benchmark results**. No
500-file dataset and no 2.5 GB dataset is generated or committed here. The single
record exists so every SQL exercise can be run, read and verified without a large
download.

## Contents

```
examples/case-studies/large-json-filesystem/
  README.md
  sample-record.json          one complex e-commerce order
  queries/
    01-basic-queries.sql
    02-object-manipulation.sql
    03-array-manipulation.sql
    04-nested-json.sql
    05-advanced-queries.sql
```

`sample-record.json` is a complete order: customer with nested name, loyalty,
two addresses (with geo coordinates), phones and preferences; three order items
whose products have nested attributes, variants and mixed types; a payment block
with provider metadata, risk data and two transactions; two shipments with
tracking-event arrays, nested locations, one empty event array and nullable
fields; totals; tags; metadata; `null` and optional properties.

Copy or download `sample-record.json` to practice.

## Step-by-step practice

From the repository root:

### 1. Locate the sample file

```bash
ls examples/case-studies/large-json-filesystem/sample-record.json
```

### 2. Connect to its directory

```bash
rakedb query "SELECT count(*) AS records FROM src" \
  -s examples/case-studies/large-json-filesystem
# records
# 1
```

A directory source is discovered recursively; only supported JSON files are
bound to `src`.

### 3. Read the JSON record

```bash
rakedb query "SELECT order_id, status, currency FROM src" \
  -s examples/case-studies/large-json-filesystem/sample-record.json
# ORD-2026-000871 | PARTIALLY_SHIPPED | USD
```

### 4. Inspect its structure

```bash
rakedb explore examples/case-studies/large-json-filesystem/sample-record.json --no-nested --sample 0
```

Shows the root columns (`order_id`, `customer`, `items`, `payments`,
`shipments`, `totals`, ...) and their struct/list types. The web **Schema** page
shows the full nested tree; clicking a field inserts the SQL expression.

### 5. Select root-level fields

```sql
SELECT order_id, order_number, placed_at, status, currency FROM src;
-- ORD-2026-000871 | 871 | 2026-12-14 09:42:18+00 | PARTIALLY_SHIPPED | USD
```

### 6. Filter records

```sql
SELECT order_id, status FROM src WHERE status = 'PARTIALLY_SHIPPED';
-- ORD-2026-000871 | PARTIALLY_SHIPPED
```

### 7. Extract nested object properties

```sql
SELECT customer.id, customer.name.first AS first, customer.name.last AS last, customer.email FROM src;
-- CUS-4471 | Maya | Chen | maya.chen@example.com

SELECT customer.loyalty.tier, customer.loyalty.points FROM src;
-- gold | 12840
```

### 8. Access array elements

```sql
SELECT len(items) AS n_items, items[1].sku AS first_sku FROM src;
-- 3 | KB-100

SELECT len(tags) AS n_tags, tags[1] AS first_tag FROM src;
-- 2 | fraud-review-cleared
```

### 9. Work with arrays of objects

```sql
SELECT it.item.line_id, it.item.sku, it.item.quantity, it.item.unit_price
FROM src, UNNEST(items) it(item) ORDER BY 1;
-- 1 | KB-100 | 1 | 89.0
-- 2 | DM-200 | 2 | 24.5
-- 3 | CB-300 | 1 | 9.5
```

Addresses are another array of objects:

```sql
SELECT a.address.type, a.address.city, a.address.geo.lat
FROM src, UNNEST(customer.addresses) a(address) ORDER BY a.address.type;
-- billing  | Portland | 45.5152
-- shipping | Seattle  | 47.6062
```

### 10. Access deeply nested properties

```sql
SELECT it.item.product.name, it.item.product.attributes.switch.type,
       it.item.product.attributes.switch.actuation_g
FROM src, UNNEST(items) it(item)
WHERE it.item.product.attributes.switch IS NOT NULL;
-- Mechanical Keyboard | tactile | 55
```

### 11. Filter nested arrays

```sql
SELECT list_filter(items, lambda i: i.quantity > 1) AS multi_quantity FROM src;
-- one item (DM-200, quantity 2)

SELECT shipment_id FROM (
  SELECT sh.shipment.shipment_id AS shipment_id,
         list_transform(sh.shipment.events, lambda e: e.status) AS statuses
  FROM src, UNNEST(shipments) sh(shipment)
) WHERE list_contains(statuses, 'DELIVERED');
-- SHP-1
```

### 12. Extract payment and shipment information

```sql
SELECT t.txn.txn_id, t.txn.type, t.txn.amount, t.txn.card.last4
FROM src, UNNEST(payments.transactions) t(txn) ORDER BY 1;
-- TXN-1 | authorization | 118.0 | 4242
-- TXN-2 | refund        | -5.0  | NULL

SELECT sh.shipment.shipment_id, ev.event.status, ev.event.location.city
FROM src, UNNEST(shipments) sh(shipment), UNNEST(sh.shipment.events) ev(event)
ORDER BY 1, ev.event.at;
-- SHP-1 | PICKED_UP  | Portland
-- SHP-1 | IN_TRANSIT | Tacoma
-- SHP-1 | DELIVERED  | Seattle
```

### 13. Transform JSON into structured results

```sql
WITH lines AS (
  SELECT it.item.sku,
         it.item.quantity * it.item.unit_price - it.item.discount AS line_total
  FROM src, UNNEST(items) it(item)
)
SELECT sku, line_total, sum(line_total) OVER () AS order_total
FROM lines ORDER BY sku;
-- CB-300 | 9.5  | 142.5
-- DM-200 | 49.0 | 142.5
-- KB-100 | 84.0 | 142.5
```

```sql
SELECT it.item.sku,
       struct_pack(brand := it.item.product.brand, category := it.item.product.category) AS product
FROM src, UNNEST(items) it(item) ORDER BY 1;
```

## Advanced tutorial

The five query files progress from basic to advanced. Run one with:

```bash
# bash (-- ends option parsing so the file's leading -- comments are not
# mistaken for CLI options)
rakedb query -s examples/case-studies/large-json-filesystem/sample-record.json \
  -- "$(cat examples/case-studies/large-json-filesystem/queries/01-basic-queries.sql)"

# PowerShell
$sql = Get-Content -Raw examples/case-studies/large-json-filesystem/queries/01-basic-queries.sql
rakedb query -s examples/case-studies/large-json-filesystem/sample-record.json -- $sql
```

| File | Topics |
|---|---|
| `01-basic-queries.sql` | root fields, count, filter, totals object, array length/index, nested booleans |
| `02-object-manipulation.sql` | customer identity, loyalty, unnest addresses, billing filter, JSON functions, NULL handling |
| `03-array-manipulation.sql` | items, `UNNEST`, line totals, `list_transform`, `list_filter`, empty arrays |
| `04-nested-json.sql` | product attributes, variants, payment provider metadata, transactions, tracking events |
| `05-advanced-queries.sql` | aggregation, window functions, payment net, CTE, deep filtering, JSON round trip, `struct_pack` |

Every statement in these files was executed against `sample-record.json`; the
outputs shown above are actual results. A few more verified results:

- Payment net: `113.0` across `2` transactions.
- Events per shipment: `SHP-1 = 3` (`SHP-2` has an empty event array).
- Provider metadata round trip:
  `{"merchant_id":"mch_9001","risk":{"score":0.18,"flags":[]}}`.

## The same approach on 500 files

The production scenario assumes 500 files x 250 records x 5 MB = 2.5 GB
(~125,000 records). These are assumptions, not measurements. Here is what the
system does with such a directory:

1. **File discovery** - point a source at the directory (optionally
   `?pattern=*.json&date=...`). rakeDB walks it, keeps supported files, and
   filters by name/date before touching file contents. Exact filename patterns
   resolve directly instead of walking the tree.
2. **File access** - the files are bound as one `src` view; schemas are unioned by
   column name. Nothing is copied or modified.
3. **Query execution** - the SQL runs over the whole relation. Projection and
   predicates are pushed down to the scan; the engine executes the plan.
4. **Record processing** - a normal query reads all files as one relation;
   `--per-file` instead runs the SQL once per file (isolated failures, tagged
   `_rakedb_file`).
5. **Filtering** - `WHERE` clauses are applied during the scan, so only matching
   rows are materialized.
6. **Memory** - results are capped (`max_rows_returned` / page size) and streamed
   in batches; temp spill goes to the configured temp directory. A web request
   returns one page at a time.
7. **Parallel processing** - multi-file scans can be processed in parallel; in
   the measured runs, 20,000 records split into 100 files queried slightly faster
   than the same records in one file.
8. **Optimization** - convert hot data to partitioned Parquet
   (`rakedb convert ... -o ./pq`), narrow files with `pattern`/`date`, select only
   needed columns, and aggregate in one pass.

Measured reference points (from the project's benchmark reports, not from the
2.5 GB scenario): a 30 MB / 20,000-record real JSON corpus queried in
~1.6-2.2 s per query, the same data as Parquet in ~0.13-0.16 s, and a
45 MB / 100,000-record synthetic corpus counted in ~2.2 s on a single-core VM.
Those numbers illustrate scale; they do not predict the 2.5 GB scenario.

## Notes

- No 500-file or 2.5 GB dataset is generated or committed.
- The record is synthetic, not customer data.
- Screenshots: the outputs above are captured terminal results. The web UI
  renders the same queries with syntax highlighting and a results grid; see the
  Documentation section of the app.
