# Error Reference

## Exception hierarchy

`rakedb.exceptions`:

```
RakeDBError
├── ConfigError
├── SourceError
│   ├── SourceNotFoundError
│   └── JsonParseError
├── EngineError
│   ├── ReadOnlyViolationError
│   ├── QueryTimeoutError
│   └── QueryCancelledError
├── SftpError
│   └── SftpAuthenticationError
├── CacheError
├── CatalogError
├── ConversionError
└── ExportError
```

All library, CLI and web errors derive from `RakeDBError`, so applications can
catch the base class. The web layer maps them to an error page or an
`HTTPException`.

## Common messages and fixes

### Sources

| Message | Cause | Fix |
|---|---|---|
| `Glob pattern matched no files: ...` | wrong path/pattern or the shell expanded it | quote the glob; `rakedb scan` first |
| `No JSON/JSONL files found under directory: ...` | empty dir or filters too narrow | widen `pattern`/`date`; name the file |
| `Source path is outside the allowed roots: ...` | web allowlist | move under an allowed root or update config |
| `Remote host is not allowed: ...` | host allowlist | update `web.allowed_remote_hosts` |
| `Local source not found: ...` | typo | check the path |
| `file:// path not found: ...` | bad URI | encode spaces (`%20`), use an absolute path |
| `No remote files found at ...` | SFTP path/date/pattern | check path, permissions, filters |

### JSON

| Message | Cause | Fix |
|---|---|---|
| `Malformed JSON record ...` | bad line with strict mode | drop `--strict` or fix data |
| `Cannot pre-clean zstd-compressed JSONL ...` | zstd + malformed-line recovery | `zstd -d` first |
| `maximum_object_size_bytes ...` | one huge object | raise the limit |
| `No readable sources found for ...` | no queryable files | check extensions/paths |

### SQL / engine

| Message | Cause | Fix |
|---|---|---|
| `Read-only mode: statement type ... is not allowed` | DDL/DML/ATTACH/COPY/SET/INSTALL/PIVOT | only read-only queries; export instead of writing |
| `Binder Error: Referenced column ... not found` | wrong column name | check the Schema panel; quote `"odd name"` |
| `Catalog Error: Table with name src does not exist` | no source bound | pass `-s`, or use `{source}` in `query_json` |
| `Parser Error` | syntax | format/review the SQL |
| `Query exceeded time limit` | timeout | raise `--timeout` / web timeout or narrow |
| `Query was cancelled.` | Stop pressed | rerun |
| `Empty SQL statement.` | blank query | enter SQL |

### Web

| Status | Message | Fix |
|---|---|---|
| 401 | `Authentication required` | set token/password env + auth enabled, or use loopback |
| 403 | `Cross-origin request rejected.` | post from the same origin |
| 403 | `Source path is outside the allowed roots` | move the file or update config |
| 400 | `No source selected...` | pick a source |
| 404 | route not found | check the path |

### Remote / cache

| Message | Cause | Fix |
|---|---|---|
| `Not enough free disk space ...` | cache reserve | free space, narrow selection, use staging |
| `SFTP authentication failed` | bad credentials | key/agent/password env/keyring |
| `Host key ...` | unknown host | add to known_hosts or configure the file |
| `The local cache operation failed` | index/disk problem | check permissions and disk |

## Getting details

```bash
rakedb --verbose query "..." -s <source>
rakedb doctor
```

The audit log keeps the full error text (scrubbed of secrets) for every query.

## Reporting a bug

Include the command/SQL, the full message, `rakedb version` output and (if
possible) a minimal synthetic input.
