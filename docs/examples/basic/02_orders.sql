-- Inspect orders and their item counts.
-- Source: docs/examples/data/orders.jsonl
SELECT order_id, status, len(items) AS n_items, total
FROM src ORDER BY order_id;
