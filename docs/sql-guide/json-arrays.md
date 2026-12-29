# Working with JSON Arrays

JSON arrays become `LIST`s: index them, slice them, unnest them into rows, filter
and transform them, and aggregate their values.

Examples use `docs/examples/data/orders.jsonl` (4 e-commerce orders with an
`items` array, an empty order, nullable payment/shipping).

## Reading arrays

```sql
SELECT order_id, status, len(items) AS n_items, total
FROM src ORDER BY order_id;
```

| order_id | status | n_items | total |
|---|---|---|---|
| O-9001 | shipped | 2 | 148.99 |
| O-9002 | pending | 0 | 0.0 |
| O-9003 | shipped | 3 | 120.5 |
| O-9004 | cancelled | 1 | 349.0 |

`json_array_length(to_json(items))` gives the same count for JSON values.

## Accessing elements (1-based)

```sql
SELECT order_id, items[1].sku AS first_sku FROM src ORDER BY order_id;
-- O-9001 SKU-1 / O-9002 NULL / O-9003 SKU-3 / O-9004 SKU-5

SELECT [10,20,30][2] AS second;      -- 20
SELECT [10,20,30][1:2] AS slice;    -- [10, 20]
```

Out-of-range access returns `NULL`, not an error.

## Expanding arrays: UNNEST

```sql
SELECT o.order_id, it.item.sku AS sku, it.item.qty AS qty,
       it.item.qty * it.item.unit_price AS gross
FROM src o, UNNEST(o.items) it(item)
ORDER BY 1, 2;
```

```
O-9001 | SKU-1 | 1 | 129.99
O-9001 | SKU-2 | 2 | 19.0
O-9003 | SKU-2 | 1 | 9.5
O-9003 | SKU-3 | 1 | 89.0
O-9003 | SKU-4 | 1 | 24.5
O-9004 | SKU-5 | 1 | 349.0
```

With ordinality:

```sql
SELECT o.order_id, i.idx, i.item.sku
FROM src o, UNNEST(o.items) WITH ORDINALITY AS i(item, idx)
ORDER BY 1, 2;
```

`UNNEST` in the select list also works: `SELECT order_id, unnest(items).sku FROM src;`

## Filtering array elements

```sql
SELECT order_id, list_filter(items, lambda i: coalesce(i.discount, 0) > 0) AS discounted
FROM src ORDER BY 1;
```

`list_filter` keeps elements that satisfy the predicate; `list_contains` tests
membership:

```sql
SELECT order_id FROM src
WHERE list_contains(list_transform(items, lambda i: i.sku), 'SKU-2');
-- O-9001, O-9003
```

## Aggregating array values

```sql
SELECT o.order_id,
       sum(it.item.qty * it.item.unit_price - coalesce(it.item.discount, 0)) AS computed
FROM src o, UNNEST(o.items) it(item)
GROUP BY 1 ORDER BY 1;
```

```
O-9001 | 147.99
O-9003 | 120.5
O-9004 | 349.0
```

(O-9002 has no items, so it has no group row.)

Per-order list aggregates:

```sql
SELECT order_id, list_aggregate(list_transform(items, lambda i: i.qty), 'sum') AS qty_total
FROM src ORDER BY 1;
```

## Transforming arrays

```sql
-- keep the shape, extract one field per element
SELECT order_id, list_transform(items, lambda i: i.sku) AS skus FROM src ORDER BY 1;
-- O-9001 [SKU-1, SKU-2] / O-9002 [] / O-9003 [SKU-3, SKU-4, SKU-2] / O-9004 [SKU-5]

-- flatten one level
SELECT flatten([[1,2],[3]]) AS flat;    -- [1, 2, 3]

-- sort + deduplicate
SELECT list_sort(list_distinct([3,1,3,2])) AS sorted;   -- [1, 2, 3]
```

## Empty arrays and NULLs

```sql
SELECT order_id, items IS NULL AS null_items, len(coalesce(items, [])) AS n
FROM src ORDER BY 1;
-- every row: null_items=false; O-9002 has n=0
```

`len(NULL)` is `NULL`; `coalesce(x, [])` treats missing and empty alike.

## Accessing fields of arrays of objects

```sql
SELECT order_id, payment.method AS method, shipping.address.city AS city
FROM src ORDER BY 1;
```

```
O-9001 | card   | Portland
O-9002 | NULL   | Austin
O-9003 | paypal | Portland
O-9004 | card   | NULL
```

## Practical use case

Top customers by shipped revenue:

```sql
SELECT customer.name AS customer,
       sum(it.item.qty * it.item.unit_price - coalesce(it.item.discount, 0)) AS revenue
FROM src o, UNNEST(o.items) it(item)
WHERE o.status = 'shipped'
GROUP BY 1 ORDER BY revenue DESC;
```

## Common mistakes

| Mistake | Fix |
|---|---|
| `items[0]` | indexes start at 1 |
| Expecting `UNNEST` to keep empty-array rows | it drops them; use a lateral left join |
| `list_transform` on `NULL` | returns `NULL`; `coalesce` first |
| Summing after filtering in the select list | aggregate after `UNNEST` |
| Trying to `UPDATE` the array | select a transformed copy |
