-- Real-world: surface failing requests from application logs.
-- Source: docs/examples/data/app_logs.jsonl
SELECT ts, service, request.status AS status, error.type AS err
FROM src
WHERE request.status >= 500 OR error IS NOT NULL
ORDER BY ts;
