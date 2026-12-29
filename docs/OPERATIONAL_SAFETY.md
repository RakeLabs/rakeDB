# Operational safety

## Read-only by default
* `DuckDBEngine(read_only=True)`. 
* `_reject_non_readonly` uses `duckdb.extract_statements`; only SELECT/EXPLAIN/PRAGMA/RELATION/... allowed. **COPY, CREATE, INSERT, UPDATE, DELETE, DROP, ALTER, ATTACH, DETACH, LOAD, INSTALL, TRANSACTION, EXPORT rejected.** Multi-statement checked. 
* `--no-read-only` exists but not recommended; doesn't make source files writable. 
* DuckDB extension auto-install/autoload is disabled, so a read-only query cannot fetch URLs through `httpfs` (or other extensions) behind the engine's back.
* **Source dump files treated as read-only.** Local copy reads; SFTP reads; converter writes separate output; nothing writes to source. `scan_jsonl`/`sniff` open read-only. `read_json*`. 

## Audit log
Append-only JSONL `~/.rakedb/audit/audit.jsonl`. Fields: `event_id`, `timestamp`, `event`, `user`, `host`, `sql`, `params`, `source_files`, `source`, `duration_seconds`, `row_count`, `status`, `error`, `extra`. Queries record execution duration + user + source files. `rakedb audit`. `AuditLog`. **secrets scrubbed**. 

## PII masking
`PiiConfig.enabled`, `--mask-pii`, web `pii`. Masks **phone-like ids**, **device ids (device_id/account_number/meid/deviceId)**, + other (name/email/...), `extra_fields`. `mask_*_keep_last`. Output-side. Original source untouched. **Not a substitute for access control**; Parquet export + masking disallowed (would silently embed PII); masked CSV/JSON/Excel. 

## No secrets
* SFTP credentials never in plaintext config (rejected). env/keyring/SSH key file/agent; reference `*_env` names. 
* Never logged: `structlog` scrub + `_scrub` + `_safe_error` + `SftpCredentials.__repr__` + `_redact_uri`. 
* Web auth tokens from env. 

## Web auth
`web.auth_enabled`; refuse beyond-localhost bind without auth. 

## Limits & cancellation
`memory_limit`, `threads`, `temp_directory`, `statement_timeout_seconds`, `max_rows_returned`, `maximum_object_size`. `engine.interrupt()` / `cancel()`; `conn.interrupt`; timeout. Streaming. Web `max_page_size`. 

## Errors
Clear messages + hints (`rakedb explore`, strict/permissive, read-only, glob, tzdata, auth). No silent data loss in strict; permissive reports. 
