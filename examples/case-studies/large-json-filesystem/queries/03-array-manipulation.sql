-- 03 - Array manipulation: items, line totals, transforms, empty arrays.
-- Run: see examples/case-studies/large-json-filesystem/README.md for the command.

-- Array length and first element
SELECT len(items) AS n_items, items[1].sku AS first_sku FROM src;

-- Expand the array of objects into rows
SELECT it.item.line_id, it.item.sku, it.item.quantity, it.item.unit_price
FROM src, UNNEST(items) it(item) ORDER BY 1;

-- Compute a line total per item
SELECT it.item.sku,
       it.item.quantity * it.item.unit_price - it.item.discount AS line_total
FROM src, UNNEST(items) it(item) ORDER BY 1;

-- Keep the shape: extract one field per element
SELECT list_transform(items, lambda i: i.sku) AS skus FROM src;

-- Filter elements
SELECT list_filter(items, lambda i: i.quantity > 1) AS multi_quantity FROM src;

-- Empty array: SHP-2 has no tracking events
SELECT sh.shipment.shipment_id, len(sh.shipment.events) AS n_events
FROM src, UNNEST(shipments) sh(shipment) ORDER BY 1;
