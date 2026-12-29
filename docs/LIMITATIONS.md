# Limitations (honest; verified by regression tests)

Nothing here is silently ignored: each case either works with documented semantics or fails with a clear error.

## JSON parsing / structure
* **Schema inference samples** (`json_sample_size`, default 20480 records). A field that only appears in unsampled records can be typed late or as `JSON`. `union_by_name` unions per-file schemas. Use `DESCRIBE` after reading for certainty.
* **Directory scans with conflicting field types**: a folder may mix JSON arrays and JSONL files (or files where the same top-level key is a string in one and an object in another). `rakedb scan <folder>` and `SELECT *` over that folder can then fail with a DuckDB conversion error even though `count(*)` succeeds. Scan individual files, use `rakedb scan <folder> --no-schema` for the file list, or keep one record shape per scanned folder. `UNION ALL BY NAME` aligns missing columns between format groups but does not resolve conflicting types.
* **Nesting depth limit 128** (DuckDB JSON parser). Deeper documents fail with `JSON exceeds maximum recursion depth of 128`. Typical records are far shallower. `maximum_depth` does not raise this hard limit.
* **Duplicate object keys**: permissive mode keeps the first value (DuckDB `ignore_errors`); strict mode errors. No setting exists to change this in DuckDB 2.0.
* **Malformed JSON arrays**: an array is one document. A single broken element fails the whole file. JSONL is different: malformed *lines* are skipped in permissive mode.
* **Top-level scalars** (`42`, `"x"`) are not tabular records and are rejected.
* **Pretty-printed multi-line JSONL** (one object spread over several lines) is not reliably parsed; use one record per line or a JSON array. This is a JSONL-format expectation, not a bug.
* **Non-object JSONL lines** (e.g. a bare `[1,2,3]` line) are dropped in permissive mode, counted as non-object rejects.
* **Invalid UTF-8 bytes** are decoded with replacement; the malformed record is skipped in permissive mode.
* **`NaN` / `Infinity` literals** are accepted by DuckDB as `DOUBLE` (`nan`, `inf`, `-inf`), although they are not strict JSON.
* **Large single objects** are read when under the configured `maximum_object_size_bytes` (default 64 MiB, raised via config). An 80 MB object was read successfully in regression.

## CSV/TSV
* Supported: `.csv/.tsv` (and `.gz/.zst`), mixed with JSON in the same directory, per-file mode, Parquet conversion.
* **Mixed line endings** (e.g. LF between rows but CRLF at EOF) can make DuckDB's CSV dialect sniffer fail. Pure LF or pure CRLF works. Normalize the file if this occurs.
* Multi-line quoted CSV values are read by DuckDB normally, but JSONL-style pre-cleaning is line-based.
* Nested JSON helpers (UNNEST and nested-array table macros) do not apply to flat CSV rows.

## Compression
* **gzip** (`.gz`) works for JSONL, arrays, scan, and pre-clean.
* **zstd** (`.zst`) works for well-formed files via DuckDB. The permissive pre-clean (which strips trailing commas / skips malformed lines) cannot decompress zstd; it fails with a clear message asking you to decompress first.

## Multi-file performance and disk
* Permissive JSONL multi-file queries are **pre-cleaned once into a single temp JSONL** before reading. This recovers trailing-comma records, prevents records in one file from being silently skipped because another file inferred the schema, and avoids `union_by_name`'s per-file cost (400 files / 500k records: **7.6 s**, down from 76 s). The cleaned temp file is removed when the engine closes.
* **Temp disk requirement:** pre-cleaning writes an uncompressed copy of the JSONL input to `temp_directory`. For a 50 GB dump set, ensure ~50 GB free temp space, or convert to Parquet first.
* **Strict mode** does not pre-clean; multi-file `union_by_name` then costs roughly **65 ms per file** (DuckDB JSON schema unification). 400 files ≈ 75 s.
* For 400 files/day, **convert once to partitioned Parquet** (`rakedb convert`) and query Parquet: COUNT is instant and nested aggregates are ~5x faster.
* If your dump schemas are known to be homogeneous, set `json.union_by_name: false` for a further speedup.

## Export
* **Excel**: streaming write-only workbook, but Excel itself limits rows (1,048,576) and sheet name length; very large exports are slow/large. PII masking is supported for CSV/JSON/Excel, **refused for Parquet** (would silently embed PII).
* CSV/JSON flatten nested values into JSON strings in text cells (DuckDB semantics); use Parquet/JSON for lossless nested data.

## Security / operations
* **Read-only** is a safety guard against accidental mutation, not a sandbox against untrusted SQL: DuckDB `read_*` functions can read files the OS user can read. Use `web.allowed_source_roots` / `web.allowed_remote_hosts` when exposing the web UI to other people.
* **Remote host allowlist** matches hostnames (including trailing-dot normalization) and is enforced across HTTP redirects, listing links and pattern probes, but it does not pin resolved IP addresses. For deployments exposed to hostile DNS/network actors, add network-layer egress rules.
* **PII masking** is output-side, not a security boundary.
* **Local state at rest** (`catalog.db`, audit/history JSONL, cache) is not encrypted. On POSIX the default home directory is set to `0700`, new audit and catalog files to `0600`; rely on OS account isolation or full-disk encryption for stronger protection.
* **SFTP**: integrity is size + optional remote `sha256sum`; a file changing during download is only detected by those checks. The automated suite exercises the real SSH/SFTP protocol against an in-process Paramiko server; run `benchmarks/sftp_e2e.py` against your production SFTP server (including its shell/checksum behavior) before rollout.
* **Web** auth is token/basic; put TLS in front for real deployments. There is no built-in rate limiter, so keep it behind a reverse proxy if it is reachable by many users. The CSP keeps `'unsafe-inline'`/`'unsafe-eval'` because the server-rendered templates and HTMX/CodeMirror still require them.
* **Scheduler** is a simple stdlib loop, not a distributed job system.
* **Platforms:** the test suite is exercised on Windows and Linux CI; macOS is expected to work but is not part of the release gate. Path handling uses `pathlib` and avoids shell execution.

## Scale
* Regression on a 16 GB RAM machine: 500k nested records / 340 MB JSONL, 400 files, peak process memory **806 MB**, DuckDB limit 2 GB. Multi-GB files stream with bounded memory; raise `engine.memory_limit` and `engine.threads` for larger machines.
* Very wide schemas (thousands of columns) and extreme nested fan-out are bounded by DuckDB memory, which is configurable with spill-to-disk.
