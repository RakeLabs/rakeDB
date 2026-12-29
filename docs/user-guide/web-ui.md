# Web UI Guide

Start the server and open http://127.0.0.1:8099:

```bash
rakedb web
```

## Layout

![rakeDB SQL editor](../images/screenshots/editor.jpeg)

*The SQL editor: grouped sidebar, current-source chip in the top bar, source bar,
schema navigator, query tabs, editor, action bar and results pane.*

- **Sidebar**: grouped into *Workspace* (SQL Editor, History), *Data* (Sources,
  Explorer, Schema, JSON), *Reference* (Functions, Documentation) and *System*
  (Settings). It is collapsible and the state is remembered per browser.
- **Top bar**: page title, current source chip, theme toggle (light/dark), API
  link. The source chip shows the active data source and opens Explorer.
- **SQL Editor**:
  - Source bar with Local / SFTP / HTTP / Saved tabs, hand-off buttons to
    Explorer, Schema and JSON, scan hint and scan/schema refresh.
  - Schema navigator (searchable nested tree; click a field to insert SQL).
  - Query tabs, CodeMirror editor, action bar.
  - Results pane with tabs and a resizable splitter.
  - Status bar.

## Connected data workflow

The interface keeps one selected source across the data workspace so the same
files carry through every step:

1. **Sources** (`/sources`) - create or pick a saved connection, then use it in
   SQL or open it in Explorer.
2. **Explorer** (`/explore`) - inspect the files behind the source, filter them,
   read a bounded JSON preview, and hand the selected file to JSON, Schema or
   the SQL editor.
3. **Schema** (`/schema`) - review inferred columns and nested fields; click a
   field to copy its SQL expression.
4. **JSON Explorer** (`/json`) - inspect a document as a tree and copy its
   JSONPath, typed SQL access or `json_extract` expression.
5. **SQL Editor** (`/`) - run queries against the same source; open Explorer,
   Schema or JSON at any time without retyping the path.

The active source is kept in browser storage (`rakedb_source`) and shown in the
top-bar chip; pages opened from a source link carry it as `?source=`. The server
still validates every path on each request.

![Source explorer](../images/screenshots/explore.jpeg)

*Source explorer: folder rail, filtered file table with per-file Preview /
JSON / Schema / Query actions, and a bounded JSON preview.*

![Schema explorer](../images/screenshots/schema.jpeg)

*Schema explorer: stat strip, columns table and nested field tree.*

![JSON Explorer](../images/screenshots/json-explorer.jpeg)

*JSON Explorer: collapsible document tree with JSONPath and SQL expressions for
the selected node.*

## First query

1. Click **Local** and enter a path (or pick a **Saved** connection).
2. Check the file list/schema panel that appears under the source bar.
3. Type SQL, for example `SELECT * FROM src LIMIT 100`.
4. Press **Run** or `Ctrl+Enter`.
5. Read the **Results** tab; switch to **JSON**, **Text**, **Profile** or
   **Messages**.

The editor also remembers your tabs, last source and local functions in
`localStorage`.

## Source tabs

| Tab | What it does |
|---|---|
| Local | path/date/pattern, Use, Save connection |
| SFTP | host/port/user/path/key/password/date/pattern; Browse, Use, Pull, Save |
| HTTP / URL | URL/date/pattern; Browse, Use, Pull, Save |
| Saved | pick a saved connection and Use it |

**Use** selects without downloading; data is fetched when a query runs.

## Running and stopping

- **Run**: execute (selection only when text is selected).
- **Stop**: cancel the running query. The button shows `Stopping.` and disables
  until the server confirms; the progress line shows the current phase.
- **Explain**: show the DuckDB plan.
- **Format**: format SQL (vendored sql-formatter).
- **Profile** tab: per-column statistics for the result.
- If you navigate away, the run continues; return and the editor re-attaches
  (progress or finished result, kept for 30 minutes).

## Results workbench

- Typed grid with row numbers, server-side pagination, page filter.
- Column menu: pin, hide, reorder, resize.
- Row selection and **Copy as / Download** (TSV, CSV, JSON, Markdown).
- Expand nested JSON cells in the JSON inspector.
- Export CSV / JSON / Parquet / Excel.

## Keyboard shortcuts

| Keys | Action |
|---|---|
| `Ctrl+Enter` | Run (selection if any) |
| `Shift+Ctrl+Enter` | Explain |
| `Ctrl+.` | Stop the running query |
| `Ctrl+K` | Command palette |
| `Ctrl+Shift+F` | Format SQL |
| `Ctrl+Space` | Autocomplete |
| `Ctrl+T` / `Ctrl+W` | New / close query tab |
| `?` | Shortcut cheatsheet |
| `Esc` | Close menus/dialogs |

## Other pages

- **Sources** (`/sources`): saved connection manager (Use, Explore, Edit, Test,
  Delete) with a connection-type picker (Local files, SFTP server, HTTP / URL)
  and a grouped form, plus the cache & temporary storage card.
- **Explorer** (`/explore`): browse the files in a source, filter by name or
  folder, preview a file's JSON shape, and hand off to JSON, Schema or Query.
