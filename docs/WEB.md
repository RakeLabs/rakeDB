# Web UI

FastAPI + HTMX + CodeMirror. No heavy SPA. Enterprise DB-client workbench with a
token-driven design system and a light/dark theme toggle (top bar, remembered per browser).

```
rakedb web --host 127.0.0.1 --port 8099
rakedb-web   # uvicorn entry
```

There is no implicit default source: pick a saved connection or enter a path in the
editor. Selecting an SFTP/HTTP connection only lists it; data is fetched when a
query runs (streamed in bounded windows for scans, or staged to Parquet for global SQL).

## Layout
* Persistent sidebar: **SQL Editor**, **Schema**, **History**, API.
* `/` SQL Editor workbench: source toolbar, schema navigator (searchable nested tree, click field to insert), query tabs, CodeMirror editor, action bar (Run / Stop / elapsed time / remote mode / Explain / History dropdown / rows / export), resizable splitter, results pane, status bar.
* `/schema` separate Schema explorer page: dynamic source form, saved-connection picker, scan panel, typed column table, nested field tree, sample records.
* `/json` JSON Explorer: open one file from a path/folder/glob (or paste JSON) as a collapsible tree; click any node to get its JSONPath, typed SQL access and `json_extract` path, plus a map-document view (`rakedb_key` + row expression) when the file looks like an id-keyed dump. The editor's **JSON** button opens it for the current source.
* `/functions` page: local function manager (define / edit / delete, stored in this browser and sent with every query), searchable DuckDB function catalog and session settings.
* The left navigation collapses from the top-bar button (remembered per browser) to give queries the full width.
* Results pane tabs: **Results** (typed grid with row numbers, numeric right-alignment, sortable columns, page filter plus per-column filter chips from the right-click menu, column show/hide/pin/reorder/resize, row selection, double-click cell copy, server-side pagination), **JSON** (typed values, nulls preserved), **Text** (TSV), **Profile** (per-column statistics over the full result: null %, distinct, min/max, top values) and **Messages** (status, totals, page, duration, source, SQL echo). **Explain** renders a **Query plan** tab.
* Nested values (structs, lists, maps) can be expanded in a tree inspector with copyable JSON paths; **Copy as** and **Download** export the visible page (or the checked rows) as TSV/CSV/JSON/Markdown.
* Navigating away from the editor does not lose a query: runs continue on the server and the editor re-attaches by run id, restoring the running progress or the finished result (kept for 30 minutes) when you return.
* Query history dropdown and `/history` page backed by the audit log (delete individual entries, clear by date, or clear all query history; other audit events are kept).
* Export CSV/JSON/Parquet/Excel from the editor (`/export`).

Removed from the UI: file browser, dates browser, and one-click filters.

## Source
The source field / `?source=` / form field. There is no implicit default. Accepts a
single file, directory, glob, `sftp://`, `http(s)://`, or multiple sources. Temp view `src`.
Remote selections are listed lazily; a query streams a bounded window per query for
plain scans, or stages compact Parquet in batches when the SQL needs global
semantics (aggregates, `GROUP BY`, `ORDER BY`, joins, CTEs). Prefer the mode
selector (`Auto` / `Stream` / `Stage` / `Direct`). `Stream` is automatically
upgraded to `Stage` when the SQL needs a global pass, and the result shows a
notice instead of silently returning per-window values. The `per-file` checkbox
keeps per-file semantics (one query per file) for fault isolation and breakdowns;
it asks for confirmation on large selections and reports live `done/total` progress.
`Stop` interrupts DuckDB and the remote loops, including between per-file queries.

## Authentication (required before beyond localhost)
`web.auth_enabled=true`. Bearer `RAKEDB_WEB_TOKEN` or HTTP Basic `RAKEDB_WEB_PASSWORD` (+ `basic_username`). `allow_localhost_no_auth`. **`run()` refuses to bind beyond localhost without auth.** `/health` is unauthenticated.

```
rakedb web --host 0.0.0.0 --auth
RAKEDB_WEB_TOKEN=...   # or RAKEDB_WEB_PASSWORD=...
```
Use TLS/reverse proxy in production.

### Security model
* Requests from an explicit loopback client are the only ones that can use the
  `allow_localhost_no_auth` development bypass. A missing client address is never
  treated as localhost, and enabling `auth_enabled` disables the bypass entirely.
* Browser form posts must be same-origin (Origin/Referer); responses set
  `Content-Security-Policy`, `X-Frame-Options: DENY`, `nosniff` and a same-origin
  referrer policy. HTMX and CodeMirror are vendored under `rakedb/web/static/vendor/`
  and served from the app, so the UI works with no internet access and the CSP
  needs no third-party script/style hosts (the page makes no external requests).
* **Local files and remote URLs are readable by design** (this is a DB workbench).
  On a shared or exposed deployment, opt into allowlists:

  ```yaml
  web:
    allowed_source_roots: ["/data/dumps", "/mnt/warehouse"]
    allowed_remote_hosts: ["dumps.example.com", "sftp.example.com"]
  ```

  Empty lists mean unrestricted (the default, matching desktop use). With a root
  allowlist, paths/globs must resolve inside one of the roots; with a host
  allowlist, `sftp://` and `http(s)://` URLs must match one of the hosts.
