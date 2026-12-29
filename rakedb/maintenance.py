"""Storage maintenance: measure and remove rakeDB's cache and temp data.

Only directories rakeDB itself writes are touched:

* the download cache (``~/.rakedb/cache`` by default) - remote files pulled
  from SFTP/HTTP; they are downloaded again when needed;
* staged Parquet (``~/.rakedb/staging``) - compact copies of large remote
  selections; rebuilt when needed;
* query temp (``~/.rakedb/tmp``) - DuckDB spill files, the flattened JSON
  map cache and cleaned JSONL, plus the scratch/cache folders older versions
  wrote into the system temp directory.

Catalog, audit log, converted Parquet output and saved connections are never
removed. Files held open by a running process are skipped and reported rather
than truncated, so this is safe to run while the app is open.
"""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from .config import RakeDBConfig
from .exceptions import RakeDBError

AREA_KEYS = ("cache", "staging", "temp")


@dataclass(frozen=True)
class StorageArea:
    """One category of disposable data and the directories it lives in."""

    key: str
    label: str
    description: str
    paths: tuple[Path, ...]
    bytes: int = 0
    files: int = 0

    @property
    def exists(self) -> bool:
        return any(p.exists() for p in self.paths)


@dataclass(frozen=True)
class ClearOutcome:
    """What a clear operation actually removed."""

    key: str
    label: str
    freed_bytes: int
    removed_files: int
    skipped: tuple[str, ...] = ()


def format_bytes(n: float) -> str:
    """Human-readable size (``1.5 GB``)."""
    value = float(max(0.0, float(n)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"  # pragma: no cover - loop always returns


def _dedupe(paths: Iterable[Path]) -> tuple[Path, ...]:
    """Absolute paths with nested duplicates removed (a parent covers a child)."""
    kept: list[Path] = []
    for raw in paths:
        try:
            path = Path(raw).expanduser().resolve()
        except OSError:
            path = Path(raw).expanduser().absolute()
        if any(path == seen or seen in path.parents for seen in kept):
            continue
        kept = [seen for seen in kept if path not in seen.parents]
        kept.append(path)
    return tuple(kept)


def _legacy_temp_paths() -> list[Path]:
    """Cache/scratch folders older builds wrote into the system temp directory."""
    base = Path(tempfile.gettempdir())
    return [base / "json_map_cache", base / "rakedb_clean"]


def storage_areas(cfg: RakeDBConfig) -> list[StorageArea]:
    """The disposable areas for this configuration, measured."""
    areas = [
        StorageArea(
            key="cache",
            label="Download cache",
            description="Remote files pulled from SFTP/HTTP; downloaded again when needed.",
            paths=_dedupe([cfg.cache_dir]),
        ),
        StorageArea(
            key="staging",
            label="Staged Parquet",
            description="Compact Parquet for large remote selections; rebuilt when needed.",
            paths=_dedupe([cfg.staging_dir]),
        ),
        StorageArea(
            key="temp",
            label="Query temp & caches",
            description="DuckDB spill, flattened JSON map cache and cleaned JSONL.",
            paths=_dedupe([cfg.temp_dir, *_legacy_temp_paths()]),
        ),
    ]
    return [measure(a) for a in areas]


def measure(area: StorageArea) -> StorageArea:
    total = files = 0
    for root in area.paths:
        size, count = _measure_path(root)
        total += size
        files += count
    return replace(area, bytes=total, files=files)


def _measure_path(path: Path) -> tuple[int, int]:
    """(bytes, files) under ``path`` without following symlinks or failing on locks."""
    try:
        st = path.lstat()
    except OSError:
        return 0, 0
    if stat.S_ISLNK(st.st_mode):
        return 0, 0
    if not stat.S_ISDIR(st.st_mode):
        return int(st.st_size), 1
    total = files = 0
    for dirpath, _dirnames, filenames in os.walk(path, followlinks=False):
        for name in filenames:
            try:
                fst = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            if stat.S_ISLNK(fst.st_mode):
                continue
            total += int(fst.st_size)
            files += 1
    return total, files


def normalize_keys(keys: Sequence[str]) -> set[str]:
    """Validate area names; empty or ``all`` means every area."""
    wanted = {str(k).strip().lower() for k in keys if str(k).strip()}
    if not wanted or "all" in wanted:
        return set(AREA_KEYS)
    unknown = wanted - set(AREA_KEYS)
    if unknown:
        raise RakeDBError(
            f"Unknown storage area(s): {', '.join(sorted(unknown))}. "
            f"Choose from {', '.join(AREA_KEYS)} or all."
        )
    return wanted


def clear_areas(cfg: RakeDBConfig, keys: Sequence[str]) -> list[ClearOutcome]:
    """Remove the selected areas. Raises before deleting anything unsafe."""
    wanted = normalize_keys(keys)
    protected = [cfg.catalog_file, cfg.audit_dir]
    return [clear_area(a, protected=protected) for a in storage_areas(cfg) if a.key in wanted]


def clear_area(area: StorageArea, *, protected: Sequence[Path] = ()) -> ClearOutcome:
    """Remove everything inside an area's directories, skipping files in use."""
    freed = removed = 0
    skipped: list[str] = []
    for root in area.paths:
        _guard(root, protected)
        if not root.exists() and not root.is_symlink():
            continue
        if root.is_file() or root.is_symlink():
            before = _measure_path(root)
            try:
                root.unlink()
            except OSError as exc:
                skipped.append(f"{root}: {exc.strerror or exc}")
            after = _measure_path(root) if root.exists() else (0, 0)
            freed += before[0] - after[0]
            removed += before[1] - after[1]
            continue
        try:
            entries = list(root.iterdir())
        except OSError as exc:
            skipped.append(f"{root}: {exc.strerror or exc}")
            continue
        for entry in entries:
            before = _measure_path(entry)
            failure = ""
            try:
                if entry.is_dir() and not entry.is_symlink():
                    _remove_tree(entry)
                else:
                    entry.unlink()
            except OSError as exc:
                failure = f"{entry}: {exc.strerror or exc}"
            after = _measure_path(entry) if entry.exists() else (0, 0)
            freed += before[0] - after[0]
            removed += before[1] - after[1]
            if failure:
                skipped.append(failure)
            elif after[1]:
                skipped.append(f"{entry}: {after[1]} file(s) in use were kept")
    return ClearOutcome(area.key, area.label, freed, removed, tuple(skipped))


def _remove_tree(path: Path) -> None:
    """rmtree that retries read-only entries (Windows) and never truncates files."""

    def _retry(func, target, _exc) -> None:  # type: ignore[no-untyped-def]
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except OSError:
            pass

    shutil.rmtree(path, onexc=_retry)


def _guard(root: Path, protected: Sequence[Path]) -> None:
    """Refuse to clear a filesystem root, home/cwd, or anything holding real data."""
    path = root.expanduser().resolve()
    if path.parent == path:
        raise RakeDBError(f"Refusing to clear {path}: it is a filesystem root.")
    if path == Path.home().resolve() or path == Path.cwd().resolve():
        raise RakeDBError(f"Refusing to clear {path}: it is your home or working directory.")
    for item in protected:
        other = Path(item).expanduser().resolve()
        if other == path or path in other.parents:
            raise RakeDBError(
                f"Refusing to clear {path}: it contains rakeDB data at {other}. "
                "Point the cache or temp directory somewhere else first."
            )
