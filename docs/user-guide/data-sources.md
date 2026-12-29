# Data Sources

![Sources page](../images/screenshots/sources.jpeg)

*The Sources page: saved connections with Use / Explore / Edit / Test / Delete
actions, the connection-type picker (Local files, SFTP server, HTTP / URL), the
grouped add/edit form and the cache & temporary storage card below.*

rakeDB reads local files, SFTP servers and HTTP(S) URLs. Remote data is cached
locally and then queried exactly like local data.

## Local sources

Covered in [Working with files](working-with-files.md). No credentials are needed.

## SFTP sources

Format:

```
sftp://[user@]host[:port]/remote/path?date=YYYY-MM-DD&pattern=*.jsonl&recursive=true
```

The host may also be given as `user@host` without a path. Credentials are resolved
in this order (first that applies):

1. Explicit credentials passed to the API (`SftpCredentials`).
2. SSH agent.
3. The configured private key (`sftp.private_key_path`, passphrase from its env var).
4. Password from the environment variable named by `sftp.password_env`
   (default: `RAKEDB_SFTP_PASSWORD`).
5. Password stored in the OS keyring (web UI / optional `keyring` package).

Never put a password in a config file - it is rejected.

### Pull to cache

```bash
rakedb pull sftp://ops@files.example.com/dumps --date 2026-12-05 --pattern "*.jsonl" \
  --private-key ~/.ssh/id_ed25519 -o ./cache
```

### Query directly (lazy)

```bash
rakedb query "SELECT count(*) FROM src" \
  -s "sftp://ops@files.example.com/dumps?date=2026-12-05&pattern=*.jsonl"
```

The web editor's **SFTP** tab can browse, use (no download) or pull a source.

## HTTP / URL sources

```
https://host/dumps/2026-12-05/?pattern=*.jsonl&date=2026-12-05
```

- The URL may be a directory with an HTML listing or a direct file URL.
- `pattern`, `date` and `recursive` in the query string are rakeDB options and are
  stripped before the request is sent.
- API URLs without a file extension are cached with a `.json` suffix so they stay
  queryable.
- Optional auth: bearer token from `RAKEDB_HTTP_TOKEN`, or basic auth from
  `RAKEDB_HTTP_USERNAME` / `RAKEDB_HTTP_PASSWORD` (configurable names).

```bash
rakedb query "SELECT * FROM src LIMIT 5" -s "https://api.example.com/items"
```

## Saved connections

The **Sources** page (`/sources`) or the editor's Saved tab stores named
connections in the catalog: name, kind, location and non-secret options
(`date`, `pattern`, `remote_path`, `key_path`, ...). Selecting one inserts its
source string into the editor. **Use** opens it in SQL, **Explore** opens the
file list in the [source explorer](web-ui.md#connected-data-workflow), **Test**
checks reachability without downloading, and **Edit** loads it back into the
form. Passwords are never stored there.

```bash
# From the web UI: Sources -> Add connection -> Save connection.
```

The add-connection form starts with a connection-type picker (Local files, SFTP
server, HTTP / URL); the fields below it change with the selected type and are
grouped into sections (Connection type, Identity, Location / Server & path /
Endpoint, Authentication). **Connect
now** opens the source in the SQL editor, **Save connection** keeps it for
reuse, and **Test connection** only checks connectivity.

## Remote execution modes

For SFTP sources the editor's `remote` selector chooses:

| Mode | What happens | Use when |
|---|---|---|
| `auto` | estimates size and chooses stream/stage/direct | default |
| `stream` | bounded window downloaded, query per window | simple scans, LIMIT queries |
| `stage` | windows converted to Parquet, raw deleted | aggregates/sorts/joins over big selections |
| `direct` | whole selection downloaded to cache | selection fits disk |

Streaming is bounded and fast for plain scans; staging preserves full SQL
semantics while using far less disk.

## Cache, staging and cleanup

```bash
rakedb clean --cache --dry-run     # see what would be removed
rakedb clean --cache --yes         # remove cached remote files
rakedb clean --all --yes           # cache + staging + temp
```

The web **Sources** page has the same controls in the *Cache & temporary files*
card. Saved connections, the catalog, the audit log and exported Parquet are never
removed.

## Source quick reference

| Kind | Example | Auth |
|---|---|---|
| local | `C:\dumps\2026-12-05`, `dumps/**/*.jsonl` | none |
| file URI | `file:///var/dumps` | none |
| SFTP | `sftp://ops@files.example.com/dumps?date=...&pattern=...` | key / agent / password / keyring |
| HTTP(S) | `https://host/dumps/` or direct file URL | optional bearer/basic |

## Files and directories

See the [SFTP](../SFTP.md) and [Sources](../SOURCES.md) deep-dive notes for
transport details, known_hosts behavior and retries.
