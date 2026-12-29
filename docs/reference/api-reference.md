# API Reference

The web API is a FastAPI app. Interactive docs: `/api/docs`; OpenAPI schema:
`/api/openapi.json`. Both are served by rakeDB itself (no CDN): the reference
page is rendered from the live OpenAPI schema, grouped by resource, and works on
isolated networks. All routes require the configured auth dependency (loopback
bypass applies only when auth is disabled).

Form posts must be same-origin from a browser (CSRF check); non-browser clients
without an `Origin`/`Referer` header are allowed.

## System

| Method | Path | Params | Returns |
|---|---|---|---|
| GET | `/health` | - | `{"status":"ok","title":"..."}` |
| GET | `/` | `source` (query) | editor HTML |
| GET | `/api/docs` | - | offline API reference (HTML) |
| GET | `/api/openapi.json` | - | enriched OpenAPI 3.1 schema |
| GET | `/docs` | - | in-app documentation index (HTML) |
| GET | `/docs/{path}` | path relative to `docs/` | rendered Markdown page (HTML) |
| GET | `/docs-assets/{path}` | image path under `docs/` | image file |
| GET | `/favicon.ico`, `/favicon.svg` | - | icon |
| GET | `/session.json` | - | DuckDB version, settings, function count |

## Settings

Runtime settings edited in the web UI are persisted to `<home>/settings.json`
(override the location with `RAKEDB_SETTINGS_FILE`). Precedence: environment
variables (`RAKEDB_*`) > settings file > YAML > defaults. Only values that differ
from the YAML/environment baseline are stored. Secrets, authentication, bind
address and log level are not editable here.

| Method | Path | Params | Returns |
|---|---|---|---|
| GET | `/settings` | `saved`, `reset` (query, status messages) | settings page HTML |
| POST | `/settings` | form: any editable key, e.g. `engine.temp_directory`, `cache.directory`, `cache.staging_directory`, `converter.output_directory`, `engine.memory_limit`, `engine.threads`, `engine.max_temp_size`, `engine.max_rows_returned`, `engine.json_sample_size`, `web.page_size`, `web.max_page_size`, `web.query_timeout_seconds`, `json.mode`, `json.union_by_name`, `json.null_padding`, `json.case_insensitive_keys`, `json.max_rejects_kept`, `cache.max_size_bytes`, `cache.max_age_days`, `cache.min_free_bytes`, `cache.skip_unchanged`, `sftp.*`, `http.*`, `pii.enabled`, `pii.extra_fields`, `audit.enabled`, `audit.log_sql`, `audit.mask_pii_in_logs`, `audit.max_bytes`, `audit.backup_count`, `converter.compression`, `converter.partition_by_date` | 303 to `/settings?saved=N`, or 400 with the page and an error |
| POST | `/settings/reset` | - | 303 to `/settings?reset=1`; deletes the settings file |
| GET | `/settings.json` | - | `{summary:{file,exists,modified,env_managed,updated_at,updated_by}, values, defaults}` |

Validation happens before anything changes: bad numbers, unknown units, an
unwritable or unsafe directory, overlapping storage areas or a page size larger
than the maximum are rejected and the running configuration and settings file
stay untouched. Directory paths must be absolute (or `~/...`), writable, and must
not be a filesystem root, the user's home/working directory, or a folder that
contains the catalog, audit log or settings file.

## Queries

| Method | Path | Params | Returns |
|---|---|---|---|
| POST | `/query` | form: `sql`, `source`, `page=1`, `page_size=100`, `variables`, `functions`, `per_file`, `mode=auto`, `run_id` | results HTML |
| POST | `/query/cancel` | form: `run_id` | `{"cancelled": bool}` |
| GET | `/query/progress` | `run_id` | `{"active", "phase", "done", "total", "elapsed", ...}` |
| GET | `/query/result` | `run_id` | stored result HTML or an empty state |
| POST | `/explain` | form: `sql`, `source`, `variables`, `functions` | plan HTML |
| POST | `/profile` | form: `sql`, `source`, `variables`, `functions` | profile HTML |
| POST | `/export` | form: `sql`, `fmt`, `source`, `variables`, `functions` | file stream |

```bash
curl -X POST http://127.0.0.1:8099/query -d "sql=SELECT count(*) FROM src" -d "source=/data/dumps"
```

## Schema, scan and JSON

