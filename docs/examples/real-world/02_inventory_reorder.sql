-- Real-world: what needs restocking?
-- Source: docs/examples/data/inventory.jsonl
SELECT sku, on_hand, reserved, on_hand - reserved AS available,
       supplier.lead_time_days AS lead
FROM src WHERE reorder ORDER BY sku;
