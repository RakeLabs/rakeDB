"""Unified source URI resolution: sftp://, http(s)://, file:// -> local paths."""

from __future__ import annotations

import os
import threading
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlparse

from ..config import ConverterConfig, EngineConfig, HttpConfig, JsonConfig, SftpConfig
from ..exceptions import QueryCancelledError, SourceError, SourceNotFoundError
from .cache import CacheManager
from .credentials import SftpCredentials
from .http import HttpSource, http_auth_headers
from .local import discover_source_files, is_parquet_file, is_source_file
from .remote import (
    ProgressFn,
    RemoteFileInfo,
    RemoteSelection,
    list_remote_files,
    local_target,
    resolve_remote_source,
)

if TYPE_CHECKING:
    from .staging import StagedSelection


def is_uri(value: str) -> bool:
    """True for ``scheme://...`` values (sftp, http, https, file, ...)."""
    import re
    return bool(re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", value))


def resolve_source_uri(
    uri: str,
    *,
    cache: CacheManager,
    sftp_config: SftpConfig | None = None,
    http_config: HttpConfig | None = None,
    allowed_hosts: Collection[str] | None = None,
    credentials: SftpCredentials | None = None,
    date: str | None = None,
    pattern: str | None = None,
    recursive: bool | None = None,
    progress: ProgressFn | None = None,
    mode: str = "direct",
    staging_dir: str | None = None,
    converter_config: ConverterConfig | None = None,
    json_config: JsonConfig | None = None,
    engine_config: EngineConfig | None = None,
    window_files: int | None = None,
    window_bytes: int | None = None,
    cancel_event: threading.Event | None = None,
) -> RemoteSelection | StagedSelection:
    """Resolve any supported source URI to local (cached) file paths.

    ``mode`` controls how much raw data is kept locally:

    * ``direct`` - download the whole selection into the raw cache (fastest,
      requires enough disk for every file).
    * ``stage`` - download bounded windows, convert each file to Parquet, and
      delete the raw file before the next window (full SQL, compact storage).
    * ``auto`` - ``direct`` when the selection fits the free-space budget,
      otherwise ``stage``.
    """
    if uri.startswith("sftp://"):
        chosen = (mode or "direct").lower()
        files: list[RemoteFileInfo] | None = None
        if chosen in {"auto", "stage"}:
            if chosen == "auto":
                from .staging import choose_pull_mode
                _loc, files = list_remote_files(
                    uri, sftp_config=sftp_config, credentials=credentials,
                    date=date, pattern=pattern, recursive=recursive)
                total = sum(f.size for f in files)
                chosen = choose_pull_mode("auto", total_bytes=total, files=files, cache=cache,
                                          window_bytes=window_bytes)
            if chosen == "stage":
                from .staging import stage_remote_source
                return stage_remote_source(
                    uri, cache=cache, staging_dir=staging_dir, sftp_config=sftp_config,
                    credentials=credentials, date=date, pattern=pattern, recursive=recursive,
                    converter_config=converter_config, json_config=json_config,
                    engine_config=engine_config,
                    window_files=window_files, window_bytes=window_bytes, progress=progress,
                    files=files, cancel_event=cancel_event)
        return resolve_remote_source(uri, cache=cache, sftp_config=sftp_config, credentials=credentials,
                                     date=date, pattern=pattern, recursive=recursive, progress=progress,
                                     files=files, cancel_event=cancel_event)
    if uri.startswith(("http://", "https://")):
        return resolve_http_source(uri, cache=cache, http_config=http_config, allowed_hosts=allowed_hosts,
                                   date=date, pattern=pattern, recursive=recursive, progress=progress,
                                   cancel_event=cancel_event)
    if uri.startswith("file://"):
        return _resolve_file_uri(uri)
    raise SourceError(
        f"Unsupported source URI {uri!r}. Use a local path, sftp://, http(s)://, or file://."
    )


def _resolve_file_uri(uri: str) -> RemoteSelection:
    parsed = urlparse(uri)
    path = Path(unquote(parsed.path)).expanduser()
    if os.name == "nt" and path.as_posix().startswith("/") and len(path.as_posix()) > 2 and path.as_posix()[2] == ":":
        path = Path(path.as_posix().lstrip("/"))
    if path.is_file():
        files = [path]
    elif path.is_dir():
        files = discover_source_files(str(path), recursive=True)
    else:
        raise SourceNotFoundError(f"file:// path not found: {path}")
    if not files:
        raise SourceNotFoundError(f"No JSON/JSONL files under: {path}")
    return RemoteSelection(uri=uri, remote_path=str(path), local_paths=files,
                           files=[], cache_root=path.parent)


def resolve_http_source(
    url: str,
    *,
    cache: CacheManager,
    http_config: HttpConfig | None = None,
    allowed_hosts: Collection[str] | None = None,
    date: str | None = None,
    pattern: str | None = None,
    recursive: bool | None = None,
    progress: ProgressFn | None = None,
    files: Sequence[RemoteFileInfo] | None = None,
    cancel_event: threading.Event | None = None,
) -> RemoteSelection:
    """List HTTP/URL files, download missing/changed ones to the cache, return local paths."""
    cfg = http_config or HttpConfig()
    parsed = urlparse(url)
    source = HttpSource(timeout_seconds=cfg.timeout_seconds, max_retries=cfg.max_retries,
                        retry_backoff_seconds=cfg.retry_backoff_seconds, verify_tls=cfg.verify_tls,
                        headers=http_auth_headers(cfg), max_listing_files=cfg.max_listing_files,
                        allowed_hosts=allowed_hosts)
    pulled = skipped = 0
    local_paths: list[Path] = []
    try:
        if files is None:
            files = source.list_files(url, recursive=True if recursive is None else recursive,
                                      pattern=pattern, date=date)
        else:
            files = list(files)
        if not files:
            raise SourceNotFoundError(
                f"No downloadable JSON files at {url!r}"
                + (f" for date {date}" if date else "")
                + (f" matching {pattern!r}" if pattern else "")
                + ". For HTML listings, ensure links point at .json/.jsonl files."
            )
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        for index, info in enumerate(files, start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise QueryCancelledError("Query was cancelled.")
            dest = local_target(cache.directory / "http", parsed.hostname or "host", port,
                                urlparse(info.path).path)
            # API URLs often have no file extension (e.g. /users/hadley/repos).
            # Give the cached document a .json name so directory discovery finds it.
            if not (is_source_file(dest.name) or is_parquet_file(dest.name)):
                dest = dest.with_name(dest.name + ".json")
            key = _cache_key(info.path)
            if cache.is_unchanged(key, source_size=info.size, source_mtime=info.mtime) and dest.exists():
                skipped += 1
            else:
                source.download(info.path, dest, resume=True)
                cache.store(key, dest, source_path=info.path, source_size=info.size,
                            source_mtime=info.mtime)
                pulled += 1
            local_paths.append(dest)
            if progress:
                progress(info.path, index, len(files))
    finally:
        source.close()
    return RemoteSelection(uri=url, remote_path=url, local_paths=local_paths, files=files,
                           pulled=pulled, skipped=skipped, cache_root=cache.directory)


def _cache_key(url: str) -> str:
    """Cache key without userinfo or query string (which may contain tokens)."""
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}{p.path}"


