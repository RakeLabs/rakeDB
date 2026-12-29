# Integration Guide

Three ways to integrate rakeDB: as a Python library, as a CLI process, or over
HTTP.

## 1. Python library

```python
from rakedb.config import load_config
from rakedb.engine import DuckDBEngine, JsonMode

cfg = load_config()
with DuckDBEngine(cfg.engine, cfg.json, temp_directory=str(cfg.temp_dir)) as engine:
    result = engine.query_json(
        "/data/dumps",
        "SELECT complaint_type, count(*) AS n FROM {source} GROUP BY 1 ORDER BY 2 DESC",
    )
    for row in result.rows:
        print(row)
```

Use `stream()` for large results:

```python
for batch in engine.stream("SELECT * FROM src", batch_size=10_000):
    for row in batch.rows:
        ...
```

With remote sources, pass a resolver (as the CLI does):

```python
from rakedb.sources import CacheManager, resolve_source_uri
from rakedb.config import load_config

cfg = load_config()
cache = CacheManager(cfg.cache_dir, cfg.cache)

def resolver(uri: str) -> list[str]:
    selection = resolve_source_uri(uri, cache=cache, sftp_config=cfg.sftp, http_config=cfg.http)
    return [str(p) for p in selection.local_paths]

with DuckDBEngine(cfg.engine, cfg.json, remote_resolver=resolver) as engine:
    print(engine.query_json("sftp://user@host/dumps", "SELECT count(*) FROM {source}").rows)
```

## 2. CLI subprocess

```python
import json, subprocess

out = subprocess.run(
    ["rakedb", "query", "SELECT count(*) AS n FROM src", "-s", "/data/dumps", "-f", "json"],
    capture_output=True, text=True, check=True,
).stdout
print(json.loads(out)[0]["n"])
```

The CLI is scriptable: exit code is non-zero on error, `-f json|csv` gives
machine-readable output, and `-o file` writes it directly.

## 3. HTTP API

```bash
rakedb web --host 127.0.0.1
```

Interactive docs: `http://127.0.0.1:8099/api/docs`, OpenAPI at `/api/openapi.json`.

```bash
curl -s http://127.0.0.1:8099/health
curl -s "http://127.0.0.1:8099/schema.json?source=/data/dumps" | head
curl -s -X POST http://127.0.0.1:8099/query \
  -d "sql=SELECT count(*) FROM src" -d "source=/data/dumps"
```

With auth enabled:

```bash
curl -H "Authorization: Bearer $RAKEDB_WEB_TOKEN" http://127.0.0.1:8099/health
curl -u admin:$RAKEDB_WEB_PASSWORD http://127.0.0.1:8099/health
```

Key routes (full list in [API reference](../reference/api-reference.md)):

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | liveness |
| POST | `/query` | run SQL, returns HTML fragment |
| POST | `/query/cancel` | cancel a run |
| GET | `/query/progress?run_id=` | progress JSON |
| GET | `/query/result?run_id=` | stored finished result |
| GET | `/schema.json?source=` | inferred schema JSON |
| GET | `/scan?source=` | file list + schema JSON |
| POST | `/json/tree` | bounded JSON preview |
| POST | `/export` | export result |
| GET | `/history.json` | query history |
| GET/POST | saved queries, sources, storage | management |

CSRF: browser posts must come from the same origin. Non-browser clients without
`Origin`/`Referer` are allowed (auth still applies).

## 4. Embedding the web app

```python
import uvicorn
from rakedb.config import load_config
from rakedb.web.app import create_app

app = create_app(load_config())
uvicorn.run(app, host="127.0.0.1", port=8099)
```

Mount it under a larger app if needed:

```python
from fastapi import FastAPI
parent = FastAPI()
parent.mount("/rakedb", create_app(load_config()))
```

## 5. Notebook / data-science use

```python
import pandas as pd
from rakedb.engine import DuckDBEngine

with DuckDBEngine() as engine:
    engine.create_view("src", "/data/events.jsonl")
    result = engine.query("SELECT * FROM src LIMIT 1000")
    df = pd.DataFrame(result.rows, columns=result.columns)
```

(The engine returns a `QueryResult`; converting to pandas/Arrow is ordinary
Python.)

## 6. Scheduled jobs

```bash
# cron: convert new dumps every night at 02:00, then prune cache
0 2 * * *  cd /srv/rakedb && rakedb convert /data/incoming -o /data/parquet --background
30 3 * * *  cd /srv/rakedb && rakedb clean --cache --yes
```

The converter also has a built-in scheduler (`rakedb convert ... --schedule daily`).

## 7. Operational integration checklist

- Set `RAKEDB_HOME` to a persistent, backed-up location (catalog/audit).
- Put the cache on a disk with room; keep `cache.min_free_bytes` below free space.
- Enable web auth before binding beyond localhost.
- Ship the audit log to your log pipeline (it is JSONL).
- Monitor `/health`.
- Pin dependencies in your deployment.