- **Schema** (`/schema`): source picker, stat strip, column table with filter,
  nested field tree, sample records.
- **JSON Explorer** (`/json`): open one file from a source (or paste JSON) as a
  collapsible tree with JSONPath, typed SQL access and `json_extract` path.
- **Functions** (`/functions`): searchable DuckDB function catalog, session
  settings and your local function manager (stored in the browser).
- **History** (`/history`): audit-backed query list; delete one entry, clear by
  date or clear all query history.
- **Documentation** (`/docs`): this documentation, rendered in the app.
- **Settings** (`/settings`): storage locations, engine limits, query
  workspace defaults, JSON handling, download cache, remote timeouts, privacy
  and converter defaults. See [Settings](#settings) below.

## Settings

![Settings page](../images/screenshots/settings.jpeg)

*The Settings page: section index on the left, grouped editable fields with
defaults and environment badges, and the disposable-storage card.*

The Settings page edits runtime options and persists them to a small JSON file,
`<home>/settings.json` (change the location with `RAKEDB_SETTINGS_FILE`). New
queries pick up saved values immediately; nothing needs a restart.

- **Storage & paths**: temporary/spill directory, download cache directory,
  staged Parquet directory and the converter output directory. Leave a field
  blank to use the default shown under it. Paths must be absolute (or start with
  `~/`), writable, and must not be a filesystem root, your home or working
  directory, a folder containing the catalog/audit log/settings file, or an
  area that overlaps another storage area.
- **Query engine**: memory limit, worker threads, maximum temp size, result row
  cap and JSON schema sample size.
- **Web workspace**: default and maximum page size, server-side query timeout.
- **JSON handling, download cache, remote sources, privacy & audit, converter**:
  the matching YAML options with validation (for example `20GB`, `512MB`).
- **Disk usage**: the same cache/staging/temp card as on Sources, with per-area
  **Clear** actions.

Behavior details:

- **Precedence**: environment variables (`RAKEDB_*`) override the settings
  file, which overrides YAML and defaults. Fields managed by an environment
  variable are shown read-only with the variable name.
- **Validation before change**: invalid numbers, unknown size units, an
  unwritable directory or a cross-field conflict (page size above the maximum,
  overlapping storage areas) reject the whole form with an inline error. The
  running configuration and the settings file are left untouched.
- **Modified badges** mark fields that differ from the YAML/environment
  baseline. **Reset to defaults** deletes the settings file and restores that
  baseline.
- **Not editable here** by design: secrets, authentication, bind address/port
  and log level - those stay in YAML/environment managed by the deployment.

The API reference at `/api/docs` is generated from the live OpenAPI schema and
rendered locally (no CDN), so it works on isolated networks; `/api/openapi.json`
serves the same schema as JSON.

![API reference](../images/screenshots/api-docs.jpeg)

*The API reference: endpoints grouped by resource with a filterable index,
method badges, parameters, form fields and responses.*

![Documentation browser](../images/screenshots/docs-home.jpeg)

*Clicking Documentation in the sidebar opens the in-app guide: navigation on the
left, the rendered page on the right.*

## States and feedback

- **Empty**: Explorer, Schema and saved connections explain what to do next
  instead of showing a blank table.
- **Loading and busy**: while a query runs, the Run control hands over to a Stop
  button which shows `Stopping.` and is disabled until the server confirms
  cancellation; the scan hint reports which files were discovered.
- **Errors**: failed queries render an inline alert card in the results pane
  (`role="alert"`) with the engine message and a reminder that nothing was
  changed; errors that prevent a query from starting (for example a source
  outside the allowlist) use the same alert card.
- **No rows**: a valid query that matches nothing shows the results header with
  `0 rows` and an empty-state message in the grid.
- **Toasts**: short confirmations and warnings in the SQL editor (source
  updated, query already finished, stopping query, invalid variable or function
  name) appear as auto-dismissing toasts rather than blocking alerts. Copy
  buttons in Explorer, Schema and JSON Explorer change their label or icon
  briefly to confirm a copy.

## Authentication

- Loopback-only usage can run without auth (`allow_localhost_no_auth`).
- Set `RAKEDB_WEB_TOKEN` (bearer) or `RAKEDB_WEB_PASSWORD` (basic) and enable
  `web.auth_enabled` before exposing the server.
- rakeDB refuses to bind beyond localhost without auth.

## Themes and accessibility

Light/dark theme follows the OS by default and can be toggled; the choice is
remembered. Pages use semantic headings, labelled controls and keyboard-focusable
elements with a visible focus ring on links, buttons, tabs and form fields.
Essential row and column actions (for example the results column menu and
Explorer file actions) are always visible, not hover-only. The sidebar collapses
to an icon rail on narrow windows and the editor moves source options behind an
**Options** button.

## Common problems

| Symptom | Fix |
|---|---|
| 401 Authentication required | enable auth env vars or use `127.0.0.1` |
| Source not allowed (403) | the path/host is outside the configured allowlist |
| Query seems stuck | check the progress line; Stop or wait for the timeout |
| Stop does not return instantly | the current DuckDB phase must finish its interrupt; per-file loops check between files |
