# Configuration Reference

All fields are dataclass fields in `rakedb/config.py`. YAML sections match the
dataclass names; environment overrides use `RAKEDB_<SECTION>__<FIELD>` (upper
case), e.g. `RAKEDB_WEB__PAGE_SIZE=200`. Values saved from the web Settings page
are stored separately in `<home>/settings.json` (`RAKEDB_SETTINGS_FILE`) and
override YAML/defaults but never environment variables; see
[Configuration](../getting-started/configuration.md).

## Top level - `RakeDBConfig`

| Field | Type | Default | Meaning |
|---|---|---|---|
| `home` | str | `~/.rakedb` | root for state (`RAKEDB_HOME`) |
| `catalog_path` | str | `""` | catalog DB; default `<home>/catalog.db` |
| `log_level` | str | `INFO` | logging level |
| `log_json` | bool | `true` | JSON logs vs console logs |
| `engine` | EngineConfig | | see below |
| `json` | JsonConfig | | |
| `cache` | CacheConfig | | |
| `sftp` | SftpConfig | | |
| `http` | HttpConfig | | |
| `converter` | ConverterConfig | | |
| `audit` | AuditConfig | | |
| `pii` | PiiConfig | | |
| `web` | WebConfig | | |

Derived properties: `home_dir`, `cache_dir`, `catalog_file`, `audit_dir`,
`parquet_dir`, `staging_dir`, `temp_dir`.

## `engine` - EngineConfig

| Field | Default | Meaning |
|---|---|---|
| `threads` | `0` | DuckDB threads; 0 = all cores |
| `memory_limit` | `4GB` | DuckDB memory limit |
| `temp_directory` | `""` | spill directory; default `<home>/tmp` |
| `max_temp_size` | `""` | spill cap, e.g. `50GB` |
| `max_expression_depth` | `1000` | parser depth limit |
| `statement_timeout_seconds` | `0.0` | 0 = none |
| `max_rows_returned` | `1000000` | in-memory result cap |
| `json_sample_size` | `20480` | records sampled for schema inference |
| `maximum_object_size_bytes` | `67108864` | 64 MiB per JSON object |
| `enable_object_cache` | `true` | DuckDB object cache |
| `preserve_insertion_order` | `true` | false saves memory for unordered results |

## `json` - JsonConfig

| Field | Default | Meaning |
|---|---|---|
| `mode` | `permissive` | `strict` or `permissive` |
| `format` | `auto` | `auto`, `jsonl`, `array`, `object` |
| `union_by_name` | `true` | reconcile differing schemas |
| `null_padding` | `true` | pad missing fields with NULL |
| `case_insensitive_keys` | `true` | match keys ignoring case |
| `max_rejects_kept` | `100` | malformed records kept for reporting |

## `cache` - CacheConfig

| Field | Default | Meaning |
|---|---|---|
| `directory` | `""` | default `<home>/cache` |
| `max_size_bytes` | `20 GiB` | eviction budget |
| `max_age_days` | `30` | age eviction |
| `sftp_prefix` | `sftp` | cache namespace |
| `skip_unchanged` | `true` | skip unchanged downloads |
| `min_free_bytes` | `1 GiB` | free-space reserve |
| `stream_window_files` | `256` | files per streaming window |
| `stream_window_bytes` | `2 GiB` | bytes per streaming window |
| `staging_directory` | `""` | default `<home>/staging` |
| `staging_partition_by_date` | `false` | partition staged output by date |
| `staging_batch_files` | `128` | files per Parquet batch |
| `staging_batch_bytes` | `512 MiB` | bytes per Parquet batch |
| `staging_row_group_size` | `16384` | Parquet row group size |

## `sftp` - SftpConfig

