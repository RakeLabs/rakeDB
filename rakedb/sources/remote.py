"""Remote source resolution: ``sftp://`` URIs -> local cached files.

Bridges the SFTP adapter and the local cache so the engine can query remote
dump directories as if they were local. Sources are read-only; credentials are
resolved from env/keyring/SSH agent/key file and are never logged or persisted.
"""

from __future__ import annotations

import os
import queue
import threading
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Self
from urllib.parse import parse_qs, quote, unquote, urlparse

from ..config import SftpConfig
from ..exceptions import CacheError, QueryCancelledError, SftpError, SourceNotFoundError
from .base import RemoteFileInfo
from .cache import CacheManager
from .credentials import (
    DEFAULT_KEYRING_SERVICE,
    SftpCredentials,
    build_sftp_credentials,
    get_keyring_password,
    keyring_account,
)
from .sftp import SftpSource

ProgressFn = Callable[[str, int, int], None]


@dataclass
class SftpLocation:
    host: str
    port: int
    username: str | None
    path: str
    date: str | None = None
    pattern: str | None = None
    recursive: bool = True

    @property
    def display(self) -> str:
        return f"sftp://{self.host}:{self.port}{self.path}"


@dataclass
class RemoteSelection:
    uri: str
    remote_path: str
    local_paths: list[Path]
    files: list[RemoteFileInfo]
    pulled: int = 0
    skipped: int = 0
    cache_root: Path = field(default_factory=Path)
    staged: int = 0  # compatibility with StagedSelection in templates

    @property
    def local_directory(self) -> Path:
        if not self.local_paths:
            return self.cache_root
        parents = [str(p.parent) for p in self.local_paths]
        try:
            common = os.path.commonpath(parents)
        except ValueError:
            return self.local_paths[0].parent
        return Path(common)

    @property
    def total_bytes(self) -> int:
        return sum(f.size for f in self.files)


def parse_sftp_location(uri: str) -> SftpLocation:
    """Parse ``sftp://[user@]host[:port]/path?date=YYYY-MM-DD&pattern=*.jsonl&recursive=0``.

    Convenience: when the host is omitted but the login is an email-style
    username (``sftp://user@example.com@:22/path``), the email domain is used as
    the host and the full login is kept as the username. Explicit hosts always
    win, so ``sftp://user@example.com@sftp.example.com:22/path`` targets
    ``sftp.example.com``.
    """
    if not uri.startswith("sftp://"):
        raise SftpError(f"Not an sftp:// URI: {uri!r}")
    u = urlparse(uri)
    username = unquote(u.username) if u.username else None
    host = u.hostname
    if not host and username and "@" in username:
        domain = username.rsplit("@", 1)[1].strip()
        if "." in domain:
            host = domain
    if not host:
        raise SftpError(
            f"SFTP URI is missing a host: {uri!r}. Enter the server host separately "
            f"(for example sftp.example.com); the username may contain '@'."
        )
    qs = parse_qs(u.query)
    date = qs["date"][0] if qs.get("date") else None
    pattern = qs["pattern"][0] if qs.get("pattern") else None
    recursive_raw = (qs.get("recursive") or ["1"])[0].lower()
    return SftpLocation(
        host=host,
        port=u.port or 22,
        username=username,
        path=unquote(u.path) or "/",
        date=date,
        pattern=pattern,
        recursive=recursive_raw not in {"0", "false", "no"},
    )


