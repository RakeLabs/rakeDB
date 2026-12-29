"""Local cache manager with LRU + age-based eviction.

SFTP-pulled files are cached locally. Unchanged remote files are not re-downloaded.
Cache index is a JSON file; eviction keeps total size under ``max_size_bytes`` and
drops entries older than ``max_age_days``. Least-recently-used entries are evicted first.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..config import CacheConfig
from ..exceptions import CacheError

_INDEX_NAME = "cache_index.json"


@dataclass
class CacheEntry:
    key: str
    local_path: str
    size: int
    source_path: str
    source_size: int
    source_mtime: float
    source_checksum: str | None = None
    stored_at: float = field(default_factory=time.time)
    last_accessed: float = field(default_factory=time.time)
    checksum: str | None = None  # local sha256


class CacheManager:
    def __init__(self, directory: Path, config: CacheConfig | None = None):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.config = config or CacheConfig()
        self._index_path = self.directory / _INDEX_NAME
        self._lock = threading.RLock()
        self._index: dict[str, CacheEntry] = self._load_index()
        # Files leased by an active pull/query. Eviction must never delete them.
        self._pins: dict[str, int] = {}
        # Batch persistence: thousands of per-file store/touch/discard calls must
        # not rewrite the whole index each time (that is O(n^2) on big pulls).
        self._dirty = False

    # ----------------------------------------------------------- persistence
    def _load_index(self) -> dict[str, CacheEntry]:
        if not self._index_path.is_file():
            return {}
        try:
            raw = json.loads(self._index_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
        out: dict[str, CacheEntry] = {}
        for k, v in raw.items():
            try:
                out[k] = CacheEntry(**v)
            except TypeError:
                continue
        return out

    def _save_index(self) -> None:
        with self._lock:
            tmp = self._index_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({k: asdict(v) for k, v in self._index.items()}, default=str),
                           encoding="utf-8")
            os.replace(tmp, self._index_path)
            self._dirty = False

    # ------------------------------------------------------------------- ops
    def local_path_for(self, key: str) -> Path:
        safe = _safe_key(key)
        return self.directory / safe

    def get(self, key: str) -> CacheEntry | None:
        with self._lock:
            entry = self._index.get(key)
            if not entry:
                return None
            if not Path(entry.local_path).exists():
                del self._index[key]
                self._dirty = True
                self._save_index()
                return None
            entry.last_accessed = time.time()
            # Do not rewrite the index on every read; flush() persists it later.
            self._dirty = True
            return entry

    def is_unchanged(self, key: str, *, source_size: int, source_mtime: float, source_checksum: str | None = None) -> bool:
        """True if cached copy matches remote (size+mtime, optional checksum)."""
        with self._lock:
            return self._is_unchanged(key, source_size=source_size, source_mtime=source_mtime,
                                      source_checksum=source_checksum)

    def peek(self, key: str) -> CacheEntry | None:
        """Entry metadata without updating last_accessed or rewriting the index."""
        with self._lock:
            entry = self._index.get(key)
            if entry is None or not Path(entry.local_path).exists():
                return None
            return entry

    def _is_unchanged(self, key: str, *, source_size: int, source_mtime: float,
                      source_checksum: str | None = None) -> bool:
        entry = self._index.get(key)
        if not entry or not Path(entry.local_path).exists():
            return False
        if not self.config.skip_unchanged:
            return False
        if entry.source_size != source_size:
            return False
        # mtime may drift slightly on some SFTP servers; require size + (mtime or checksum)
        if source_checksum and entry.source_checksum:
            return source_checksum == entry.source_checksum
        return not (abs(entry.source_mtime - source_mtime) > 1.0 and source_mtime > 0)

    def store(self, key: str, local_path: Path, *, source_path: str, source_size: int, source_mtime: float,
              source_checksum: str | None = None, checksum: str | None = None,
              save: bool = True) -> CacheEntry:
        """Index a cached file. ``save=False`` batches persistence; call ``flush()`` later."""
        try:
            size = local_path.stat().st_size
        except OSError as exc:
            raise CacheError(f"Cannot stat cached file {local_path}: {exc}") from exc
        with self._lock:
            entry = CacheEntry(key=key, local_path=str(local_path), size=size, source_path=source_path,
                               source_size=source_size, source_mtime=source_mtime, source_checksum=source_checksum,
                               checksum=checksum, stored_at=time.time(), last_accessed=time.time())
            self._index[key] = entry
            self._dirty = True
            if save:
                self._save_index()
                self.evict()
            return entry

    def flush(self) -> None:
        """Persist pending index changes and enforce eviction once.

        Callers that process thousands of files should use ``save=False`` plus
        periodic ``flush()``; an unchanged index is a cheap no-op.
        """
        with self._lock:
            if not self._dirty:
                return
            self._save_index()
            self._evict()

    def touch(self, key: str, *, save: bool = True) -> None:
        """Mark an entry as recently used. ``save=False`` batches the index write."""
        with self._lock:
            if key in self._index:
                self._index[key].last_accessed = time.time()
                self._dirty = True
                if save:
                    self._save_index()

    def evict(self) -> int:
        """Enforce max_age_days + max_size_bytes (LRU). Returns number evicted."""
        with self._lock:
            return self._evict()

    def _evict(self) -> int:
        evicted = 0
        now = time.time()
        max_age_seconds = self.config.max_age_days * 86400
        # age-based
        for key in list(self._index.keys()):
            if key in self._pins:
                continue
            e = self._index[key]
            if max_age_seconds > 0 and (now - e.last_accessed) > max_age_seconds:
                self._remove(key, save=False)
                evicted += 1
        # size-based LRU
        max_size = self.config.max_size_bytes
        if max_size > 0:
            total = sum(e.size for e in self._index.values())
            ordered = sorted(self._index.values(), key=lambda e: e.last_accessed)
            for e in ordered:
                if total <= max_size:
                    break
                if e.key in self._pins:
                    continue
                total -= e.size
                self._remove(e.key, save=False)
                evicted += 1
        if evicted:
            self._save_index()
        return evicted

    def _remove(self, key: str, *, save: bool = True) -> None:
        entry = self._index.pop(key, None)
        if entry:
            try:
                Path(entry.local_path).unlink(missing_ok=True)
            except OSError:
                pass
            self._pins.pop(key, None)
            self._dirty = True
            if save:
                self._save_index()

    # ------------------------------------------------------------- leases
    def pin(self, *keys: str) -> None:
        """Lease one or more entries so eviction cannot delete them mid-query."""
        with self._lock:
            for key in keys:
                self._pins[key] = self._pins.get(key, 0) + 1

    def unpin(self, *keys: str) -> None:
        """Release a lease. The file becomes evictable only when no lease remains."""
        with self._lock:
            for key in keys:
                count = self._pins.get(key, 0) - 1
                if count > 0:
                    self._pins[key] = count
                else:
                    self._pins.pop(key, None)

    def is_pinned(self, key: str) -> bool:
        with self._lock:
            return key in self._pins

    def pinned_keys(self) -> set[str]:
        with self._lock:
            return set(self._pins)

    def discard(self, key: str, *, save: bool = True) -> bool:
        """Delete a cached file and its index entry (e.g. after Parquet staging)."""
        with self._lock:
            existed = key in self._index
            self._pins.pop(key, None)
            self._remove(key, save=False)
            if save:
                self._save_index()
            return existed

    # ---------------------------------------------------------- disk budget
    def free_bytes(self, directory: str | Path | None = None) -> int:
        """Free bytes on the filesystem holding the cache (or ``directory``)."""
        target = Path(directory) if directory else self.directory
        try:
            target.mkdir(parents=True, exist_ok=True)
            return int(shutil.disk_usage(target).free)
        except OSError as exc:
            raise CacheError(f"Cannot check free space for {target}: {exc}") from exc

    def ensure_free_space(self, required_bytes: int, *, directory: str | Path | None = None) -> None:
        """Refuse to start/continue a pull that would cross the free-space reserve."""
        required = max(0, int(required_bytes))
        reserve = max(0, int(self.config.min_free_bytes))
        free = self.free_bytes(directory)
        if free - required < reserve:
            raise CacheError(
                f"Not enough free disk space in {Path(directory) if directory else self.directory}: "
                f"need {_fmt_bytes(required)} plus a {_fmt_bytes(reserve)} reserve, "
                f"only {_fmt_bytes(free)} is free. Free space, narrow the date/pattern, "
                f"or use staging/streaming to process a bounded window."
            )

    def clear(self) -> None:
        for key in list(self._index.keys()):
            self._remove(key)
        self._save_index()

    def total_size(self) -> int:
        return sum(e.size for e in self._index.values())

    def entries(self) -> list[CacheEntry]:
        return list(self._index.values())


def _safe_key(key: str) -> str:
    safe = key.replace("://", "_").replace("/", "_").replace("\\", "_").replace(":", "_").replace("@", "_")
    safe = "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in safe)
    return safe or "cache_entry"


def _fmt_bytes(value: int) -> str:
    size = float(max(0, value))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def sha256_file(path: Path, *, chunk: int = 1 << 20) -> str:
    import hashlib
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def copy_with_resume(src_reader, dst_part: Path, *, already: int = 0) -> int:
    """Copy remaining bytes from an already-positioned reader to dst_part. Returns total written."""
    mode = "ab" if already > 0 else "wb"
    total = already
    with dst_part.open(mode) as out:
        while True:
            block = src_reader.read(1 << 20)
            if not block:
                break
            out.write(block)
            total += len(block)
    return total


def atomic_publish(part: Path, final: Path) -> None:
    os.replace(part, final)
