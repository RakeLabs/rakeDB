# Troubleshooting

Start with the message rakeDB shows: errors are written to be actionable. This
page covers the common ones. The deep-dive list lives in
[TROUBLESHOOTING.md](../TROUBLESHOOTING.md).

## Environment

| Symptom | Cause | Fix |
|---|---|---|
| `duckdb` import error | broken install | `pip install --force-reinstall duckdb` |
| `rakedb: command not found` | scripts dir not on PATH | activate the venv or use `python -m rakedb` |
| `doctor` shows an unwritable home | permissions | set `RAKEDB_HOME` to a writable directory |

## Sources

| Message | Cause | Fix |
|---|---|---|
| `Glob pattern matched no files` | wrong path/pattern or shell expanded it | quote the glob; check `rakedb scan` |
| `No JSON/JSONL files found under directory` | no supported files or filters too narrow | widen `pattern`/`date`, or name the file |
| `Source path is outside the allowed roots` | web allowlist | move the file under an allowed root or update `web.allowed_source_roots` |
| `Remote host is not allowed` | web host allowlist | update `web.allowed_remote_hosts` |
| `Local source not found` | path typo | check the path; use forward slashes on Windows too |
| Slow discovery on a huge folder | wildcard walk | use an exact filename or a narrower folder (see [Performance](performance.md)) |

## JSON

| Message | Cause | Fix |
|---|---|---|
| `Malformed JSON record` | bad lines and `--strict` | remove `--strict` (permissive skips them) or fix the file |
| `Cannot pre-clean zstd-compressed JSONL` | zstd + malformed JSONL path | decompress first (`zstd -d`) |
| `maximum_object_size_bytes exceeded` | one giant object | raise `engine.maximum_object_size_bytes` |
| Empty result for a map document | id-keyed JSON | query `rakedb_key` / use the JSON Explorer |

## SQL

| Message | Cause | Fix |
|---|---|---|
| `Read-only mode: statement type ... is not allowed` | DDL/DML/ATTACH/etc. | rakeDB is read-only; export instead of writing |
| `Binder Error: Referenced column ... not found` | wrong column name | check the Schema panel; quote odd names with `"..."` |
| `Catalog Error: Table with name src does not exist` | no source passed | add `-s <source>` or use `{source}` in `query_json` |
| `Query exceeded time limit` | `--timeout` / web timeout | raise the limit or narrow the query |
| `Query was cancelled` | Stop pressed | rerun |
| `Parser Error` | SQL syntax | format the SQL; check the hint in the message |

## Web

| Symptom | Fix |
|---|---|
| 401 | set `RAKEDB_WEB_TOKEN`/`RAKEDB_WEB_PASSWORD` with auth enabled, or access via 127.0.0.1 |
| 403 cross-origin | post from the same origin; the CSRF check rejects others |
| Page loads but no data | pick a source; the editor never invents one |
| Export refused for Parquet | PII masking is on; export CSV/JSON/Excel |

## Remote sources

| Symptom | Fix |
|---|---|
| SFTP auth failed | key/agent/password env/keyring; check username |
| Host key rejected | add the host to known_hosts or configure `known_hosts_path` |
| Not enough free disk | use `--mode stage`, narrow `date`/`pattern`, or `rakedb clean` |
| HTTP 404 for a listing | use the direct file URL or `?pattern=<file>` |

## Caches and disk

```bash
rakedb clean --dry-run
rakedb clean --cache --yes
```

The web Sources page shows the same storage breakdown.

## Getting more detail

```bash
rakedb doctor
rakedb --verbose query "..." 
rakedb query "EXPLAIN SELECT ..." -s <source>
```

The audit log (`~/.rakedb/audit/audit.jsonl`) records what ran, with errors and timings.
