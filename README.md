<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)"
            srcset="rakedb/web/static/img/rakedb-wordmark-on-dark.png">
    <img src="rakedb/web/static/img/rakedb-wordmark-on-light.png"
         alt="rakeDB logo" width="240">
  </picture>
</p>

<h3 align="center">Stop writing throwaway scripts for giant JSON files.</h3>

<p align="center">
  <strong>rakeDB</strong> is a local-first, DuckDB-powered SQL workbench and Parquet converter for large,
  messy, deeply nested JSON/JSONL, CSV/TSV and Parquet datasets.<br>
  Explore it, query it, profile it, pull it from SFTP/HTTP, and turn it into fast Parquet — from one
  Python package, a sharp CLI, and a full web workbench.
</p>

<p align="center">
  <a href="https://pypi.org/project/rakedb/"><img alt="PyPI" src="https://img.shields.io/pypi/v/rakedb?style=flat-square"></a>
  <img alt="Python 3.12+" src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white">
  <img alt="DuckDB 2.x" src="https://img.shields.io/badge/DuckDB-2.x-FFF000?style=flat-square">
  <img alt="Apache-2.0 license" src="https://img.shields.io/badge/license-Apache--2.0-blue?style=flat-square">
  <img alt="502 tests" src="https://img.shields.io/badge/tests-502%20passing-brightgreen?style=flat-square">
  <img alt="74% coverage" src="https://img.shields.io/badge/coverage-74%25-yellowgreen?style=flat-square">
</p>

<p align="center">
  <a href="#quick-start"><strong>Quick start</strong></a> ·
  <a href="#web-workbench"><strong>Web UI</strong></a> ·
  <a href="#sources--remote-pipeline"><strong>SFTP / HTTP / Parquet</strong></a> ·
  <a href="#cli-cheat-sheet"><strong>CLI</strong></a> ·
  <a href="#security--operations"><strong>Safety</strong></a> ·
  <a href="#documentation"><strong>Docs</strong></a>
</p>

---

![rakeDB SQL editor, schema explorer, results grid and JSON inspector](docs/images/screenshots/editor.jpeg)

## Why rakeDB?

