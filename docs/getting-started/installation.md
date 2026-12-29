# Installation

## Prerequisites

| Requirement | Notes |
|---|---|
| Python **3.12+** (3.13 supported) | `python --version` |
| `pip` | bundled with Python |
| ~100 MB disk | package + DuckDB |
| Optional: `keyring` | store SFTP passwords in the OS keyring |
| Optional: an SSH client/key | only for SFTP sources |

No external database, service or Docker is required.

## Install from PyPI (recommended)

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Unix/macOS: source .venv/bin/activate
pip install rakedb
```

## Install from source (recommended for development)

```bash
git clone https://github.com/RakeLabs/rakeDB.git
cd rakeDB
python -m venv .venv
# Windows: .venv\Scripts\activate
# Unix/macOS: source .venv/bin/activate
pip install -e ".[dev]"
```

`.[dev]` adds pytest, ruff, mypy, coverage, pip-audit and httpx2. Use
`pip install -e .` for just the runtime.

## Install from a local wheel

```bash
python -m pip wheel . --no-deps -w dist
pip install dist/rakedb-1.0.0-py3-none-any.whl
```

## Optional extras

```bash
pip install "rakedb[keyring]"     # OS keyring for SFTP passwords
```

## Verify the installation

```bash
rakedb version
rakedb doctor
```

`doctor` checks the DuckDB engine, the home/cache/catalog directories and the
configuration:

```
rakedb 1.0.0
duckdb 2.0.1; python 3.13.4
home=~/.rakedb  catalog=~/.rakedb/catalog.db  cache=~/.rakedb/cache
duckdb smoke test: [[1]]
Environment OK.
```

## Start the web UI

```bash
rakedb web                 # http://127.0.0.1:8099
rakedb web --port 9000     # another port
```

Binding beyond localhost requires authentication (see
[Configuration](../reference/configuration-reference.md) and the
[Web UI guide](../user-guide/web-ui.md)).

## Where rakeDB keeps its state

| Path | Contents |
|---|---|
| `~/.rakedb/catalog.db` | saved connections and queries, conversion records |
| `~/.rakedb/cache/` | downloaded remote files |
| `~/.rakedb/staging/` | staged Parquet |
| `~/.rakedb/tmp/` | DuckDB spill and JSON-map caches |
| `~/.rakedb/audit/audit.jsonl` | audit log |

Override the root with `RAKEDB_HOME` or `home:` in the config. Nothing is written
next to your source files.

## Platform notes

- **Windows**: use PowerShell or cmd; paths may use `\` or `/`. Quoting globs is
  recommended (`--%` stops PowerShell wildcard expansion).
- **Linux/macOS**: quote globs so the shell does not expand them before rakeDB can
  treat them as a source.
- zstd-compressed sources are read by DuckDB; the Python pre-clean path rejects
  them (see [Limitations](../reference/compatibility.md)).

## Upgrading

```bash
pip install --upgrade rakedb
# or, for a source checkout: pip install --upgrade -e .
```

The catalog is additive today; see [Compatibility](../reference/compatibility.md)
for the current migration policy.

## Uninstalling

```bash
pip uninstall rakedb
```

Remove `~/.rakedb` manually if you also want to delete the catalog, cache and audit
log.