def build_sftp_uri(host: str, path: str = "/", *, port: int = 22,
                   username: str | None = None) -> str:
    """Build an ``sftp://`` URI, tolerating copy/paste of ``user@host`` or a full URI.

    The username is percent-encoded, so email-style logins such as
    ``user@example.com`` round-trip safely through ``parse_sftp_location``.
    A missing host raises a clear ``SftpError`` instead of producing a URI that
    fails later with ``urlparse`` returning no hostname.
    """
    raw = (host or "").strip()
    if raw.lower().startswith(("sftp://", "ssh://")):
        parsed = urlparse(raw)
        raw = parsed.hostname or ""
        port = parsed.port or port
        if not username and parsed.username:
            username = unquote(parsed.username)
    if "@" in raw:
        # Common paste: the login (often an email) was entered in the host box.
        prefix, _, suffix = raw.rpartition("@")
        if not suffix:
            raise SftpError(f"SFTP host is invalid: {host!r}")
        if not username:
            username = prefix
        raw = suffix
    if raw.count(":") == 1 and not raw.startswith("["):
        # Also accept host:port pasted into the host field.
        host_part, _, port_part = raw.partition(":")
        if not port_part.isdigit():
            raise SftpError(f"SFTP host is invalid: {host!r}")
        raw, port = host_part, int(port_part)
    if not raw:
        raise SftpError(
            "SFTP host is required. Enter the server host separately "
            "(for example sftp.example.com); the username may contain '@'."
        )
    if not 0 < int(port) < 65536:
        raise SftpError(f"SFTP port is invalid: {port!r}")
    remote_path = (path or "/").strip() or "/"
    if not remote_path.startswith("/"):
        remote_path = "/" + remote_path
    userinfo = f"{quote(username, safe='')}@" if username else ""
    return f"sftp://{userinfo}{raw}:{int(port)}{remote_path}"


def _safe_remote_relpath(remote_path: str) -> PurePosixPath:
    parts = [p for p in PurePosixPath(remote_path).parts if p not in {"", "/", ".", ".."}]
    return PurePosixPath(*parts) if parts else PurePosixPath("root")


def local_target(cache_dir: Path, host: str, port: int, remote_path: str) -> Path:
    """Deterministic local cache path for a remote file."""
    host_dir = f"{host}_{port}" if port != 22 else host
    return Path(cache_dir) / host_dir / _safe_remote_relpath(remote_path)


def remote_checksum_if_needed(cache: CacheManager, key: str, *, size: int, mtime: float,
                              checksum: Callable[[], str | None] | None) -> str | None:
    """Only ask the server for a digest when a cached file's size matches but mtime drifted.

    A per-file ``sha256sum`` over SSH costs a round trip; for thousands of new files
    it dominated pulls even though a checksum cannot change the download decision.
    """
    entry = cache.peek(key)
    if entry is None or entry.source_size != size or not cache.config.skip_unchanged:
        return None
    if mtime <= 0 or abs(entry.source_mtime - mtime) <= 1.0:
        return None
    return checksum() if checksum else None


def _check_pull_budget(cache: CacheManager, *, files: Sequence[RemoteFileInfo], pending_bytes: int) -> None:
    """Fail before a large direct pull instead of silently evicting its own files.

    The cache evicts by LRU while a pull runs. If the selection is larger than the
    cache budget, early files would be deleted before the query ever reads them.
    Callers should use staging or streaming for those datasets.
    """
    max_size = int(cache.config.max_size_bytes or 0)
    total = sum(f.size for f in files)
    if max_size > 0 and total > max_size:
        raise CacheError(
            f"Selection is {_fmt(total)} but cache.max_size_bytes is {_fmt(max_size)}. "
            f"A direct pull would evict files before the query reads them. "
            f"Use `rakedb pull --mode stage` (compact Parquet) or `rakedb query --per-file` "
            f"(one bounded window at a time), or raise cache.max_size_bytes."
        )
    cache.ensure_free_space(pending_bytes)


def _fmt(value: int) -> str:
    size = float(max(0, value))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _raise_if_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise QueryCancelledError("Query was cancelled.")


def _resolve_credentials(loc: SftpLocation, cfg: SftpConfig,
                         credentials: SftpCredentials | None) -> SftpCredentials:
    if credentials is not None:
        return credentials
    username = loc.username or cfg.username or os.environ.get("RAKEDB_SFTP_USERNAME", "")
    # The web app and CLI save passwords under a stable server+login key. Use
    # the same key here so a saved connection works without re-entering the
    # password and without embedding it in the URI.
    password = None
    if username:
        service = cfg.password_keyring_service or DEFAULT_KEYRING_SERVICE
        account = keyring_account(host=loc.host, port=loc.port, username=username)
        password = get_keyring_password(service=service, account=account)
    return build_sftp_credentials(
        username=username,
        password_env=cfg.password_env or None,
        password_keyring_service=None,
        explicit_password=password,
        private_key_path=cfg.private_key_path or None,
        private_key_passphrase_env=cfg.private_key_passphrase_env or None,
    )


