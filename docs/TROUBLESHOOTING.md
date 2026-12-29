# Troubleshooting

`rakedb doctor`. 

| Symptom | Cause / fix |
|---|---|
| `python` not found (Windows) | use `py`; `pip install -e .`; venv. |
| `Malformed JSON` | `rakedb explore <path>`; verify JSON; default permissive skips; `--strict` to require; check UTF-8. |
| `Expected top-level JSON array with format='array'` | single object/JSONL isn't an array; sniff; use auto; permissive JSONL. (rakeDB auto-handles.) |
| `ignore_errors ... only ... newline_delimited` | set `format='newline_delimited'` for JSONL. (rakeDB sets.) |
| `Binder Error ... not found in FROM clause` | `rakedb explore`; check column case; `union_by_name`; missing field -> NULL via `json_extract`. |
| `Could not find key ... in struct` | field absent in some records; use `json_extract_string(CAST(x AS JSON),'$.k')`. |
| `Glob pattern matched no files` | check dir/date/filename pattern; recursive `**`. |
| `ReadOnlyViolationError` | read-only; don't use CREATE/COPY/etc; `--no-read-only` not recommended. |
| timezone / `tzdata` | `pip install tzdata`; `SET TimeZone=UTC`. (rakeDB.) |
| SFTP auth | SSH key path + 0600; passphrase env; agent; known_hosts; `--no-strict-host-key` only labs; `RAKEDB_SFTP_PASSWORD`. Not logged. |
| SFTP host key | `known_hosts`; don't disable strict in prod. |
| web 401 | `web.auth_enabled`; `RAKEDB_WEB_TOKEN`/`RAKEDB_WEB_PASSWORD`; localhost; auth required beyond localhost. |
| PII | `--mask-pii` / `pii.enabled`. |
| Slow | convert to partitioned Parquet; `rakedb convert`; reduce sample; `EXPLAIN`; `memory_limit`. |
| web missing python-multipart | `pip install python-multipart`. |
| disk filling up (cache, staging, temp) | `rakedb clean --dry-run` to see sizes, then `rakedb clean`; or Sources → **Cache & temporary files** in the web UI. Cache and staged Parquet are rebuilt on demand; temp holds DuckDB spill, JSON map cache and cleaned JSONL. |
| plaintext secret in config rejected | move to env; `*_env` name. |

No silent data loss in strict; permissive reports. Errors are clear + actionable.
