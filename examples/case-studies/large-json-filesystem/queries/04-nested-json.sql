-- 04 - Nested JSON: product attributes, variants, payments, shipping events.
-- Run: see examples/case-studies/large-json-filesystem/README.md for the command.

-- Product attributes: object inside object
SELECT it.item.product.name, it.item.product.attributes.switch.type,
       it.item.product.attributes.switch.actuation_g
FROM src, UNNEST(items) it(item)
WHERE it.item.product.attributes.switch IS NOT NULL;

-- Another nested object
SELECT it.item.product.name, it.item.product.attributes.dimensions_cm.width
FROM src, UNNEST(items) it(item)
WHERE it.item.product.attributes.dimensions_cm IS NOT NULL;

-- Variants (size is null for two products)
SELECT it.item.sku, it.item.variant.color, it.item.variant.size
FROM src, UNNEST(items) it(item) ORDER BY 1;

-- Payment provider metadata (nested object with an array)
SELECT payments.provider.name, payments.provider.metadata.risk.score,
       payments.provider.metadata.risk.flags
FROM src;

-- Multiple payment transactions
SELECT t.txn.txn_id, t.txn.type, t.txn.amount, t.txn.card.last4
FROM src, UNNEST(payments.transactions) t(txn) ORDER BY 1;

-- Shipment tracking events with nested locations
SELECT sh.shipment.shipment_id, ev.event.status, ev.event.location.city AS city
FROM src, UNNEST(shipments) sh(shipment), UNNEST(sh.shipment.events) ev(event)
ORDER BY 1, ev.event.at;
