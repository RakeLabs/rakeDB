-- Expand an array of objects into rows.
-- Source: docs/examples/data/orders.jsonl
SELECT o.order_id, it.item.sku AS sku, it.item.qty AS qty,
       it.item.qty * it.item.unit_price AS gross
FROM src o, UNNEST(o.items) it(item)
ORDER BY 1, 2;