You have a 40 GB folder of nested JSONL dumps, a remote SFTP drop, or a CSV that Excel refuses to open.
The usual toolbox is `jq`, a quick Python script, some grep, and a lot of waiting. **rakeDB replaces that
glue code with one tool built on [DuckDB](https://duckdb.org).**

| The usual pain | The rakeDB way |
|---|---|
| `jq` pipelines and ad-hoc Python scripts | Full DuckDB SQL over JSON structs and arrays — no schema required |
| Loading multi-GB files into pandas or a notebook | Streaming queries with bounded memory, spill-to-disk and server-side pagination |
| Guessing nested field names | Explore the schema and click a field to insert its SQL expression |
| Re-downloading remote dumps by hand | Resumable, verified SFTP/HTTP pulls with a local cache that skips unchanged files |
| Slow repeated scans of raw JSONL | Background conversion to Hive-partitioned Parquet |
| Scripts that aren't safe or auditable | Read-only-by-default engine, append-only audit log, PII masking, and no plaintext secrets |

**One engine. Three ways to use it:** the `rakedb` CLI, a local FastAPI + HTMX web workbench, and the
Python library (`DuckDBEngine`).

## Quick start

**Requirements:** Python **3.12+**. DuckDB ships as a dependency; there is no database server to run.

Install the published package from PyPI:

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS / Linux:      source .venv/bin/activate

python -m pip install --upgrade pip
pip install rakedb
rakedb doctor
```

`rakedb doctor` verifies Python, DuckDB, config and storage directories and prints `Environment OK.`

Optional extras: `pip install "rakedb[keyring]"` for OS-keyring-backed SFTP credentials.

> **Working on rakeDB itself?** Clone the repository and install the dev tools:
> ```bash
> git clone https://github.com/RakeLabs/rakeDB.git
> cd rakeDB
> pip install -e ".[dev]"
> ```

### Try it in 30 seconds

The repository includes **synthetic** sample data in [`docs/examples/data/`](docs/examples/data) — no
real customer data. Run these from the project root:

```bash
# 1. See the inferred schema and nested field tree
rakedb explore docs/examples/data/orders.jsonl

# 2. Query nested structs and arrays directly with SQL
rakedb query "
  SELECT o.order_id, o.customer.name AS customer, len(o.items) AS items, o.status, o.total
  FROM src AS o
  ORDER BY o.order_id" \
  -s docs/examples/data/orders.jsonl
```

```
┏━━━━━━━━━━┳━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━┓
┃ order_id ┃ customer      ┃ items ┃ status    ┃ total  ┃
┡━━━━━━━━━━╇━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━┩
│ O-9001   │ Maya Chen     │ 2     │ shipped   │ 148.99 │
│ O-9002   │ Diego Alvarez │ 0     │ pending   │ 0.0    │
│ O-9003   │ Maya Chen     │ 3     │ shipped   │ 120.5  │
│ O-9004   │ Priya         │ 1     │ cancelled │ 349.0  │
└──────────┴───────────────┴───────┴───────────┴────────┘
```

`-s <path>` (or `--source`) creates a temp view called `src`. Point it at a file, a folder, or a glob.
Then flatten nested arrays with `UNNEST`:

```bash
rakedb query "
  SELECT o.order_id, i.item.sku, i.item.name, i.item.qty, i.item.unit_price
  FROM src AS o, UNNEST(o.items) AS i(item)
  WHERE o.status = 'shipped'
  ORDER BY o.order_id, i.item.sku" \
  -s docs/examples/data/orders.jsonl
```

```bash
# 3. Launch the local web workbench
rakedb web --host 127.0.0.1 --port 8099
# Open http://127.0.0.1:8099
```

No install yet? Skim [docs/getting-started/quick-start.md](docs/getting-started/quick-start.md).

## What's inside

- **Nested JSON without the pain** — JSONL, pretty JSON arrays, single objects, large documents, CSV/TSV
  (optionally `.gz`/`.zst`). Unknown fields are kept, schemas evolve, and `union_by_name` reconciles
  files. Strict and permissive modes are both supported; original sources are never modified.
- **Real SQL, locally** — DuckDB 2.x engine with read-only validation, `EXPLAIN`, query cancellation,
  statement timeouts, memory limits, spill-to-disk, and per-file execution for isolated batches.
- **A developer-grade web UI** — CodeMirror editor, dynamic schema explorer with click-to-insert SQL,
  typed results grid with profiling, JSON inspector, saved sources/queries, query history, functions
  catalog, in-app documentation, and OpenAPI docs. All assets are vendored — **no CDN**.
- **Remote data as a first-class source** — Local paths, `sftp://`, and `http(s)://` (direct files or
  HTML directory listings). Remote selections are pulled into a resumable, verified local cache with
  LRU + age eviction, skip-unchanged checks, bounded streaming windows, and optional compact Parquet
  staging for datasets larger than disk.
- **JSONL → Parquet pipeline** — Convert dumps to Hive-partitioned Parquet (`dt=YYYY-MM-DD`) in a
  background worker or on an optional daily/hourly schedule, tracked in a local SQLite catalog.
- **Export almost anywhere** — Streaming CSV, JSON, Parquet and Excel (`.xlsx`) exports from the CLI
  or web UI, with optional PII masking.
- **Safety by default** — Read-only SQL, no plaintext secrets in config, secret-redacting logs and
  audit records, same-origin CSRF checks, optional source/remote-host allowlists, and auth required
  before binding the web server beyond localhost.

## Web workbench

```bash
rakedb web --host 127.0.0.1 --port 8099
# or: rakedb-web --host 127.0.0.1 --port 8099
```

