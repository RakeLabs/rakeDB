-- 02 - Object manipulation: customer identity, loyalty, addresses, nulls.
-- Run: see examples/case-studies/large-json-filesystem/README.md for the command.

-- Customer identity
SELECT customer.id, customer.name.first AS first, customer.name.last AS last, customer.email FROM src;

-- Loyalty object
SELECT customer.loyalty.tier, customer.loyalty.points FROM src;

-- Addresses: array of objects
SELECT a.address.type, a.address.city, a.address.region, a.address.geo.lat
FROM src, UNNEST(customer.addresses) a(address)
ORDER BY a.address.type;

-- The billing address only
SELECT a.address.line1, a.address.city
FROM src, UNNEST(customer.addresses) a(address)
WHERE a.address.type = 'billing';

-- JSON functions on an object
SELECT json_keys(to_json(customer)) AS customer_keys,
       json_extract_string(to_json(customer), '$.loyalty.tier') AS tier
FROM src;

-- Optional / NULL properties (line2 of the billing address is null, notes is null)
SELECT customer.addresses[1].line2 AS billing_line2,
       customer.addresses[2].line2 AS shipping_line2,
       notes AS order_notes
FROM src;