| Field | Default | Meaning |
|---|---|---|
| `host` | `""` | default host |
| `port` | `22` | |
| `username` | `""` | |
| `password_env` | `""` | name of env var with the password |
| `password_keyring_service` | `""` | keyring service name |
| `private_key_path` | `""` | SSH key |
| `private_key_passphrase_env` | `""` | env var with the passphrase |
| `known_hosts_path` | `""` | known_hosts file |
| `strict_host_key_checking` | `true` | verify host keys |
| `timeout_seconds` | `30.0` | connect timeout |
| `max_retries` | `4` | transfer retries |
| `retry_backoff_seconds` | `1.0` | backoff base |
| `verify_checksum` | `false` | remote sha256 per file |
| `skip_unchanged` | `true` | size+mtime skip |
| `max_parallel_downloads` | `8` | SFTP connections |

## `http` - HttpConfig

| Field | Default | Meaning |
|---|---|---|
| `timeout_seconds` | `30.0` | |
| `max_retries` | `3` | |
| `retry_backoff_seconds` | `1.0` | |
| `verify_tls` | `true` | |
| `token_env` | `RAKEDB_HTTP_TOKEN` | bearer token env var |
| `username_env` | `RAKEDB_HTTP_USERNAME` | basic auth user env var |
| `password_env` | `RAKEDB_HTTP_PASSWORD` | basic auth password env var |
| `max_listing_files` | `5000` | listing cap |

## `converter` - ConverterConfig

| Field | Default | Meaning |
|---|---|---|
| `output_directory` | `""` | default `<home>/parquet` |
| `compression` | `zstd` | Parquet compression |
| `row_group_size` | `122880` | |
| `partition_by_date` | `true` | write `dt=` partitions |
| `date_column` | `dt` | partition column |
| `date_source` | `filename` | `filename`, `record`, `mtime` |
| `date_regex` | `(\d{4}-\d{2}-\d{2})` | date extraction |
| `record_date_field` | `""` | field for `record` source |
| `fallback_date` | `""` | used when no date found (`unknown`) |
| `schedule` | `daily` | `daily`, `hourly`, `off` |
| `schedule_time` | `02:00` | |
| `max_concurrent_files` | `4` | |

## `audit` - AuditConfig

| Field | Default | Meaning |
|---|---|---|
| `enabled` | `true` | write audit records |
| `directory` | `""` | default `<home>/audit` |
| `log_sql` | `true` | include SQL text |
| `mask_pii_in_logs` | `false` | mask PII in logged SQL |
| `max_bytes` | `50 MiB` | rotation threshold; 0 disables |
| `backup_count` | `3` | rotated files kept |

## `pii` - PiiConfig

| Field | Default | Meaning |
|---|---|---|
| `enabled` | `false` | mask output |
| `msisdn_keep_last` | `3` | visible trailing digits for phone-like ids |
| `imsi_keep_last` | `3` | |
| `device_keep_last` | `3` | |
| `mask_char` | `*` | |
| `extra_fields` | `[]` | extra column names to mask |

## `web` - WebConfig

| Field | Default | Meaning |
|---|---|---|
| `host` | `127.0.0.1` | bind address |
| `port` | `8099` | |
| `title` | `rakeDB` | page title |
| `page_size` | `100` | rows per page |
| `max_page_size` | `1000` | cap |
| `auth_enabled` | `false` | require auth |
| `auth_token_env` | `RAKEDB_WEB_TOKEN` | bearer token env var |
| `basic_username` | `admin` | basic auth user |
| `basic_password_env` | `RAKEDB_WEB_PASSWORD` | basic auth password env var |
| `allow_localhost_no_auth` | `true` | loopback bypass when auth disabled |
| `query_timeout_seconds` | `300.0` | web query timeout |
| `allowed_source_roots` | `[]` | local path allowlist (empty = all) |
| `allowed_remote_hosts` | `[]` | remote host allowlist (empty = all) |

## YAML example

```yaml
home: ~/.rakedb
engine:
  memory_limit: 8GB
  temp_directory: /var/tmp/rakedb
json:
  mode: permissive
web:
  port: 8099
  auth_enabled: true
pii:
  enabled: true
```

## Notes

- Unknown YAML keys are rejected (`ConfigError`).
- Plaintext secrets (`password`, `token`, `private_key`, ...) in YAML are rejected;
  reference env vars by name.
- See `config.example.yaml` for a commented file.
