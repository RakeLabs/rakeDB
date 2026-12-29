"""Compact Parquet staging for large remote datasets.

The raw-cache pull path needs every file on disk at once. For datasets larger
than the local budget, staging downloads a bounded window, converts each file to
Parquet, deletes the raw file, and keeps only the compact columnar output. The
result is a normal Parquet source, so arbitrary SQL still works and DuckDB can
spill during large aggregations.

Design rules:

* raw disk is bounded by ``cache.stream_window_files`` / ``stream_window_bytes``;
* a raw file is deleted only after its Parquet output is published;
* a manifest records source size/mtime, so an interrupted run resumes without
  re-downloading files that are already staged;
* conversion is atomic per file (``.incoming`` -> publish).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..config import ConverterConfig, EngineConfig, JsonConfig, SftpConfig
from ..exceptions import CacheError, QueryCancelledError
from .base import RemoteFileInfo
from .cache import CacheManager
from .credentials import SftpCredentials
from .remote import ProgressFn, RemoteFileStream, parse_sftp_location

_MANIFEST = "manifest.json"
_JOURNAL = "manifest.jsonl"
_INCOMING = ".incoming"
_DATA = "data"


@dataclass
class StagedSelection:
    """Result of staging a remote selection to Parquet."""

    uri: str
    remote_path: str
    directory: Path
    files: list[RemoteFileInfo]
    staged: int
    skipped: int
    pulled: int
    rows: int
    parquet_bytes: int
    raw_bytes: int
    cached_skipped: int = 0

    @property
    def data_directory(self) -> Path:
        """Parquet-only directory (safe to hand to the engine as a source).

        The staging root also holds ``manifest.json`` / the journal, which are
        JSON files and would otherwise be discovered as query input.
        """
        data = self.directory / _DATA
        return data if data.exists() else self.directory

    @property
    def local_paths(self) -> list[Path]:
        base = self.data_directory
        if not base.exists():
            return []
        return sorted(p for p in base.rglob("*.parquet") if _INCOMING not in p.parts)

    @property
    def local_directory(self) -> Path:
        return self.data_directory

    @property
    def parquet_glob(self) -> str:
        return str(self.local_directory / "**" / "*.parquet")

    @property
    def total_bytes(self) -> int:
        return sum(f.size for f in self.files)


def choose_pull_mode(mode: str, *, total_bytes: int, files: Sequence[RemoteFileInfo],
                     cache: CacheManager, window_bytes: int | None = None) -> str:
    """Pick ``direct`` or ``stage`` for ``auto`` mode, or fail with guidance.

    ``direct`` is fastest but needs the whole selection on disk. ``stage`` keeps
    raw disk bounded but retains a compact Parquet store, so the estimate must
    fit the *free disk* (not just the cache); the raw window is added on top.
    """
    chosen = (mode or "auto").lower()
    if chosen in {"direct", "stage"}:
        return chosen
    if chosen != "auto":
        raise CacheError(f"Unknown pull mode {mode!r}; use auto, direct, or stage.")

    reserve = max(0, int(cache.config.min_free_bytes))
    disk_budget = max(0, cache.free_bytes() - reserve)
    max_cache = int(cache.config.max_size_bytes or 0)
    direct_budget = min(disk_budget, max_cache) if max_cache > 0 else disk_budget
    if total_bytes <= direct_budget:
        return "direct"

    # `zstd`/`gzip` source already shrinks; Parquet is roughly the same size.
    # Uncompressed CSV/JSON becomes much smaller in a columnar file. Estimate
    # per file so a mixed selection is not underestimated by a single global
    # compression flag.
    stored = sum(int(f.size * (0.9 if _is_compressed(f.name) else 0.35)) for f in files)
    window = min(total_bytes, int(window_bytes or cache.config.stream_window_bytes or 0))
    estimated = stored + window
    if estimated <= disk_budget:
        return "stage"

    raise CacheError(
        f"Selection is {_fmt(total_bytes)} but only {_fmt(disk_budget)} of free disk is usable "
        f"(reserve {_fmt(reserve)}). Parquet staging would need about {_fmt(estimated)}. "
        f"Narrow the date/pattern, free disk space, or stream one file at a time with "
        f"`rakedb query --per-file --source <uri>`."
    )


def stage_remote_source(
    uri: str,
    *,
    cache: CacheManager,
    staging_dir: str | Path | None = None,
    sftp_config: SftpConfig | None = None,
    credentials: SftpCredentials | None = None,
    date: str | None = None,
    pattern: str | None = None,
    recursive: bool | None = None,
    converter_config: ConverterConfig | None = None,
    json_config: JsonConfig | None = None,
    engine_config: EngineConfig | None = None,
    window_files: int | None = None,
    window_bytes: int | None = None,
    progress: ProgressFn | None = None,
    files: Sequence[RemoteFileInfo] | None = None,
    cancel_event: threading.Event | None = None,
) -> StagedSelection:
    """Stream a remote selection to Parquet, deleting raw files as they land.

    The returned directory is a normal query source; use
    ``StagedSelection.local_directory`` or ``parquet_glob``.
    """
    loc = parse_sftp_location(uri)
    if staging_dir:
        root = Path(staging_dir).expanduser()
    elif cache.config.staging_directory:
        root = Path(cache.config.staging_directory).expanduser()
    else:
        root = cache.directory.parent / "staging"
    directory = _source_directory(root, uri=uri, date=date, pattern=pattern, recursive=recursive)
    directory.mkdir(parents=True, exist_ok=True)
    data_directory = directory / _DATA
    data_directory.mkdir(parents=True, exist_ok=True)
    _clean_incoming(directory)

    manifest_path = directory / _MANIFEST
    journal_path = directory / _JOURNAL
    manifest = _load_manifest(manifest_path)
    manifest["source"] = loc.display
    entries: dict[str, dict[str, Any]] = manifest.setdefault("files", {})
    # The journal is appended before each raw file is deleted, so an interrupted
    # run never re-downloads a file whose Parquet output is already committed.
    for path, record in _load_journal(journal_path).items():
        entries[path] = record

    def already_staged(info: RemoteFileInfo) -> bool:
        entry = entries.get(info.path)
        if not isinstance(entry, dict):
            return False
        if int(entry.get("size", -1)) != int(info.size):
            return False
        if info.mtime > 0 and abs(float(entry.get("mtime", 0.0)) - info.mtime) > 1.0:
            return False
        return _entry_valid(directory, entry)

    conv_cfg = replace(
        converter_config or ConverterConfig(),
        partition_by_date=bool(cache.config.staging_partition_by_date),
        date_source="filename",
    )
    jc = json_config or JsonConfig()
    batch_files = max(1, int(cache.config.staging_batch_files or 1))
    batch_bytes = max(1, int(cache.config.staging_batch_bytes or 1))
    # A staging window must be able to hold at least one full conversion batch.
    window_files = max(int(window_files or cache.config.stream_window_files or 1), batch_files)
    window_bytes = max(int(window_bytes or cache.config.stream_window_bytes or 1), batch_bytes)

    rows = staged = raw_bytes = parquet_bytes = 0
    stream = RemoteFileStream(
        uri, cache=cache, sftp_config=sftp_config, credentials=credentials,
        date=date, pattern=pattern, recursive=recursive,
        window_files=window_files, window_bytes=window_bytes,
        keep=False, skip_if=already_staged, files=files, cancel_event=cancel_event,
    )

    from ..converter import convert_path
    from ..engine import DuckDBEngine
    from ..engine.engine import JsonRelationOptions
    from ..engine.jsonio import JsonMode

    eng = DuckDBEngine(
        engine_config or EngineConfig(), jc,
        temp_directory=str(Path(cache.directory).parent / "tmp"), read_only=False,
    )
    # Staging is a bulk CSV -> Parquet rewrite whose row order is not part of
    # any SQL contract. On thousands of tiny gzip files, DuckDB's default
    # per-core threads oversubscribe the decompressors; capping at 8 and
    # disabling insertion-order preservation measured ~40% faster.
    import os
    eng.connection.execute(f"SET threads={max(1, min(8, os.cpu_count() or 8))}")
    eng.connection.execute("SET preserve_insertion_order=false")
    manifest["layout"] = 2
    batches_done = 0

    def check_cancel() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise QueryCancelledError("Query was cancelled.")

    def stage_batch(paths: list[Path]) -> None:
        """Convert one bounded batch of raw files into ONE Parquet file."""
        nonlocal staged, rows, raw_bytes, parquet_bytes, batches_done
        check_cancel()
        infos = [stream.info_for(p) for p in paths]
        src_bytes = sum(_size(p) or info.size for p, info in zip(paths, infos))
        _ensure_space(directory, src_bytes, cache.config.min_free_bytes)
        relation = eng.json_relation_sql(
            [str(p) for p in paths],
            options=JsonRelationOptions(
                mode=JsonMode.coerce(jc.mode),
                union_by_name=jc.union_by_name,
                null_padding=jc.null_padding,
                case_insensitive_keys=jc.case_insensitive_keys,
            ),
        )
        digest = hashlib.sha1(
            "|".join(f"{i.path}:{int(i.size)}:{int(i.mtime)}" for i in infos).encode("utf-8")
        ).hexdigest()[:12]
        final = data_directory / f"batch_{digest}.parquet"
        incoming = directory / _INCOMING / uuid.uuid4().hex
        incoming.mkdir(parents=True, exist_ok=True)
        tmp = incoming / "part.parquet"
        try:
            eng.connection.execute(
                f"COPY (SELECT * FROM {relation}) TO {_sql_str(str(tmp))} "
                f"(FORMAT PARQUET, COMPRESSION {_sql_str(conv_cfg.compression)}, "
                f"ROW_GROUP_SIZE {int(cache.config.staging_row_group_size)})"
            )
            batch_rows = _parquet_rows(eng.connection, tmp)
            rel = final.relative_to(directory).as_posix()
            now = time.time()
            records: list[dict[str, Any]] = [
                {
                    "path": info.path,
                    "size": int(info.size),
                    "mtime": float(info.mtime),
                    "parquet": rel,
                    "rows": 0,
                    "staged_at": now,
                    "batch": True,
                }
                for info in infos
            ]
            # Record completion before publishing. If the process dies before
            # the atomic rename, the entries point at a missing file and are
            # safely re-staged; if it dies after, resume sees a valid file.
            for record in records:
                entries[record["path"]] = record
            _append_journals(journal_path, records)
            os.replace(tmp, final)
        finally:
            shutil.rmtree(incoming, ignore_errors=True)

        staged += len(paths)
        rows += batch_rows
        raw_bytes += src_bytes
        parquet_bytes += _size(final)
        batches_done += 1
        manifest["generated_at"] = _now()
        if batches_done % 25 == 0:
            _save_manifest(manifest_path, manifest)
            _reset_journal(journal_path)
        stream.release(paths, delete_all=True)
        if progress:
            done = stream.already_skipped + staged
            for info in infos:
                progress(info.path, done, stream.total)

    def stage_one(local_path: Path) -> None:
        """Fault-isolated fallback: one source file, one Parquet output."""
        nonlocal staged, rows, raw_bytes, parquet_bytes, batches_done
        check_cancel()
        info = stream.info_for(local_path)
        src_size = _size(local_path) or info.size
        _ensure_space(directory, src_size, cache.config.min_free_bytes)
        incoming = directory / _INCOMING / uuid.uuid4().hex
        try:
            result = convert_path(
                local_path, incoming, converter_config=conv_cfg, json_config=jc,
                connection=eng.connection,
            )
            final = data_directory / Path(result.output_path).name
            if final.exists():
                if final.is_dir():
                    shutil.rmtree(final, ignore_errors=True)
                else:
                    final.unlink(missing_ok=True)
            entry = {
                "size": int(info.size),
                "mtime": float(info.mtime),
                "parquet": final.relative_to(directory).as_posix(),
                "rows": int(result.rows_out),
                "staged_at": time.time(),
            }
            entries[info.path] = entry
            _append_journal(journal_path, {"path": info.path, **entry})
            os.replace(result.output_path, final)
        finally:
            shutil.rmtree(incoming, ignore_errors=True)

        staged += 1
        rows += int(result.rows_out)
        raw_bytes += src_size
        parquet_bytes += _dir_size(final)
        batches_done += 1
        manifest["generated_at"] = _now()
        stream.release([local_path], delete_all=True)
        if progress:
            progress(info.path, stream.already_skipped + staged, stream.total)

    pending: list[Path] = []
    pending_bytes = 0

    def flush_pending(*, force: bool = False) -> None:
        nonlocal pending, pending_bytes
        while pending and (force or len(pending) >= batch_files or pending_bytes >= batch_bytes):
            take: list[Path] = []
            take_bytes = 0
            while pending and len(take) < batch_files:
                candidate = pending[0]
                size = _size(candidate)
                if take and take_bytes + size > batch_bytes:
                    break
                take.append(candidate)
                take_bytes += size
                pending.pop(0)
            pending_bytes = max(0, pending_bytes - take_bytes)
            if conv_cfg.partition_by_date:
                for local_path in take:
                    stage_one(local_path)
                continue
            try:
                stage_batch(take)
            except (CacheError, QueryCancelledError):
                raise
            except Exception:  # noqa: BLE001 - isolate a bad file, keep the run useful
                check_cancel()
                for local_path in take:
                    stage_one(local_path)

    try:
        with stream:
            manifest["total_files"] = stream.total
            for batch in stream.batches():
                for local_path in batch:
                    pending.append(local_path)
                    pending_bytes += _size(local_path)
                flush_pending()
            flush_pending(force=True)
    finally:
        eng.close()
        manifest["generated_at"] = _now()
        _save_manifest(manifest_path, manifest)

    return StagedSelection(
        uri=loc.display,
        remote_path=loc.path,
        directory=directory,
        files=stream.files,
        staged=staged,
        skipped=stream.already_skipped,
        pulled=stream.pulled,
        rows=rows,
        parquet_bytes=parquet_bytes,
        raw_bytes=raw_bytes,
        cached_skipped=stream.skipped,
    )


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _source_directory(root: Path, *, uri: str, date: str | None, pattern: str | None,
                      recursive: bool | None) -> Path:
    loc = parse_sftp_location(uri)
    host = re.sub(r"[^A-Za-z0-9._-]", "_", loc.host) or "host"
    tag = _source_tag(loc, date=date, pattern=pattern, recursive=recursive)
    directory = Path(root) / f"{host}_{loc.port}_{tag}"

    # Older builds keyed staging by the raw URI text, so the same connection
    # typed as `user@host` and saved as a percent-encoded URI produced separate
    # duplicate stores. Adopt an existing legacy directory once.
    if not directory.exists():
        for variant in _legacy_uris(loc):
            legacy_tag = hashlib.sha1(
                f"{variant}|{date}|{pattern}|{recursive}".encode()).hexdigest()[:10]
            legacy = Path(root) / f"{host}_{loc.port}_{legacy_tag}"
            if legacy.exists() and legacy != directory:
                try:
                    legacy.rename(directory)
                    return directory
                except OSError:
                    return legacy
    return directory


def _legacy_uris(loc: Any) -> list[str]:
    """Raw-URI spellings older staging keys may have used (encoded/decoded)."""
    from urllib.parse import quote
    user = loc.username or ""
    variants: list[str] = []
    for encode_user in (False, True):
        for encode_pattern in (False, True):
            who = quote(user, safe="") if encode_user else user
            base = f"sftp://{who + '@' if who else ''}{loc.host}:{loc.port}{loc.path}"
            parts: list[str] = []
            if loc.date:
                parts.append("date=" + loc.date)
            if loc.pattern:
                pat = quote(loc.pattern, safe="") if encode_pattern else loc.pattern
                parts.append("pattern=" + pat)
            if not loc.recursive:
                parts.append("recursive=0")
            variants.append(base + (("?" + "&".join(parts)) if parts else ""))
    return variants


def _source_tag(loc: Any, *, date: str | None, pattern: str | None,
                recursive: bool | None) -> str:
    """Stable key for equivalent URI spellings (encoded/raw, saved/typed)."""
    canonical = "|".join((
        loc.host.lower(), str(loc.port), loc.username or "", loc.path,
        loc.pattern or "", loc.date or "",
        "1" if (loc.recursive if recursive is None else recursive) else "0",
        str(date or ""), str(pattern or ""),
    ))
    return hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:10]


def _clean_incoming(directory: Path) -> None:
    incoming = directory / _INCOMING
    if not incoming.exists():
        return
    for child in incoming.iterdir():
        try:
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        incoming.rmdir()
    except OSError:
        pass


def _load_manifest(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"files": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"files": {}}
    if not isinstance(data, dict):
        return {"files": {}}
    data.setdefault("files", {})
    return data


def _save_manifest(path: Path, manifest: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True, default=str), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        # The manifest is an optimisation for resume; never fail a completed
        # staging run because the metadata could not be flushed.
        pass


def _load_journal(path: Path) -> dict[str, dict[str, Any]]:
    """Read the append-only completion log (last record per source wins)."""
    out: dict[str, dict[str, Any]] = {}
    if not path.is_file():
        return out
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict) and isinstance(record.get("path"), str):
            out[record["path"]] = record
    return out


def _append_journal(path: Path, record: dict[str, Any]) -> None:
    """Durably record a committed Parquet file before its raw source is deleted."""
    _append_journals(path, [record])


def _append_journals(path: Path, records: Sequence[dict[str, Any]]) -> None:
    """Write a whole batch record set with one flush (thousands of files)."""
    if not records:
        return
    try:
        with path.open("a", encoding="utf-8") as fh:
            for record in records:
                fh.write(json.dumps(record, sort_keys=True, default=str) + "\n")
            fh.flush()
    except OSError:
        # Losing the journal only costs a re-download on resume; it must never
        # fail an otherwise successful staging run.
        pass


def _parquet_rows(conn: Any, path: Path) -> int:
    """Row count from the Parquet footer (no data scan), with a safe fallback."""
    try:
        row = conn.execute(
            "SELECT num_rows FROM parquet_file_metadata(?)", [str(path)]
        ).fetchone()
        return int(row[0]) if row and row[0] is not None else 0
    except Exception:  # noqa: BLE001 - row counts are informational
        try:
            row = conn.execute("SELECT count(*) FROM read_parquet(?)", [str(path)]).fetchone()
            return int(row[0]) if row else 0
        except Exception:  # noqa: BLE001
            return 0


def _reset_journal(path: Path) -> None:
    """Truncate the journal after a full manifest checkpoint."""
    try:
        path.write_text("", encoding="utf-8")
    except OSError:
        pass


def _entry_valid(directory: Path, entry: dict[str, Any]) -> bool:
    rel = entry.get("parquet")
    if not rel:
        return False
    try:
        base = directory.resolve()
        target = (directory / str(rel)).resolve()
        target.relative_to(base)
        if target.is_file():
            return target.stat().st_size > 0
        return target.is_dir() and any(p.stat().st_size > 0 for p in target.rglob("*.parquet"))
    except (OSError, ValueError):
        return False


def _ensure_space(directory: Path, required: int, reserve: int) -> None:
    free = shutil.disk_usage(directory).free
    if free - max(0, int(required)) < max(0, int(reserve)):
        raise CacheError(
            f"Not enough free disk space to stage into {directory}: need {_fmt(required)} "
            f"plus a {_fmt(reserve)} reserve, only {_fmt(free)} is free. Free space or "
            f"narrow the date/pattern."
        )


def _dir_size(path: Path) -> int:
    try:
        if path.is_file():
            return path.stat().st_size
        return sum(p.stat().st_size for p in path.rglob("*.parquet"))
    except OSError:
        return 0


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _is_compressed(name: str) -> bool:
    return name.lower().endswith((".gz", ".zst", ".bz2", ".xz", ".zip"))


def _sql_str(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _fmt(value: int) -> str:
    size = float(max(0, value))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"
