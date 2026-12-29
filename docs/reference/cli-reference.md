# CLI Reference

`rakedb --help` lists all commands. Global options: `--config <path>`,
`--verbose/-v`, `--quiet/-q`, `--help`.

```
Usage: rakedb [OPTIONS] COMMAND [ARGS]...
```

| Command | Purpose |
|---|---|
| `version` | print rakeDB + DuckDB versions |
| `doctor` | check environment, dirs and config |
| `query` | run SQL or open the REPL |
| `explore` | schema + nested field tree + sample |
| `scan` | detect files and discover schema |
| `pull` | cache a remote SFTP selection |
| `convert` | JSON/JSONL -> partitioned Parquet |
| `export` | export query results |
| `audit` | show the audit log |
| `web` | launch the web UI |
| `clean` | remove cache/staging/temp |
| `catalog` | inspect/manage the catalog (`scan`, `list`, `partitions`, `conversions`) |

---

## `rakedb query [sql]`

Run SQL. Omit `sql` for the interactive REPL.

```
Usage: rakedb query [OPTIONS] [sql]
```

| Option | Type | Default | Meaning |
|---|---|---|---|
| `--source`, `-s` | str | - | create temp view `src` from this source |
| `--format`, `-f` | str | `table` | `table`, `json`, `csv` |
| `--output`, `-o` | str | - | write rendered output to a file |
| `--limit`, `-n` | int | 1000 | max rows to render |
| `--max-rows` | int | - | engine cap on returned rows |
| `--timeout` | float | - | statement timeout seconds |
| `--strict` | bool | false | abort on malformed JSON |
| `--mask-pii` | bool | false | mask PII in output |
| `--explain` | bool | false | show the DuckDB plan |
| `--date` | str | - | SFTP date filter `YYYY-MM-DD` |
| `--pattern` | str | - | SFTP filename glob |
| `--var` | list | - | `name=value`, repeatable |
| `--per-file` | bool | false | run once per file |
| `--read-only/--no-read-only` | bool | read-only | read-only mode |
| `--no-audit` | bool | false | skip the audit record |

```bash
rakedb query "SELECT * FROM src LIMIT 5" -s /data/dumps
rakedb query "SELECT count(*) FROM src" -s /data/dumps -f json
rakedb query -s /data/dumps          # REPL
```

## `rakedb explore {path}`

Schema discovery, nested field tree and a sample.

```
Usage: rakedb explore [OPTIONS] {path}
```

| Option | Type | Default |
|---|---|---|
| `--sample` | int | 5 |
| `--nested/--no-nested` | bool | nested |
| `--format`, `-f` | str | table (`table` or `json`) |
| `--strict` | bool | false |

```bash
rakedb explore /data/dumps --no-nested
```

## `rakedb scan {path}`

Detect source files and discover the schema.

| Option | Type | Default |
|---|---|---|
| `--recursive/--no-recursive` | bool | recursive |
| `--schema/--no-schema` | bool | schema |
| `--format`, `-f` | str | table (`table` or `json`) |

```bash
rakedb scan /data/dumps --no-schema
```

## `rakedb pull {uri}`

Pull a remote SFTP selection into the local cache (or a local directory).

| Option | Meaning |
|---|---|
| `--date` | select dumps matching `YYYY-MM-DD` |
| `--pattern` | glob filter, e.g. `*.jsonl` |
| `--recursive/--no-recursive` | recurse (default on) |
| `--username`, `-u` | SFTP username |
| `--password-env` | name of the env var holding the password |
| `--private-key` | SSH key path |
| `--key-passphrase-env` | env var with the key passphrase |
| `--known-hosts` | known_hosts file |
| `--no-strict-host-key` | disable host verification (**insecure**) |
| `--output`, `-o` | local cache directory |
| `--no-cache` | do not use the cache |
| `--mode` | `direct` (default), `auto`, `stage` |

```bash
rakedb pull sftp://ops@files.example.com/dumps --date 2026-12-05 --pattern "*.jsonl" \
  --private-key ~/.ssh/id_ed25519 -o ./cache
```

## `rakedb convert {path}`

Convert JSON/JSONL to Hive-partitioned Parquet.

| Option | Default | Meaning |
|---|---|---|
| `--output`, `-o` | config `converter.output_directory` | output directory |
| `--pattern` | `*.jsonl` | filename glob for directories |
| `--compression` | `zstd` | Parquet compression |
| `--no-partition` | off | disable `dt=` partitioning |
| `--partition-by-date/--no-partition-by-date` | partition | |
| `--date-source` | `filename` | `filename`, `record`, `mtime` |
| `--record-date-field` | - | field when `date-source=record` |
| `--strict` | off | strict JSON |
| `--background` | off | run in a background thread |
| `--schedule` | - | `daily`, `hourly`, `off` |
| `--concurrency` | 4 | parallel files |

```bash
rakedb convert /data/dumps -o ./parquet --background
```

## `rakedb export {sql} {output}`

Export query results (CSV/JSON/Parquet/Excel inferred from the extension).

| Option | Meaning |
|---|---|
| `--format`, `-f` | explicit format |
| `--source`, `-s` | create view `src` |
| `--mask-pii` | mask PII in the output |
| `--csv-delimiter` | default `,` |
| `--compression` | Parquet compression, default `zstd` |

```bash
rakedb export "SELECT * FROM src" out.parquet -s /data/dumps
```

## `rakedb audit`

Show the audit log.

| Option | Default |
|---|---|
| `--n` | 50 |
| `--format`, `-f` | table |

## `rakedb web`

| Option | Meaning |
|---|---|
| `--host` | bind address (default `127.0.0.1`) |
| `--port` | port (default 8099) |
| `--auth` | require authentication |

```bash
rakedb web --host 127.0.0.1 --port 8099
```

## `rakedb clean`

| Option | Meaning |
|---|---|
| `--cache` | clear the download cache |
| `--staging` | clear staged Parquet |
| `--temp` | clear query temp / JSON-map cache / cleaned JSONL |
| `--all` | cache + staging + temp (default) |
| `--dry-run` | show sizes only |
| `--yes`, `-y` | no confirmation |

## `rakedb doctor`

Checks Python/DuckDB, home/catalog/cache directories and config; prints
`Environment OK.` on success.

## `rakedb catalog`

```
rakedb catalog scan <dir>      # record files in the catalog
rakedb catalog list
rakedb catalog partitions
rakedb catalog conversions
```

## `rakedb version`

Prints rakeDB and DuckDB versions.

## Exit codes

- `0` success
- `1` query/source/runtime error (message printed)
- `2` invalid arguments (Typer usage error)

## Shell notes

- Quote globs: PowerShell may expand them before rakeDB sees them (use `--%` to
  stop parsing).
- On Windows, both `\` and `/` work in paths.
