# SQL Examples

Runnable SQL files live in `docs/examples/`. Every file was executed against the
dataset named in its header with the shipped build; outputs below are the actual
results.

## Running an example

```bash
# -- ends option parsing so the leading -- comments in the file are not
# mistaken for CLI options
rakedb query -s docs/examples/data/customers.jsonl \
  -- "$(cat docs/examples/basic/01_customers.sql)"

# PowerShell
$sql = Get-Content -Raw docs/examples/basic/01_customers.sql
rakedb query -s docs/examples/data/customers.jsonl -- $sql
```

Or paste it into the web editor with that source selected. In Python:

```python
from rakedb.engine import DuckDBEngine
sql = open("docs/examples/basic/01_customers.sql", encoding="utf-8").read()
with DuckDBEngine() as engine:
    engine.create_view("src", "docs/examples/data/customers.jsonl")
    print(engine.query(sql).rows)
```

## Index

| File | Dataset | Concept |
|---|---|---|
| `basic/01_customers.sql` | customers.jsonl | select + order |
| `basic/02_orders.sql` | orders.jsonl | inspect nested arrays |
| `basic/03_aggregate.sql` | employees.json | GROUP BY + aggregates |
| `intermediate/01_unnest_orders.sql` | orders.jsonl | UNNEST array of objects |
| `intermediate/02_json_functions.sql` | customers.jsonl | struct + JSON functions |
| `advanced/01_iot_metrics.sql` | iot_readings.jsonl | nested array of objects |
| `advanced/02_api_lines.sql` | api_response.json | arrays inside arrays |
| `real-world/01_logs_errors.sql` | app_logs.jsonl | filter failing requests |
| `real-world/02_inventory_reorder.sql` | inventory.jsonl | restock report |

## Expected outputs

### basic/01_customers.sql

```
C-1001 | Maya  | Chen    | gold
C-1002 | Diego | Alvarez | silver
C-1003 | Priya |         | bronze
```

### basic/02_orders.sql

```
O-9001 | shipped   | 2 | 148.99
O-9002 | pending   | 0 | 0.0
O-9003 | shipped   | 3 | 120.5
O-9004 | cancelled | 1 | 349.0
```

### basic/03_aggregate.sql

```
Engineering | 2 | 131500.0
Finance     | 1 | 98000.0
```

### intermediate/01_unnest_orders.sql

```
O-9001 | SKU-1 | 1 | 129.99
O-9001 | SKU-2 | 2 | 19.0
O-9003 | SKU-2 | 1 | 9.5
O-9003 | SKU-3 | 1 | 89.0
O-9003 | SKU-4 | 1 | 24.5
O-9004 | SKU-5 | 1 | 349.0
```

### intermediate/02_json_functions.sql

```
C-1001 | Portland | [first, last] | 2
C-1002 |          | [first, last] | 0
C-1003 | Seattle  | [first, last] | 1
```

### advanced/01_iot_metrics.sql

```
sensor-01 | humidity    | 45.0   | %
sensor-01 | temperature | 21.4   | C
sensor-02 | humidity    | 51.0   | %
sensor-02 | pressure    | 1013.2 | hPa
sensor-02 | temperature | 38.9   | C
sensor-03 | pressure    | 998.4  | hPa
```

### advanced/02_api_lines.sql

```
101 | Consulting | 975.0
101 | Support    | 180.0
102 | Refund     | 0.0
```

### real-world/01_logs_errors.sql

```
2026-12-16 10:00:07+00 | payments | 504 | TimeoutError
```

### real-world/02_inventory_reorder.sql

```
SKU-2 | 8 | 8 | 0 | 14
SKU-5 | 3 | 0 | 3 | NULL
```

## Extending the examples

Add a file under `docs/examples/<level>/`, run it against a source, and append
its output here. Keep examples read-only and dataset-agnostic.