Open <http://127.0.0.1:8099>. Everything is served locally; no telemetry, no external assets.

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/images/screenshots/schema.jpeg" alt="Schema explorer with nested fields and click-to-insert SQL" width="100%"><br>
      <sub><strong>Schema explorer</strong> — nested fields become SQL expressions you can click.</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/images/screenshots/json-explorer.jpeg" alt="JSON Explorer with bounded tree preview" width="100%"><br>
      <sub><strong>JSON Explorer</strong> — inspect deeply nested documents without freezing the browser.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/images/screenshots/sources.jpeg" alt="Saved sources and remote connections" width="100%"><br>
      <sub><strong>Sources</strong> — save local, SFTP and HTTP connections; credentials never go in config.</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/images/screenshots/explore.jpeg" alt="Explore page showing schema and sample records" width="100%"><br>
      <sub><strong>Explore</strong> — schema, field tree and sample records at a glance.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/images/screenshots/docs-home.jpeg" alt="Built-in documentation browser" width="100%"><br>
      <sub><strong>Built-in docs</strong> — the full guide is available offline inside the app.</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/images/screenshots/api-docs.jpeg" alt="Offline API documentation" width="100%"><br>
      <sub><strong>API docs</strong> — served locally at <code>/api/docs</code> and <code>/api/openapi.json</code>.</sub>
    </td>
  </tr>
</table>

Highlights:

- **Editor that helps** — tabs, keyboard shortcuts, command palette, SQL formatting, saved queries and
  snippets, and a query history dropdown backed by the audit trail.
- **Results that explain themselves** — typed grid, column profiling/statistics, JSON view, raw text
  view, filters, column pin/hide/reorder/resize, row selection and one-click exports.
- **Remote browsing** — browse/pull SFTP and HTTP sources, choose direct, auto or staged mode, and
  keep credentials ephemeral unless saved in the OS keyring.
- **Settings in the UI** — tune memory limits, timeouts, source allowlists and more; saved settings
  live in `<home>/settings.json` and never override environment variables.
- **Auth where it matters** — auth is optional on loopback and **required** before binding beyond
  localhost (`RAKEDB_WEB_TOKEN` or `RAKEDB_WEB_PASSWORD`). Put TLS in front of any reachable
  deployment.

More detail: [docs/WEB.md](docs/WEB.md) and [docs/user-guide/web-ui.md](docs/user-guide/web-ui.md).

## Sources & remote pipeline

| Source | Examples |
|---|---|
| **Local** | Files, directories, globs (`dumps/2026-12-05/*.jsonl`) |
| **SFTP** | `sftp://ops@files.example.com/dumps` with SSH key, agent or password env; recursive, date and pattern filters |
| **HTTP(S)** | Direct file URLs or an HTML autoindex directory listing; Bearer token or Basic auth from env |

```bash
# Pull a date-filtered slice from SFTP into the verified local cache
RAKEDB_SFTP_PASSWORD=... rakedb pull sftp://ops@files.example.com/dumps \
  --date 2026-12-05 --pattern "*.jsonl"

# Or query it directly — files are cached/staged and queried locally
rakedb query "SELECT count(*) AS n FROM src" \
  -s "sftp://ops@files.example.com/dumps?date=2026-12-05&pattern=*.jsonl"

# HTTP works the same way
rakedb pull "https://files.example.com/dumps/2026-12-05/" --pattern "*.jsonl"
```

**Large remote sets?** Use `--mode stage` on `rakedb pull` (or the staging mode in the web UI): files are
streamed through compact Parquet and the raw copies are released, keeping disk usage bounded. The
default cache reserves free disk and evicts by LRU/age.

**Make repeated queries fast:**

```bash
# Convert JSONL/JSON/CSV/TSV to Hive-partitioned Parquet in the background
rakedb convert dumps/ -o ./parquet --background
# Or run once in the foreground / schedule daily
rakedb convert dumps/ -o ./parquet
rakedb convert dumps/ -o ./parquet --schedule daily

# Query the partitioned result
rakedb query "SELECT * FROM read_parquet('./parquet/**/*.parquet', hive_partitioning=true)
              WHERE dt = '2026-12-05' LIMIT 20"
```

**Export results** in a streaming, read-only path:

```bash
rakedb export "SELECT * FROM src" results.csv -s docs/examples/data/orders.jsonl
rakedb export "SELECT * FROM src" results.parquet -s docs/examples/data/orders.jsonl
rakedb export "SELECT * FROM src" results.xlsx -s docs/examples/data/orders.jsonl --mask-pii
```

