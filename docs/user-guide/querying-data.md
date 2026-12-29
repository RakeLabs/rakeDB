# Querying Data

## The CLI

```bash
rakedb query "SELECT * FROM src LIMIT 10" -s /data/dumps
```

| Option | Meaning |
|---|---|
| `[sql]` | SQL text; omit for the interactive REPL |
| `--source/-s` | source for the temp view `src` |
| `--format/-f` | `table` (default), `json`, `csv` |
| `--output/-o` | write rendered output to a file |
| `--limit/-n` | max rows to render (default 1000) |
| `--max-rows` | engine cap on returned rows |
| `--timeout` | statement timeout in seconds |
| `--strict` | strict JSON: any malformed record aborts |
| `--mask-pii` | mask PII in output |
| `--explain` | show the DuckDB plan instead of executing |
| `--date`, `--pattern` | remote listing options for `sftp://` sources |
| `--var name=value` | DuckDB variable, read with `getvariable('name')`; repeatable |
| `--per-file` | run the query once per file, tag rows with `_rakedb_file` |
| `--read-only/--no-read-only` | read-only mode (default on) |
| `--no-audit` | do not write an audit record |

### Interactive REPL

```bash
rakedb query -s /data/dumps
```

Enter SQL statements terminated by `;`. Useful for exploring without retyping the
source.

### Understanding the source view

`--source` creates a temp view `src` before your SQL runs. Without it, query files
directly:

```bash
rakedb query "SELECT count(*) FROM read_json_auto('/data/dumps/*.jsonl', format='newline_delimited')"
```

### Multiple statements and comments

The validator inspects every statement; all must be read-only. Comments and
quoted literals are ignored by the validator, so `-- note` and string literals
containing keywords are safe.

### Query variables

```bash
rakedb query "SELECT getvariable('region') AS region" --var region=EU
```

### Per-file execution

```bash
rakedb query "SELECT count(*) AS n FROM src" -s /data/dumps --per-file
```

Returns one row per file (with `_rakedb_file`). Aggregates are computed per file,
not globally - the CLI and web UI say so in the output.

### Explain and profile

```bash
rakedb query "SELECT * FROM src WHERE customer_id LIKE '2517%'" -s /data/dumps --explain
```

The web editor adds a **Profile** tab with per-column statistics.

## The web editor

1. Open `rakedb web` and go to the SQL Editor.
2. Choose a source (Source bar, Local/SFTP/HTTP/Saved tabs).
3. Write SQL (CodeMirror; autocompletion for tables/columns).
4. Press **Run** (`Ctrl+Enter` runs the selection when text is selected).
5. Watch elapsed time and the live progress line; press **Stop** to cancel.
6. Inspect the **Results**, **JSON**, **Text**, **Profile** and **Messages** tabs.

Results are paginated server-side; the grid supports filtering, column menus, row
selection and export. A running query is tracked by run id: navigating away and
back restores its progress or its finished result (kept for 30 minutes).

## Pagination

The web UI shows one page at a time. Page size comes from
`web.page_size` (default 100) and is capped by `web.max_page_size` (default 1000).
The total count is computed once per query (except for single-row aggregates,
where the wrapped count is skipped).

## The Python API

```python
from rakedb.engine import DuckDBEngine

with DuckDBEngine() as engine:
    # one source, SQL uses {source}
    result = engine.query_json("/data/dumps", "SELECT count(*) FROM {source}")
    print(result.rows)

    # explicit view
    engine.create_view("src", "/data/dumps")
    print(engine.query("SELECT * FROM src LIMIT 5").rows)

    # per file
    per_file = engine.query_per_file("/data/dumps", "SELECT count(*) AS n FROM src")
    print(per_file.files_ok, per_file.rows)
```

See [Core APIs](../developer-guide/core-apis.md) for the full surface.

## Saved queries and history

- The editor's **Saved** menu stores named SQL snippets (folders + tags) in the
  catalog.
- The **History** menu lists recent queries from the audit log; entries can be
  deleted from there or from the History page.
- Every executed query is audited unless explicitly disabled in the CLI.

## Common errors

| Message | Fix |
|---|---|
| `No source selected` | pass `-s` or pick one in the UI |
| `Read-only mode: statement type ... not allowed` | only SELECT-style statements run |
| `Binder Error: Referenced column ... not found` | check the column name in the Schema panel |
| `Query was cancelled` | you pressed Stop, or the timeout fired |

See [Troubleshooting](troubleshooting.md).
