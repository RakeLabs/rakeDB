-- 01 - Basic queries: root fields, counts, filtering, totals.
-- Run: see examples/case-studies/large-json-filesystem/README.md for the command.

-- Root-level properties
SELECT order_id, order_number, placed_at, status, currency FROM src;

-- How many records did the source produce?
SELECT count(*) AS records FROM src;

-- Filter on a root field
SELECT order_id, status FROM src WHERE status = 'PARTIALLY_SHIPPED';

-- Root-level object
SELECT totals.subtotal, totals.tax, totals.grand_total FROM src;

-- Array length + element access
SELECT len(tags) AS n_tags, tags[1] AS first_tag FROM src;

-- Boolean flags inside a nested object
SELECT metadata.flags.gift, metadata.flags.fragile FROM src;