More detail: [docs/SOURCES.md](docs/SOURCES.md) · [docs/SFTP.md](docs/SFTP.md) ·
[docs/CONVERTER.md](docs/CONVERTER.md) · [docs/FLEXIBLE_JSON.md](docs/FLEXIBLE_JSON.md) ·
[docs/NESTED.md](docs/NESTED.md)

## SQL that understands nested data

No schema definitions, no flattening pre-step. DuckDB exposes JSON objects as `STRUCT`s and arrays as
`LIST`s, so nested data is queryable immediately.

```sql
-- Struct fields
SELECT order_id, customer.name AS customer, shipping.address.city AS city
FROM src;

-- Expand an array into rows
SELECT o.order_id, item.item.sku, item.item.qty
FROM src AS o, UNNEST(o.items) AS item(item);

-- Two levels deep
SELECT o.order_id, item.item.name, tag.tag
FROM src AS o,
     UNNEST(o.items) AS item(item),
     UNNEST(item.item.tags) AS tag(tag);

-- Keep the array shape
SELECT order_id,
       list_transform(items, x -> x.sku) AS skus,
       len(items) AS item_count
FROM src;
```

Useful extras built into the package:

- **UNNEST table macros** for common nested arrays: `rakedb_subscriptions`, `rakedb_csi_list`,
  `rakedb_bckt_insts`, `rakedb_balances`, `rakedb_bucket_balances`, `rakedb_lifecycle_timers`,
  `rakedb_states`. Browse every registered helper in the web **Functions** catalog (`/functions`).
- **Ad-hoc SQL functions** in the web editor, e.g. `add2(x, y) = x + y`, validated and scoped to that query.
- **Per-file mode** (`--per-file` / web option) to run a statement once per file, isolating failures and
  tagging rows with `_rakedb_file`.
- **Variables** via `--var name=value` and `getvariable('name')`.

Explore the full SQL guide: [docs/sql-guide/introduction.md](docs/sql-guide/introduction.md) and
runnable examples in [docs/examples/](docs/examples).

## CLI cheat sheet

Run `rakedb --help` or `rakedb <command> --help`. Every command below is implemented — no stubs.

| Command | What it does |
|---|---|
| `rakedb explore <path>` | Schema, nested field tree and sample records (`--format json`, `--strict`) |
| `rakedb scan <path>` | Discover JSON/JSONL/CSV files and infer schema (`--recursive`, `--no-schema`, `--format`) |
| `rakedb query "SQL"` | Run read-only SQL (`-s/--source`, `--format table\|json\|csv`, `-o`, `--limit`, `--timeout`, `--strict`, `--mask-pii`, `--explain`, `--var`, `--per-file`); omit SQL for a REPL |
| `rakedb pull <uri>` | Pull/cache SFTP or HTTP sources (`--date`, `--pattern`, `--recursive`, `--private-key`, `--password-env`, `--known-hosts`, `--mode direct\|auto\|stage`) |
| `rakedb convert <path>` | JSON/JSONL/CSV/TSV → Hive-partitioned Parquet (`-o`, `--background`, `--schedule`, `--no-partition`, `--date-source`, `--compression`, `--concurrency`) |
| `rakedb export "SQL" <out>` | Streaming export to `.csv`, `.json`, `.parquet` or `.xlsx` (`--mask-pii`) |
| `rakedb catalog scan\|list\|partitions\|conversions` | Inspect the lightweight SQLite catalog |
| `rakedb audit` | View the append-only audit log (`--format table\|json`) |
| `rakedb web` | Start the web workbench (`--host`, `--port`) |
| `rakedb clean` | Free disk from cache, staging and temp areas (`--cache`, `--staging`, `--temp`, `--all`, `--dry-run`, `--yes`) |
| `rakedb doctor` | Check environment, DuckDB and storage |
| `rakedb version` | Version info |

## Use it from Python

```python
from rakedb.engine import DuckDBEngine

with DuckDBEngine() as engine:
    result = engine.query_json(
        "docs/examples/data/orders.jsonl",
        "SELECT count(*) AS orders, sum(total) AS revenue FROM {source}",
    )
    print(result.columns)
    print(result.rows)
```