def _make_sftp(loc: SftpLocation, cfg: SftpConfig, credentials: SftpCredentials) -> SftpSource:
    return SftpSource(
        host=loc.host,
        port=loc.port,
        credentials=credentials,
        timeout_seconds=cfg.timeout_seconds,
        known_hosts_path=cfg.known_hosts_path or None,
        strict_host_key_checking=cfg.strict_host_key_checking,
        max_retries=cfg.max_retries,
        retry_backoff_seconds=cfg.retry_backoff_seconds,
        verify_checksum=cfg.verify_checksum,
    )


def list_remote_files(uri: str, *, sftp_config: SftpConfig | None = None,
                      credentials: SftpCredentials | None = None, date: str | None = None,
                      pattern: str | None = None,
                      recursive: bool | None = None) -> tuple[SftpLocation, list[RemoteFileInfo]]:
    """List a remote SFTP selection without downloading anything."""
    cfg = sftp_config or SftpConfig()
    loc = parse_sftp_location(uri)
    date = date or loc.date
    pattern = pattern or loc.pattern
    recursive = loc.recursive if recursive is None else recursive
    creds = _resolve_credentials(loc, cfg, credentials)
    source = _make_sftp(loc, cfg, creds)
    try:
        files = source.list_files(loc.path, recursive=recursive, pattern=pattern, date=date)
    finally:
        source.close()
    if not files:
        raise SourceNotFoundError(
            f"No remote files found at {loc.path!r} on {loc.host}"
            + (f" for date {date}" if date else "")
            + (f" matching {pattern!r}" if pattern else "")
            + ". Check the path/date/pattern and SFTP permissions."
        )
    return loc, files


def resolve_remote_source(
    uri: str,
    *,
    cache: CacheManager,
    sftp_config: SftpConfig | None = None,
    credentials: SftpCredentials | None = None,
    date: str | None = None,
    pattern: str | None = None,
    recursive: bool | None = None,
    progress: ProgressFn | None = None,
    files: Sequence[RemoteFileInfo] | None = None,
    cancel_event: threading.Event | None = None,
) -> RemoteSelection:
    """List a remote path, download missing/changed files into the cache, return local paths.

    Skips unchanged files (size+mtime/checksum), resumes partial downloads, verifies
    integrity. Never writes to the remote server.
    """
    cfg = sftp_config or SftpConfig()
    loc = parse_sftp_location(uri)
    date = date or loc.date
    pattern = pattern or loc.pattern
    recursive = loc.recursive if recursive is None else recursive
    creds = _resolve_credentials(loc, cfg, credentials)

    def _make_source() -> SftpSource:
        return _make_sftp(loc, cfg, creds)

    source = _make_source()
    pulled = skipped = 0
    local_paths: list[Path] = []
    with source:
        if files is None:
            files = source.list_files(loc.path, recursive=recursive, pattern=pattern, date=date)
        else:
            files = list(files)
        if not files:
            raise SourceNotFoundError(
                f"No remote files found at {loc.path!r} on {loc.host}"
                + (f" for date {date}" if date else "")
                + (f" matching {pattern!r}" if pattern else "")
                + ". Check the path/date/pattern and SFTP permissions."
            )
        # Decide locally which files are unchanged; downloads are then batched.
        pending: list[tuple[RemoteFileInfo, Path, str, str | None]] = []
        for info in files:
            _raise_if_cancelled(cancel_event)
            dest = local_target(cache.directory, loc.host, loc.port, info.path)
            key = f"sftp://{loc.host}:{loc.port}{info.path}"
            remote_sum = remote_checksum_if_needed(
                cache, key, size=info.size, mtime=info.mtime,
                checksum=partial(source.remote_checksum, info.path) if cfg.verify_checksum else None)
            if (dest.exists() and cache.is_unchanged(key, source_size=info.size,
                                                    source_mtime=info.mtime,
                                                    source_checksum=remote_sum)):
                skipped += 1
                cache.touch(key, save=False)
                local_paths.append(dest)
            else:
                pending.append((info, dest, key, remote_sum))

        pending_bytes = sum(info.size for info, _dest, _key, _sum in pending)
        _check_pull_budget(cache, files=files, pending_bytes=pending_bytes)

        workers = max(1, int(cfg.max_parallel_downloads or 1))
        workers = min(workers, len(pending)) if pending else 1
        try:
            if workers <= 1:
                for index, (info, dest, key, remote_sum) in enumerate(pending, start=1):
                    _raise_if_cancelled(cancel_event)
                    source.download(info.path, dest, resume=True, expected_size=info.size)
                    cache.store(key, dest, source_path=info.path, source_size=info.size,
                                source_mtime=info.mtime, source_checksum=remote_sum, save=False)
                    pulled += 1
                    local_paths.append(dest)
                    if index % 100 == 0:
                        cache.flush()
                    if progress:
                        progress(info.path, skipped + index, len(files))
            else:
                _pull_parallel(pending, _make_source, workers, cache, progress,
                               skipped=skipped, total=len(files),
                               on_pulled=local_paths.append, cancel_event=cancel_event)
                pulled = len(pending)
        finally:
            cache.flush()

    # Parallel completions arrive out of order; keep the result deterministic.
    local_paths.sort()
    return RemoteSelection(
        uri=loc.display,
        remote_path=loc.path,
        local_paths=local_paths,
        files=files,
        pulled=pulled,
        skipped=skipped,
        cache_root=cache.directory,
    )


