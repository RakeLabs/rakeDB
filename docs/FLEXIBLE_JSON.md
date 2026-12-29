# Flexible JSON processing

## Supported inputs
* **JSONL** one object per line (`.jsonl`, `.ndjson`, gzip `.gz`, zstd `.zst`).
* **JSON arrays** `[{...},{...}]` (also gzip).
* **Individual JSON objects**.
* **Large JSON documents** (streaming; `maximum_object_size_bytes`).
* **Concatenated comma-separated objects** without array brackets and with trailing commas (a common dump shape) via permissive JSONL pre-clean.
* Multiple files, directories, globs (schema union by name).

## Modes
* `json.mode: permissive` (default): malformed records are **skipped and reported**; original raw line preserved in rejects.
* `json.mode: strict` / `--strict`: any malformed record **aborts** with `JsonParseError`.

## How JSONL is read (streaming)
1. **Single file, permissive:** try DuckDB's native JSONL reader directly (`ignore_errors=true`).
2. **Multi-file or unusable direct read:** pre-clean to one temp JSONL: strip trailing commas, drop blank/malformed/non-object lines. This uses a vectorized DuckDB `read_csv` line reader (one row per physical line, streaming, no whole-file materialization, gzip-aware) with a streaming Python fallback. Pre-cleaning all files together recovers records that DuckDB would otherwise skip and avoids per-file schema unification.
3. Read the cleaned file(s) with `read_json(format='newline_delimited', union_by_name=...)`.

Mixing formats in one directory (e.g. a JSONL file plus a comma-separated `.json` dump) is handled by sniffing each file and `UNION ALL BY NAME` across format groups.

Source files are never modified. Temp files are removed when the engine closes. Pre-cleaning requires temp disk roughly equal to the uncompressed JSONL input.

## Missing / null / heterogeneous / schema evolution
* Missing fields become NULL; nulls are tolerated.
* Heterogeneous records and files are merged with `union_by_name=true`.
* Unknown/extra fields are preserved.
* Conflicting types for the same field across files become DuckDB `JSON` (verified: `id` string vs number).
* Never assumes identical nested structures.

## Encodings / formats
* UTF-8, with or without **BOM** (`ufeff` stripped).
* **CRLF** and LF line endings.
* Invalid UTF-8 bytes are replaced; record skipped in permissive mode.

## CSV / TSV sources
`.csv`, `.tsv` (and `.csv.gz`, `.tsv.gz`, `.csv.zst`, `.tsv.zst`) are supported alongside JSON:
source discovery, `scan`, schema explorer, querying, per-file mode, and Parquet conversion all work.
DuckDB's CSV reader infers headers/types; permissive mode uses `ignore_errors=true`, and
`union_by_name` merges files with evolving columns. A directory may mix JSON and CSV - the
formats are unioned by column name. Nested JSON-only helpers (UNNEST, `rakedb_*` macros) do not
apply to flat CSV rows.

## Verified edge behavior (see `tests/test_edge_cases.py`)
| case | behavior |
|---|---|
| gzip JSONL / array | works |
| BOM / CRLF | works |
| non-object JSONL line | skipped (permissive) |
| duplicate keys | first wins (permissive), error (strict) |
| nesting > 128 | clear error (DuckDB limit) |
| malformed JSON array | whole file fails |
| top-level scalar | rejected |
| conflicting field types | merged as JSON |
| trailing commas | pre-cleaned |
| pretty-printed multi-line JSONL | not reliably parsed |

See `docs/LIMITATIONS.md` for the full list.
