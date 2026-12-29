# SFTP

Paramiko. `sftp://[user@]host[:port]/remote/path`. 

```
rakedb pull sftp://ops@files.example.com/dumps --date 2026-12-05 --private-key ~/.ssh/id_ed25519 -o ./cache
RAKEDB_SFTP_PASSWORD=... rakedb pull sftp://ops@files.example.com/dumps --password-env RAKEDB_SFTP_PASSWORD
```

## Authentication
* **SSH key**: `--private-key PATH` (0600). Passphrase via env name `--key-passphrase-env`. Supports RSA/Ed25519/ECDSA.
* **SSH agent**: `allow_agent`; no key file needed.
* **Password**: via env var; `--password-env NAME`. **Never** plaintext in config. `build_sftp_credentials`.
* Optional **keyring** (`pip install keyring`): `password_keyring_service`. 
* **known_hosts** + `strict_host_key_checking` (default true). `--no-strict-host-key` is **INSECURE** (MITM) and only for labs. 

## No secrets in config / logs
`config._reject_inline_secrets` refuses `password`/`passphrase`/`private_key`/`secret`/`token`. Reference `*_env` names. `SftpCredentials.__repr__` redacts. `_scrub`. `_redact_uri` strips `user:pass@`. `structlog` scrub. Audit scrub. 

## Reliability
* recursive browsing (`recursive`), `pattern`, `date` (folder/filename `YYYY-MM-DD`).
* **resumable**: `.part` + `seek(already)` + atomic `os.replace`; skip if complete.
* **retries**: `max_retries` + exponential backoff; reconnect; auth errors not retried.
* **integrity**: size is always verified; `verify_checksum` (off by default) adds a remote `sha256sum` over SSH when available and compares local output. SFTP already authenticates every packet, and one SSH command per file can dominate a many-small-files pull.
* **skip unchanged**: remote size+mtime; a remote `sha256sum` is only requested when the size matches but the mtime drifted (thousands of files would otherwise pay one SSH round trip each).
* **large pulls**: `max_parallel_downloads` (default 8, `1` = sequential) uses independent SFTP connections; downloads reuse the directory-listing size instead of an extra `stat`, and the cache index is batch-flushed instead of rewritten per file.
* local cache `~/.rakedb/cache`; **LRU + max-age eviction**; configurable `max_size_bytes`, `max_age_days`. 

## Local cache
`CacheManager`. Unchanged remote skipped. 

## Optional sshfs guidance
Alternative to `rakedb pull`: mount remote read-only and query the mount with local sources.
```bash
mkdir -p /mnt/dumps
sshfs ops@files.example.com:/dumps /mnt/dumps -o ro,reconnect,ServerAliveInterval=15 -o IdentityFile=~/.ssh/id_ed25519
rakedb query "SELECT * FROM read_json_auto('/mnt/dumps/2026-12-05/*.jsonl', format='newline_delimited', ignore_errors=true) LIMIT 5"
fusermount -u /mnt/dumps
```
sshfs is optional; not required. rakeDB never writes to the source. 

## Credentials via environment
`RAKEDB_SFTP_USERNAME`, `RAKEDB_SFTP_PASSWORD`, `RAKEDB_SFTP_KEY_PASSPHRASE`, `SFTP_PASSWORD`, `SSH_KEY_PASSPHRASE`. `RAKEDB_SFTP_*` config keys reference env *names*. 


## Directly querying a remote path

The engine resolves `sftp://` sources through the local cache automatically when credentials are configured (env, SSH key, agent, keyring):

```
rakedb query "SELECT count(*) FROM src" -s sftp://ops@files.example.com/dumps --date 2026-12-05 --pattern "*.jsonl"
rakedb explore "sftp://ops@files.example.com/dumps?date=2026-12-05&pattern=*.jsonl"
```

URI query parameters: `date=YYYY-MM-DD`, `pattern=*.jsonl`, `recursive=0`. Files are downloaded to the cache (resumable, verified, unchanged files skipped) and then queried locally.

## Web Remote page

`rakedb web` ? **Remote SFTP** in the sidebar. Enter host/port/user, a key path or password (used for the request only, never stored or logged), a remote path, optional date/pattern, then **Browse** or **Pull to cache**. After pulling, **Use in SQL Editor** sets the source to the cached directory.

The web form accepts a password in memory for that request. Saved connections (`/sources`) may store the password in the OS keyring when you click **Save connection** (requires the optional `keyring` package; service `sftp.password_keyring_service`, default `rakedb`). It is never written to config, the catalog, logs or audit records. Without keyring, use `RAKEDB_SFTP_PASSWORD`, a key file, an agent, or an env var named by `sftp.password_env`.




## Testing against a real server with Docker

Full SSH server (shell + SFTP, password and public-key auth) - mirrors production:

```bash
ssh-keygen -t ed25519 -f ./test_key -N ""
docker run -d --name rakedb-ssh-test -p 2222:2222 \
  -e PUID=1000 -e PGID=1000 -e USER_NAME=ops -e USER_PASSWORD=opspass \
  -e PASSWORD_ACCESS=true -e PUBLIC_KEY="$(cat test_key.pub)" \
  -v "$PWD/tests/fixtures:/dumps:ro" -v "$PWD/_uploads:/uploads" \n  lscr.io/linuxserver/openssh-server:latest
python benchmarks/sftp_e2e.py --host 127.0.0.1 --port 2222 --user ops --password opspass \
  --key ./test_key --remote-root /dumps
docker rm -f rakedb-ssh-test
```

SFTP-only server (closest to many dump hosts):

```bash
docker run -d --name rakedb-sftp-test -p 2222:22 \
  -v "$PWD/tests/fixtures:/home/testuser/dumps" atmoz/sftp testuser:testpass:1001
python benchmarks/sftp_e2e.py --host 127.0.0.1 --port 2222 --user testuser --password testpass
docker rm -f rakedb-sftp-test
```

`benchmarks/sftp_e2e.py` verifies SSH shell access (password and key), SFTP subsystem (password and key), host-key checking, recursive/date/pattern listing, pull + cache skip-unchanged, sha256 integrity, engine `sftp://` query, web browse/pull, wrong-password handling, and host-key rejection. Use throwaway credentials; the containers are test-only.

Note for GUI clients: an SFTP-only server (`ForceCommand internal-sftp`) disconnects a normal SSH terminal after login by design - use an **SFTP session** in MobaXterm/WinSCP/FileZilla. A full SSH server accepts a terminal session.