def _pull_parallel(pending: list[tuple[RemoteFileInfo, Path, str, str | None]],
                   make_source: Callable[[], SftpSource], workers: int, cache: CacheManager,
                   progress: ProgressFn | None, *, skipped: int, total: int,
                   on_pulled: Callable[[Path], None],
                   cancel_event: threading.Event | None = None) -> None:
    """Download files over a bounded pool of independent SFTP connections."""
    pool_sources: list[SftpSource] = [make_source() for _ in range(workers)]
    available: queue.Queue[SftpSource] = queue.Queue()
    for src in pool_sources:
        available.put(src)

    def _task(info: RemoteFileInfo, dest: Path) -> Path:
        src = available.get()
        try:
            return src.download(info.path, dest, resume=True, expected_size=info.size)
        finally:
            available.put(src)

    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_task, info, dest): (info, dest, key, remote_sum)
                       for info, dest, key, remote_sum in pending}
            try:
                for done, fut in enumerate(as_completed(futures), start=1):
                    _raise_if_cancelled(cancel_event)
                    info, dest, key, remote_sum = futures[fut]
                    fut.result()
                    cache.store(key, dest, source_path=info.path, source_size=info.size,
                                source_mtime=info.mtime, source_checksum=remote_sum, save=False)
                    on_pulled(dest)
                    if done % 100 == 0:
                        cache.flush()
                    if progress:
                        progress(info.path, skipped + done, total)
            finally:
                for fut in futures:
                    fut.cancel()
    finally:
        for src in pool_sources:
            src.close()


class _SourcePool:
    """A fixed set of SFTP connections reused across streaming windows."""

    def __init__(self, make_source: Callable[[], SftpSource], size: int):
        self.size = max(1, int(size))
        self._sources = [make_source() for _ in range(self.size)]
        self._available: queue.Queue[SftpSource] = queue.Queue()
        for src in self._sources:
            self._available.put(src)

    def download(self, info: RemoteFileInfo, dest: Path) -> Path:
        src = self._available.get()
        try:
            return src.download(info.path, dest, resume=True, expected_size=info.size)
        finally:
            self._available.put(src)

    def close(self) -> None:
        for src in self._sources:
            src.close()
        self._sources.clear()


