-- Unnest nested arrays of objects (IoT metrics).
-- Source: docs/examples/data/iot_readings.jsonl
SELECT device.id AS device, m.metric.name AS metric,
       m.metric.value AS value, m.metric.unit AS unit
FROM src, UNNEST(metrics) m(metric)
ORDER BY 1, 2;
