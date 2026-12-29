# Configuration

rakeDB is configured with YAML and environment variables. Every option has a
default, so an empty configuration is valid.

## Precedence

1. Environment variables (`RAKEDB_*`) - highest.
2. Persisted settings file (`<home>/settings.json`, written by the web
   **Settings** page; override the location with `RAKEDB_SETTINGS_FILE`).
3. YAML file.
4. Built-in defaults.

The settings file only contains values that differ from the YAML/environment
baseline and never contains secrets. Delete it (or use **Reset to defaults** on
the Settings page) to fall back to YAML and defaults.

## Where the config is read from

`load_config()` checks, in order:

1. The path passed by `--config` or `RAKEDB_CONFIG`.
2. `./rakedb.yaml`
3. `./rakedb.yml`
4. `~/.rakedb/config.yaml`

The first existing file wins.

## Environment variables

Nested keys use `__`:

```bash
RAKEDB_HOME=/data/rakedb
RAKEDB_ENGINE__MEMORY_LIMIT=8GB
RAKEDB_WEB__PORT=8099
RAKEDB_WEB__AUTH_ENABLED=true
RAKEDB_PII__ENABLED=true
```

Lists are comma-separated:

```bash
RAKEDB_WEB__ALLOWED_SOURCE_ROOTS=/data/dumps,/data/exports
```

## A complete example

```yaml
home: ~/.rakedb

engine:
  threads: 0                 # 0 = DuckDB decides
  memory_limit: 4GB
  temp_directory: ""         # default ~/.rakedb/tmp
  statement_timeout_seconds: 0
  max_rows_returned: 1000000
  json_sample_size: 20480
  maximum_object_size_bytes: 67108864
  preserve_insertion_order: true

json:
  mode: permissive           # strict | permissive
  format: auto               # auto | jsonl | array | object
  union_by_name: true
  null_padding: true
  case_insensitive_keys: true

cache:
  max_size_bytes: 21474836480
  max_age_days: 30
  min_free_bytes: 1073741824
  stream_window_files: 256
  stream_window_bytes: 2147483648

sftp:
  host: ""
  port: 22
  username: ""
  password_env: ""           # NAME of the env var, never the password
  private_key_path: ""
  strict_host_key_checking: true

http:
  timeout_seconds: 30
  verify_tls: true
  token_env: RAKEDB_HTTP_TOKEN

audit:
  enabled: true
  log_sql: true
  mask_pii_in_logs: false
  max_bytes: 52428800
  backup_count: 3

pii:
  enabled: false
  msisdn_keep_last: 3
  imsi_keep_last: 3
  device_keep_last: 3
  extra_fields: []

web:
  host: 127.0.0.1
  port: 8099
  page_size: 100
  auth_enabled: false
  allow_localhost_no_auth: true
  query_timeout_seconds: 300
  allowed_source_roots: []
  allowed_remote_hosts: []
```

See [Configuration reference](../reference/configuration-reference.md) for every
field, its type and default.

## Secrets

Plaintext secrets in config files are **rejected** at load time. Credentials are
referenced by name or path instead:

```yaml
sftp:
  password_env: RAKEDB_SFTP_PASSWORD     # value comes from the environment
  private_key_path: ~/.ssh/id_ed25519
http:
  token_env: RAKEDB_HTTP_TOKEN
```

Passwords entered in the web UI can be stored in the OS keyring (optional
`keyring` package); they are never written to the catalog.

## Derived directories

Unless overridden, everything lives under `home` (default `~/.rakedb`):

| Property | Default |
|---|---|
| `cache_dir` | `~/.rakedb/cache` |
| `catalog_file` | `~/.rakedb/catalog.db` |
| `audit_dir` | `~/.rakedb/audit` |
| `parquet_dir` | `~/.rakedb/parquet` |
| `staging_dir` | `~/.rakedb/staging` |
| `temp_dir` | `~/.rakedb/tmp` |

## Validation

Unknown YAML keys raise `ConfigError` with the offending key and section, so a
typo fails fast instead of being silently ignored. Invalid values (for example a
non-numeric port) fail when the field is used.

## Web authentication

Auth is optional on loopback and **mandatory** before binding beyond localhost:

```bash
export RAKEDB_WEB_TOKEN=change-me
rakedb web --host 0.0.0.0 --auth
```

See [Web UI](../user-guide/web-ui.md) and
[Operational safety](../OPERATIONAL_SAFETY.md).
