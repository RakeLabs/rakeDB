-- Two levels of arrays inside one API document.
-- Source: docs/examples/data/api_response.json
SELECT d.item.id AS invoice, li.line.description AS descr,
       li.line.hours * li.line.rate AS amount
FROM src, UNNEST(data) d(item), UNNEST(d.item.line_items) li(line)
ORDER BY 1, 2;