class RemoteFileStream:
    """Download a remote selection in bounded windows and release files after use.

    Unlike :func:`resolve_remote_source` this never materialises the whole
    dataset. ``batches()`` yields at most ``window_files`` / ``window_bytes`` of
    raw files; ``release()`` unpins them and (by default) deletes files this
    stream downloaded. Use it for per-file queries and Parquet staging.

    Use as a context manager: ``with RemoteFileStream(...) as stream:``.
    """

    def __init__(self, uri: str, *, cache: CacheManager, sftp_config: SftpConfig | None = None,
                 credentials: SftpCredentials | None = None, date: str | None = None,
                 pattern: str | None = None, recursive: bool | None = None,
                 window_files: int | None = None, window_bytes: int | None = None,
                 keep: bool = False, progress: ProgressFn | None = None,
                 skip_if: Callable[[RemoteFileInfo], bool] | None = None,
                 files: Sequence[RemoteFileInfo] | None = None,
                 cancel_event: threading.Event | None = None):
        self.uri = uri
        self.cache = cache
        self.sftp_config = sftp_config or SftpConfig()
        self.credentials = credentials
        self.date = date
        self.pattern = pattern
        self.recursive = recursive
        self.window_files = max(1, int(window_files or cache.config.stream_window_files or 1))
        self.window_bytes = max(1, int(window_bytes or cache.config.stream_window_bytes or 1))
        self.keep = keep
        self.progress = progress
        self.skip_if = skip_if
        self.cancel_event = cancel_event
        # An already-listed selection avoids a second remote directory walk
        # (which dominates large listings); ``auto`` mode reuses its listing.
        self._prelisted = list(files) if files is not None else None

        self.files: list[RemoteFileInfo] = []
        self.total = 0
        self.pulled = 0
        self.skipped = 0
        self.already_skipped = 0
        self._loc: SftpLocation | None = None
        self._source: SftpSource | None = None
        self._pool: _SourcePool | None = None
        self._sequence: list[tuple[RemoteFileInfo, Path, str, bool, str | None]] = []
        self._key_by_path: dict[str, str] = {}
        self._info_by_path: dict[str, RemoteFileInfo] = {}
        self._downloaded: set[str] = set()
        self._active: set[str] = set()
        self._cursor = 0
        self._done = 0
        self._opened = False

    # ------------------------------------------------------------- lifecycle
    def open(self) -> Self:
        if self._opened:
            return self
        self._loc = parse_sftp_location(self.uri)
        date = self.date or self._loc.date
        pattern = self.pattern or self._loc.pattern
        recursive = self._loc.recursive if self.recursive is None else self.recursive
        loc = self._loc
        cfg = self.sftp_config
        creds = _resolve_credentials(loc, cfg, self.credentials)
        self._source = _make_sftp(loc, cfg, creds)
        self._source.connect()
        try:
            if self._prelisted is not None:
                files = list(self._prelisted)
            else:
                files = self._source.list_files(loc.path, recursive=recursive, pattern=pattern, date=date)
        except Exception:
            self._source.close()
            self._source = None
            raise
        if not files:
            self._source.close()
            self._source = None
            raise SourceNotFoundError(
                f"No remote files found at {loc.path!r} on {loc.host}"
                + (f" for date {date}" if date else "")
                + (f" matching {pattern!r}" if pattern else "")
                + ". Check the path/date/pattern and SFTP permissions."
            )

        self.files = files
        self.total = len(files)
        for info in files:
            if self.skip_if is not None and self.skip_if(info):
                self.already_skipped += 1
                continue
            dest = local_target(self.cache.directory, loc.host, loc.port, info.path)
            key = f"sftp://{loc.host}:{loc.port}{info.path}"
            remote_sum = remote_checksum_if_needed(
                self.cache, key, size=info.size, mtime=info.mtime,
                checksum=partial(self._source.remote_checksum, info.path)
                if cfg.verify_checksum else None)
            cached = bool(dest.exists() and self.cache.is_unchanged(
                key, source_size=info.size, source_mtime=info.mtime, source_checksum=remote_sum))
            if cached:
                self.skipped += 1
            self._sequence.append((info, dest, key, cached, remote_sum))
            self._key_by_path[str(dest)] = key
            self._info_by_path[str(dest)] = info
        self._opened = True
        return self

    def close(self) -> None:
        # Never leave leased files behind, even on an exception mid-window.
        if self._active:
            self.release([Path(p) for p in list(self._active)])
        if self._pool is not None:
            self._pool.close()
            self._pool = None
        if self._source is not None:
            self._source.close()
            self._source = None
        self.cache.flush()
        self._opened = False

    def __enter__(self) -> Self:
        return self.open()

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -------------------------------------------------------------- accessors
    def info_for(self, local_path: str | Path) -> RemoteFileInfo:
        return self._info_by_path[str(local_path)]

    def key_for(self, local_path: str | Path) -> str:
        return self._key_by_path[str(local_path)]

    # --------------------------------------------------------------- batching
    def batches(self) -> Iterator[list[Path]]:
        """Yield bounded windows of local paths; call ``release()`` when consumed."""
        if not self._opened:
            self.open()
        while self._cursor < len(self._sequence):
            _raise_if_cancelled(self.cancel_event)
            batch: list[tuple[RemoteFileInfo, Path, str, bool, str | None]] = []
            batch_bytes = 0
            while self._cursor < len(self._sequence) and len(batch) < self.window_files:
                item = self._sequence[self._cursor]
                info = item[0]
                if batch and batch_bytes + info.size > self.window_bytes:
                    break
                batch.append(item)
                batch_bytes += info.size
                self._cursor += 1

            pending = [item for item in batch if not item[3]]
            needed = sum(item[0].size for item in pending)
            if needed:
                self.cache.ensure_free_space(needed)
            if pending:
                try:
                    self._download(pending)
                except BaseException:
                    # A cancelled/failed window must not leave unbounded raw
                    # files behind: delete downloads that were not committed.
                    for _info, dest, key, cached, _sum in pending:
                        if cached:
                            continue
                        try:
                            dest.unlink(missing_ok=True)
                        except OSError:
                            pass
                        self.cache.discard(key, save=False)
                    self.cache.flush()
                    raise

            paths: list[Path] = []
            for info, dest, key, cached, _sum in batch:
                self.cache.pin(key)
                self.cache.touch(key, save=False)
                self._active.add(str(dest))
                if not cached:
                    self._downloaded.add(str(dest))
                paths.append(dest)
            self.cache.flush()
            self._done += len(batch)
            if self.progress:
                for info, dest, _key, _cached, _sum in batch:
                    self.progress(info.path, self._done, self.total)
            yield paths

    def _download(self, pending: list[tuple[RemoteFileInfo, Path, str, bool, str | None]]) -> None:
        cfg = self.sftp_config
        workers = min(max(1, int(cfg.max_parallel_downloads or 1)), len(pending))
        if workers <= 1:
            assert self._source is not None
            for info, dest, _key, _cached, _sum in pending:
                _raise_if_cancelled(self.cancel_event)
                self._source.download(info.path, dest, resume=True, expected_size=info.size)
        else:
            if self._pool is None or self._pool.size < workers:
                if self._pool is not None:
                    self._pool.close()
                assert self._loc is not None
                loc = self._loc
                creds = _resolve_credentials(loc, cfg, self.credentials)
                self._pool = _SourcePool(lambda: _make_sftp(loc, cfg, creds), workers)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(self._pool.download, info, dest): (info, dest)
                           for info, dest, _key, _cached, _sum in pending}
                for fut in as_completed(futures):
                    fut.result()
                    _raise_if_cancelled(self.cancel_event)
        for info, dest, key, _cached, remote_sum in pending:
            self.cache.store(key, dest, source_path=info.path, source_size=info.size,
                             source_mtime=info.mtime, source_checksum=remote_sum, save=False)
            self.pulled += 1

    # --------------------------------------------------------------- release
    def release(self, paths: Sequence[str | Path], *, delete_all: bool = False) -> None:
        """Unpin paths and delete files this stream downloaded (unless ``keep``).

        ``delete_all=True`` also deletes files that were already cached before the
        stream started; staging uses it to reclaim raw disk after conversion.
        """
        for raw_path in paths:
            sp = str(raw_path)
            key = self._key_by_path.get(sp)
            if key is None:
                continue
            self.cache.unpin(key)
            should_delete = delete_all or (not self.keep and sp in self._downloaded)
            if should_delete:
                self.cache.discard(key, save=False)
            self._active.discard(sp)
            self._downloaded.discard(sp)
        # Index persistence is batched at window/close boundaries. Flushing here
        # would rewrite the whole index once per file (O(n^2) on large selections).