| Method | Path | Params | Returns |
|---|---|---|---|
| GET | `/explore` | `source`, `folder`, `q`, `file` | source explorer HTML: file listing, folder rail, preview pane (read-only, no download) |
| GET | `/schema` | `source` | schema page HTML |
| GET | `/schema-partial` | `source`, `compact`, `discover` | schema fragment HTML |
| GET | `/schema.json` | `source` | `{source, row_count_estimate, columns, nested_fields, sample_rows}` |
| GET | `/scan` | `source`, `recursive=true` | `{source, files, file_count, total_size_bytes, schema, error}` |
| GET | `/scan-partial` | `source` | scan fragment HTML |
| GET | `/json` | `source`, `file` (optional; preloads that file) | JSON explorer HTML |
| POST | `/json/tree` | form: `source`, `file` | bounded JSON tree payload or `{error, files}` |

## Saved queries

| Method | Path | Params | Returns |
|---|---|---|---|
| GET | `/queries.json` | `folder`, `q` | `{queries:[{id,name,sql,folder,tags,updated_at}], folders}` |
| POST | `/queries/save` | form: `name`, `sql`, `folder`, `tags`, `id` | `{ok, id}` |
| POST | `/queries/delete` | form: `id` | `{ok}` |

## Sources

| Method | Path | Params | Returns |
|---|---|---|---|
| GET | `/sources` | `edit` (id) | sources page HTML |
| POST | `/sources/save` | form: `kind`, `name`, `id`, `description`, `path`, `host`, `port`, `username`, `remote_path`, `key_path`, `url`, `date`, `pattern`, `password`, `key_passphrase` | saved-list HTML |
| POST | `/sources/connect` | same non-secret fields + `password`, `key_passphrase` | 303 to `/?source=...` |
| POST | `/sources/delete` | form: `id` | saved-list HTML |
| POST | `/sources/test` | form: `id`, `saved`, `kind`, `path`, `host`, ... | test result HTML |
| POST | `/sources/use` | form: `id`, `redirect`, `redirect_to` | source HTML or 303 |

Passwords are accepted but never stored in the catalog; they go to the OS keyring
or are kept for the process only.

## SFTP / HTTP browsing

| Method | Path | Form fields |
|---|---|---|
| GET | `/sftp` | - (SFTP browser page) |
| POST | `/sftp/browse` | `host`, `port`, `username`, `password`, `key_path`, `key_passphrase`, `remote_path`, `date`, `pattern`, `recursive` |
| POST | `/sftp/use` | same (no `recursive`) |
| POST | `/sftp/pull` | same + `mode=direct\|auto\|stage` |
| POST | `/http/browse` | `url`, `date`, `pattern`, `recursive` |
| POST | `/http/use` | `url`, `date`, `pattern` |
| POST | `/http/pull` | `url`, `date`, `pattern`, `recursive` |

## Functions

| Method | Path | Params | Returns |
|---|---|---|---|
| GET | `/functions` | - | functions page HTML |
| GET | `/functions.json` | - | list of `{name, type, signatures, description, ...}` |
| POST | `/functions/validate` | form: `name`, `args`, `body` | `{ok, error?}` |

## Storage

| Method | Path | Params | Returns |
|---|---|---|---|
| GET | `/storage.json` | - | `{areas:[{key,label,bytes,files,exists,paths}], total_bytes, total_files}` |
| POST | `/storage/clear` | form: `kind` (`cache`, `staging`, `temp`, `all`) | storage card HTML |

## History

| Method | Path | Params | Returns |
|---|---|---|---|
| GET | `/history` | `n=100` | history page HTML |
| GET | `/history.json` | `n=100` | list of history records (with `event_id`) |
| POST | `/history/clear` | form: `before` (`YYYY-MM-DD`, local) | 303 to `/history?cleared=...` |
| POST | `/history/clear-all` | - | 303 or JSON `{ok, removed}` |
| POST | `/history/delete` | form: `event_id` | 303 or JSON `{ok, removed}` |

## Status codes

| Code | Meaning |
|---|---|
| 200 | success |
| 303 | redirect after a form action |
| 400 | invalid source/sql/settings (`HTTPException` detail or settings page) |
| 401 | authentication required |
| 403 | cross-origin request or disallowed source/host |
| 404 | unknown route |

## Python client

The engine itself is the best client for local work; for HTTP use any client:

```python
import httpx
r = httpx.post("http://127.0.0.1:8099/query",
               data={"sql": "SELECT count(*) FROM src", "source": "/data/dumps"})
print(r.text)
```

With auth: `headers={"Authorization": "Bearer <token>"}`.