The same engine powers the CLI and web app. See [docs/developer-guide/core-apis.md](docs/developer-guide/core-apis.md)
and [docs/developer-guide/connector-development.md](docs/developer-guide/connector-development.md).

## Security & operations

rakeDB is designed to be safe on a laptop and predictable on a shared network.

- **Read-only by default** — statement-type validation rejects `COPY`, `CREATE`, `INSERT`, `UPDATE`,
  `DELETE`, `DROP`, `ALTER`, `ATTACH`, `DETACH`, `LOAD`, `INSTALL`, `EXPORT`, transactions and
  multi-statement payloads. Source files are never modified.
- **No hidden network fetches from SQL** — DuckDB extension auto-install and autoload are disabled, so
  a query cannot pull URLs through `httpfs` behind the source allowlists.
- **Remote allowlists** — optional `web.allowed_source_roots` and `web.allowed_remote_hosts` are
  enforced across queries, scans, source tests, HTTP redirects, listing links and pattern probes.
- **Credentials never in config or logs** — passwords/passphrases come from environment variables,
  SSH key files, SSH agent or the optional OS keyring. Plaintext secrets in YAML are rejected; logs and
  audit entries are scrubbed and URIs are redacted.
- **Audit trail & PII masking** — append-only JSONL audit log with timestamps, user, SQL, sources,
  duration, row counts and status; configurable output-side PII masking for CSV/JSON/Excel exports
  (masked Parquet export is refused to avoid leaking raw values).
- **Web hardening** — auth required beyond localhost, Bearer/Basic auth, same-origin CSRF checks,
  `nosniff`/`frame-ancestors`/CSP headers, no external assets, path-traversal guards, and safe
  redirect validation.
- **Private local state** — on POSIX, the default home directory is `0700` and new audit/catalog files
  are `0600`. Add TLS and a reverse proxy (with rate limiting) for any non-local deployment.

Read the full security model and residual risks: [SECURITY.md](SECURITY.md),
[docs/OPERATIONAL_SAFETY.md](docs/OPERATIONAL_SAFETY.md), and [docs/LIMITATIONS.md](docs/LIMITATIONS.md).

**Configuration** uses YAML, `RAKEDB_*` environment variables, and persisted UI settings. Precedence:
environment > persisted settings (`<home>/settings.json`) > YAML > defaults. Start from
[`config.example.yaml`](config.example.yaml) and [`.env.example`](.env.example).

```bash
export RAKEDB_HOME=~/.rakedb
export RAKEDB_ENGINE__MEMORY_LIMIT=8GB
export RAKEDB_WEB__ALLOWED_REMOTE_HOSTS=files.example.com,archive.example.com
export RAKEDB_WEB_TOKEN=...        # required to bind web beyond localhost
```

## Documentation

| I want to… | Read |
|---|---|
| Get started in five minutes | [Quick start](docs/getting-started/quick-start.md) · [Installation](docs/getting-started/installation.md) |
| Understand the design | [Introduction](docs/getting-started/introduction.md) · [Architecture](docs/ARCHITECTURE.md) |
| Work with files, sources and remote dumps | [Sources](docs/SOURCES.md) · [SFTP](docs/SFTP.md) · [Data sources guide](docs/user-guide/data-sources.md) |
| Write SQL for JSON and nested data | [SQL guide](docs/sql-guide/introduction.md) · [Nested JSON](docs/sql-guide/nested-json.md) · [Examples](docs/sql-guide/examples.md) |
| Use the web UI | [Web workbench](docs/WEB.md) · [Web UI guide](docs/user-guide/web-ui.md) |
| Convert to Parquet / export | [Converter](docs/CONVERTER.md) · [Exporting](docs/user-guide/exporting.md) |
| Embed in Python | [Core APIs](docs/developer-guide/core-apis.md) |
| Deploy on another machine | [Deployment](docs/DEPLOYMENT.md) |
| Look up CLI / config / errors | [CLI reference](docs/reference/cli-reference.md) · [Config reference](docs/reference/configuration-reference.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) |
| Understand performance and limits | [Performance](docs/PERFORMANCE.md) · [Limitations](docs/LIMITATIONS.md) |

