-- Select and order customer records.
-- Source: docs/examples/data/customers.jsonl
SELECT customer_id, name.first AS first, name.last AS last, tier
FROM src ORDER BY customer_id;
