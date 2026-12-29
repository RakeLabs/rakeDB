-- Mix struct access with JSON functions.
-- Source: docs/examples/data/customers.jsonl
SELECT customer_id,
       json_extract_string(to_json(address), '$.city') AS city,
       json_keys(to_json(name)) AS name_keys,
       json_array_length(to_json(phones)) AS n_phones
FROM src ORDER BY customer_id;
