-- 05 - Advanced: CTEs, windows, deep filtering, JSON round trips.
-- Run: see examples/case-studies/large-json-filesystem/README.md for the command.

-- Events per shipment
SELECT sh.shipment.shipment_id, count(*) AS events
FROM src, UNNEST(shipments) sh(shipment), UNNEST(sh.shipment.events) ev(event)
GROUP BY 1 ORDER BY 1;

-- Window: number each event in order
SELECT sh.shipment.shipment_id, ev.event.status,
       row_number() OVER (PARTITION BY sh.shipment.shipment_id ORDER BY ev.event.at) AS rn
FROM src, UNNEST(shipments) sh(shipment), UNNEST(sh.shipment.events) ev(event)
ORDER BY 1, rn;

-- Payment net (authorization minus refund)
SELECT sum(t.txn.amount) AS net, count(*) AS txns
FROM src, UNNEST(payments.transactions) t(txn);

-- CTE + window over computed line totals
WITH lines AS (
  SELECT it.item.sku,
         it.item.quantity * it.item.unit_price - it.item.discount AS line_total
  FROM src, UNNEST(items) it(item)
)
SELECT sku, line_total, sum(line_total) OVER () AS order_total
FROM lines ORDER BY sku;

-- Filter on a deeply nested value: shipments that were delivered
SELECT shipment_id FROM (
  SELECT sh.shipment.shipment_id AS shipment_id,
         list_transform(sh.shipment.events, lambda e: e.status) AS statuses
  FROM src, UNNEST(shipments) sh(shipment)
)
WHERE list_contains(statuses, 'DELIVERED');

-- JSON round trip: extract a subtree as JSON
SELECT json_extract(to_json(payments), '$.provider.metadata') AS provider_meta FROM src;

-- Shape a new object from nested fields
SELECT it.item.sku,
       struct_pack(brand := it.item.product.brand,
                   category := it.item.product.category) AS product
FROM src, UNNEST(items) it(item) ORDER BY 1;