The same Markdown docs are served inside the app at `/docs`.

## Development

```bash
pip install -e ".[dev]"
pytest                    # 500+ tests, including real-protocol SFTP E2E (in-process Paramiko server)
pytest -m "not slow"      # fast feedback
pytest -m slow            # synthetic large-volume tests
coverage run -m pytest -m "not slow" && coverage report --fail-under=70
ruff check rakedb tests benchmarks
mypy rakedb
pip-audit --skip-editable
python -m pip wheel . --no-deps -w dist
```

CI runs lint, type checking, coverage, dependency audit and a fresh-venv wheel smoke test on **Ubuntu
and Windows** with **Python 3.12 and 3.13**. Current local verification: **502 tests** (3 POSIX-only
permission tests skip on Windows and run in Linux CI), **74% branch coverage**, zero lint/type issues,
zero known dependency vulnerabilities.

Contributions are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md) and
[docs/developer-guide/contributing.md](docs/developer-guide/contributing.md).

## Troubleshooting

Start with `rakedb doctor` and `rakedb explore <path>`. Common fixes:

- **Glob matched nothing** — quote globs (`-s 'dumps/**/*.jsonl'`) so the shell doesn't expand them.
- **Malformed records** — permissive mode (default) skips and reports bad JSONL lines; `--strict` fails
  fast. JSON arrays that are malformed as a whole cannot be partially salvaged.
- **Read-only violation** — rakeDB rejects writes by design; use `--no-read-only` only in trusted
  local workflows.
- **Web binding / auth** — set `RAKEDB_WEB_TOKEN` or `RAKEDB_WEB_PASSWORD` before binding beyond
  localhost; put TLS in front.
- **SFTP host key / credentials** — check `known_hosts`, key file permissions, and that secrets are
  supplied through environment variables, never YAML.

More: [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

## Honest limitations

No overclaiming — see [docs/LIMITATIONS.md](docs/LIMITATIONS.md). Notable points:

- Read-only SQL is a safety guard, not a sandbox against untrusted SQL users: DuckDB `read_*`
  functions can read files the OS user can read. Use allowlists and OS/container isolation for
  multi-user deployments.
- Schema inference samples records; conflicting types across files can surface as conversion errors.
- The remote-host allowlist matches hostnames and does not pin resolved IPs; use network egress
  controls against hostile DNS.
- The web CSP keeps `'unsafe-inline'`/`'unsafe-eval'` required by server-rendered templates, HTMX and
  CodeMirror; output escaping and Markdown sanitization remain in place.
- PII masking is output-side, not a security boundary. Local catalog/audit/cache state is not encrypted.
- SFTP integrity checks are size + optional remote `sha256sum`; run `benchmarks/sftp_e2e.py` against
  your production SFTP server if you rely on shell/checksum behavior.

## Sponsor rakeDB

[![Sponsor rakeDB on GitHub Sponsors](https://img.shields.io/badge/Sponsor%20rakeDB-GitHub%20Sponsors-ea4aaa?style=flat-square&logo=githubsponsors)](https://github.com/sponsors/RakeLabs)

rakeDB is independent, Apache-2.0 and built in the open. Sponsorship funds maintenance,
cross-platform CI, dependency audits, documentation and compatibility work. See
[SPONSORS.md](SPONSORS.md) for tiers and recognition (no SLA or paid-support strings attached).

## Contributing, security & license

- **Contributing:** [CONTRIBUTING.md](CONTRIBUTING.md)
- **Security policy:** [SECURITY.md](SECURITY.md) — report vulnerabilities privately through the
  repository host's security advisory/private reporting channel; please do not open public issues.
- **Code of conduct:** [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
- **Citation metadata:** [CITATION.cff](CITATION.cff)
- **License:** Apache-2.0 — see [LICENSE](LICENSE)

<p align="center">
  <sub>Built with DuckDB, FastAPI, HTMX, CodeMirror and Typer. Your data stays on your machine.</sub>
</p>