* Web queries get a default `web.query_timeout_seconds` (300s) so one request
  cannot pin a worker indefinitely. Set `0` to disable.
* When `pii.enabled` is true, schema sample rows, query results and text exports
  (CSV/JSON/Excel) are masked. Parquet export is refused in that mode because
  masking cannot be applied to streaming typed Parquet.
* Exports are written to a per-request temp directory that is deleted after the
  response is streamed.
* Audit logs rotate at `audit.max_bytes` with `audit.backup_count` backups, and
  URI userinfo/query strings are redacted before logging.

## API
`POST /query`, `POST /query/cancel`, `POST /explain`, `POST /profile`, `GET /json`, `POST /json/tree`, `GET /schema`, `GET /schema-partial`, `GET /schema.json`, `GET /scan`, `GET /scan-partial`, `POST /export`, `GET /history`, `GET /history.json`, `POST /history/clear`, `POST /history/clear-all`, `POST /history/delete`, `GET /functions`, `GET /functions.json`, `GET /session.json`, `GET /queries.json`, `POST /queries/save`, `POST /queries/delete`, `GET /storage.json`, `POST /storage/clear`, `GET /settings`, `POST /settings`, `POST /settings/reset`, `GET /settings.json`, `GET /health`, `GET /api/docs`, `GET /api/openapi.json`.

`/api/docs` is a self-contained API reference rendered from the live OpenAPI schema (no CDN assets), so it also works on isolated networks. Settings saved from `/settings` are stored in `<home>/settings.json` (`RAKEDB_SETTINGS_FILE`) and override YAML/defaults, never environment variables.


## Sources and editor source tabs
* `/sources`: saved connections manager (local / SFTP / HTTP), add, edit, use, delete, plus a **Cache & temporary files** card that shows the size of the download cache, staged Parquet and query temp (DuckDB spill, JSON map cache, cleaned JSONL) and clears any of them. `rakedb clean` does the same from the CLI. The catalog, audit log, saved connections and exported Parquet are never removed; files held open by a running query are kept and reported.
* Saved SFTP connections keep only non-secret fields (host, port, username, remote
  path, key path, date, pattern) in the catalog. If a password is supplied when
  saving, it is written to the OS keyring (`keyring` optional dependency; service
  `sftp.password_keyring_service`, default `rakedb`) and is never stored in
  config, the catalog, logs or audit records. Without `keyring`, the connection is
  still saved and the password must come from `RAKEDB_SFTP_PASSWORD` or an env
  var named by `sftp.password_env`.
* Editor Source tabs: **Local**, **SFTP**, **HTTP / URL**, **Saved** - browse, pull to cache, save connection.
* `/sftp`: ad-hoc remote browser/pull page.
* Changing a source (manual, saved connection, or pull) refreshes the schema navigator automatically.

See `docs/SOURCES.md` and `docs/SFTP.md`.

## Functions & session (`/functions`)
* Searchable catalog of every DuckDB function and rakeDB macro with type badges, signatures and descriptions.
* Session settings table (name / value / description), searchable.
* `GET /functions.json` and `GET /session.json` for automation.

## Query variables
The editor **Variables** panel defines named values sent with each query. They are applied server-side as `SET VARIABLE "name" = <literal>` and read with `getvariable('name')`. Names must be identifiers; values are always bound as literals (never raw SQL). Variables persist in the browser and are included in Run, Explain and Export.

Identifiers (table or column names) cannot be bound as parameters, so use DuckDB's table functions for dynamic names:

```sql
SELECT * FROM query_table(getvariable('table_name')) LIMIT 100;   -- table name from a variable
FROM query(getvariable('sql_text'));                              -- whole SQL from a variable
SELECT COLUMNS(getvariable('column_regex')) FROM src;             -- columns matching a regex
```

## Editor tools
* Autocomplete (Ctrl-Space) over SQL keywords, functions and macros. After a table alias (`FROM src g` ? `g.`) it suggests that table's columns (from the current schema), and the hint opens automatically when you type the dot.
* Query tabs (Ctrl-T new, Ctrl-W close, Alt+?/? switch), Ctrl-Enter run (runs only the selection when text is selected), Shift-Ctrl-Enter explain.
* **Command palette** (Ctrl-K): run, explain, format, save/open queries, insert snippets, switch tabs, toggle theme/sidebar/schema, jump to pages.
* **Format** (Ctrl-Shift-F) pretty-prints the editor or the selection with the vendored SQL formatter.
* **Saved queries**: server-side library in the catalog with folders, tags, search and delete (`/queries.json` for automation).
* **Snippets**: reusable SQL fragments, built-in plus your own (stored in this browser), inserted at the cursor.
* **Keyboard cheatsheet** (`?` outside the editor) lists every shortcut.
* Results: sortable columns, column show/hide/pin/reorder/resize, filter chips, nested JSON inspector, row selection, **Copy as** / **Download** TSV/CSV/JSON/Markdown, double-click a cell to copy.

