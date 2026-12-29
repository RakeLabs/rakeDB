# rakeDB Documentation

Complete user, SQL and developer documentation for **rakeDB 1.0** - a local-first SQL
workbench and Parquet converter for large nested JSON/JSONL, CSV/TSV and Parquet
datasets, powered by DuckDB.

These pages are also served inside the app: click **Documentation** in the web UI
(or open `http://127.0.0.1:8099/docs`). The in-app browser renders the same
Markdown files from this directory.

## Start here

| I want to... | Read |
|---|---|
| Understand what rakeDB is | [Introduction](getting-started/introduction.md) |
| Install it | [Installation](getting-started/installation.md) |
| Run my first query in five minutes | [Quick start](getting-started/quick-start.md) |
| Configure it | [Configuration](getting-started/configuration.md) |
| Use the web UI | [Web UI guide](user-guide/web-ui.md) |
| Point it at files, folders or SFTP | [Data sources](user-guide/data-sources.md) |
| Write SQL, including JSON | [SQL guide](sql-guide/introduction.md) |
| Embed it in Python | [Core APIs](developer-guide/core-apis.md) |
| Build a connector or extension | [Connector development](developer-guide/connector-development.md) |
| Look up a command, option or error | [Reference](reference/cli-reference.md) |

## Documentation map

```
docs/
  getting-started/   introduction, installation, quick start, configuration
  user-guide/        overview, files, sources, querying, JSON, transformation,
                     exporting, web UI, troubleshooting, performance
  sql-guide/         introduction, reference, operators, functions,
                     JSON objects, JSON arrays, nested JSON, advanced queries, examples
  developer-guide/   architecture, project structure, core APIs, execution engine,
                     connector development, integration, testing, contributing
  reference/         CLI, configuration, API, errors, compatibility
  examples/          runnable SQL files (basic, intermediate, advanced, real-world)
  images/            diagrams (Mermaid) and screenshots
  ARCHITECTURE.md  CONVERTER.md  DEPLOYMENT.md  EXAMPLES.md  FLEXIBLE_JSON.md
  LIMITATIONS.md  NESTED.md  OPERATIONAL_SAFETY.md  PERFORMANCE.md  SFTP.md
  SOURCES.md  TROUBLESHOOTING.md  WEB.md      (existing deep-dive notes)
```

## The short version
```bash
pip install -e ".[dev]"
rakedb doctor
rakedb query "SELECT * FROM src LIMIT 10" -s /path/to/dumps
rakedb web                       # http://127.0.0.1:8099
```

rakeDB runs read-only SQL over your files, streams results instead of loading them
into Python memory, keeps an audit log, and never modifies source data. Remote
SFTP/HTTP sources are cached locally first; large selections can be staged to
compact Parquet automatically.

## Conventions used here

- `rakedb>` marks a shell command; SQL is shown in `sql` blocks.
- Paths use `src` for the view created from `--source`.
- Outputs marked with `...` are abbreviated.
- All SQL examples were executed against the repository fixtures with the shipped
  build; see [SQL examples](sql-guide/examples.md).
