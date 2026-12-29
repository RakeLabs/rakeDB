"""Local filesystem source (read-only)."""

from __future__ import annotations

import fnmatch
from pathlib import Path
from urllib.parse import unquote_plus, urlencode

from ..exceptions import SourceNotFoundError
from .base import RemoteFileInfo, SourceAdapter

JSON_EXTENSIONS = (".json", ".jsonl", ".ndjson", ".json.gz", ".jsonl.gz", ".ndjson.gz", ".json.zst", ".parquet")
# JSON source files (excluding Parquet, which uses read_parquet) for JSON scanning.
JSON_SOURCE_EXTENSIONS = (".json", ".jsonl", ".ndjson", ".json.gz", ".jsonl.gz", ".ndjson.gz", ".json.zst")
CSV_SOURCE_EXTENSIONS = (".csv", ".tsv", ".csv.gz", ".tsv.gz", ".csv.zst", ".tsv.zst")
SOURCE_EXTENSIONS = JSON_SOURCE_EXTENSIONS + CSV_SOURCE_EXTENSIONS

# Dump files often append decorations after the real extension, for example
# ``export_2026-12-05_366.csv-batch_2`` or ``export.csv-batch_1.gz``. Match
# format markers anywhere in the name and let the last marker win, so
# ``dump.json.gz.123.csv.gz`` is CSV (the outer format).
_COMPRESSION_SUFFIXES = (".gz", ".zst", ".bz2", ".xz")
_FORMAT_MARKERS: tuple[tuple[str, str], ...] = (
    (".jsonl", "jsonl"),
    (".ndjson", "jsonl"),
    (".json", "json"),
    (".csv", "csv"),
    (".tsv", "tsv"),
    (".parquet", "parquet"),
)


def detect_source_format(name: str) -> str | None:
    """Return ``json``/``jsonl``/``csv``/``tsv``/``parquet`` for a filename, or None."""
    n = name.lower()
    for suffix in _COMPRESSION_SUFFIXES:
        if n.endswith(suffix):
            n = n[:-len(suffix)]
            break
    best: tuple[int, str] | None = None
    for marker, fmt in _FORMAT_MARKERS:
        pos = n.rfind(marker)
        if pos >= 0 and (best is None or pos > best[0]):
            best = (pos, fmt)
    return best[1] if best else None


def is_json_file(name: str) -> bool:
    """True if filename looks like a JSON/JSONL source (not Parquet)."""
    return detect_source_format(name) in {"json", "jsonl"}


def is_csv_file(name: str) -> bool:
    """True for CSV/TSV sources (optionally gzip/zstd compressed)."""
    return detect_source_format(name) in {"csv", "tsv"}


def is_parquet_file(name: str) -> bool:
    """True if the filename identifies a Parquet source."""
    return detect_source_format(name) == "parquet"


def is_source_file(name: str) -> bool:
    """True for any supported text/tabular source (JSON, JSONL, CSV, TSV)."""
    return detect_source_format(name) in {"json", "jsonl", "csv", "tsv"}


def is_query_file(name: str) -> bool:
    """True for any file the engine can query, including Parquet."""
    return is_source_file(name) or is_parquet_file(name)


LOCAL_OPTION_KEYS = frozenset({"pattern", "date", "recursive"})


def split_local_options(source: str) -> tuple[str, dict[str, str]]:
    """Split rakeDB listing options (``?pattern=&date=&recursive=``) from a local source.

    The editor carries listing options in the source string just like
    ``sftp://`` and ``http(s)://`` sources. A real path may contain ``?`` as
    a glob wildcard, so only a ``?`` whose query parses entirely as known
    rakeDB options is treated as the option delimiter.
    """
    if not source or "?" not in source:
        return source, {}
    start = 0
    while True:
        idx = source.find("?", start)
        if idx <= 0:
            return source, {}
        base = source[:idx]
        query = source[idx + 1:]
        options: dict[str, str] = {}
        valid = bool(query)
        for part in query.split("&"):
            key, sep, value = part.partition("=")
            key = unquote_plus(key)
            if not sep or key not in LOCAL_OPTION_KEYS or key in options:
                valid = False
                break
            options[key] = unquote_plus(value)
        if valid:
            return base, options
        start = idx + 1


def build_local_source(path: str, *, pattern: str | None = None,
                       date: str | None = None, recursive: bool | None = None) -> str:
    """Attach listing options to a local path (inverse of :func:`split_local_options`)."""
    base, options = split_local_options(path)
    if pattern:
        options["pattern"] = pattern
    if date:
        options["date"] = date
    if recursive is not None:
        options["recursive"] = "true" if recursive else "false"
    if not options:
        return base
    return f"{base}?{urlencode(options)}"


def _matches_pattern(path: Path, pattern: str) -> bool:
    return (fnmatch.fnmatch(path.name, pattern)
            or fnmatch.fnmatch(str(path), pattern)
            or fnmatch.fnmatch(str(path).replace("\\", "/"), pattern))


def filter_source_files(files: list[Path], *, pattern: str | None = None,
                        date: str | None = None) -> list[Path]:
    """Apply filename pattern and date-folder filters to discovered files."""
    if not pattern and not date:
        return files
    out: list[Path] = []
    for path in files:
        if pattern and not _matches_pattern(path, pattern):
            continue
        if date and not _matches_date(str(path), path.name, date):
            continue
        out.append(path)
    return out


def _option_recursive(options: dict[str, str], default: bool) -> bool:
    raw = options.get("recursive")
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _has_glob_chars(value: str) -> bool:
    return any(ch in value for ch in "*?[")


def _has_path_sep(value: str) -> bool:
    return "/" in value or "\\" in value


def _walk_dir(root: Path, *, recursive: bool):
    """Yield ``(path, name)`` for files under ``root`` without stat-ing every entry."""
    import os

    if recursive:
        for base, _dirs, names in os.walk(root):
            for name in names:
                yield Path(base) / name, name
    else:
        try:
            with os.scandir(root) as entries:
                for entry in entries:
                    if entry.is_file():
                        yield Path(entry.path), entry.name
        except OSError:
            return


def discover_source_files(source: str, *, recursive: bool = True,
                          pattern: str | None = None, date: str | None = None) -> list[Path]:
    """Discover JSON/JSONL/CSV/TSV/Parquet files: single file, directory, or glob.

    Listing options embedded in ``source`` (``?pattern=&date=&recursive=``)
    are honored; explicit ``pattern``/``date`` arguments take precedence.
    Returns sorted list of existing source files. Source is read-only.
    """
    import glob as _glob

    source = str(source)
    base, options = split_local_options(source)
    if pattern is None:
        pattern = options.get("pattern") or None
    if date is None:
        date = options.get("date") or None
    recursive = _option_recursive(options, recursive)
    s = Path(base).expanduser()
    raw = str(s)
    if _has_glob_chars(raw):
        matches = sorted(_glob.glob(raw, recursive=True))
        files = [Path(m) for m in matches if Path(m).is_file() and is_query_file(Path(m).name)]
        return filter_source_files(files, pattern=pattern, date=date)
    if s.is_dir():
        if pattern and not _has_glob_chars(pattern) and not _has_path_sep(pattern):
            # An exact filename resolves directly, so pointing at a big folder
            # with ?pattern=name.json does not walk the whole tree.
            candidate = s / pattern
            if (candidate.is_file() and is_query_file(candidate.name)
                    and (not date or _matches_date(str(candidate), candidate.name, date))):
                return [candidate]
        simple = pattern if pattern and not _has_path_sep(pattern) else None
        found: list[Path] = []
        for candidate, name in _walk_dir(s, recursive=recursive):
            if not is_query_file(name):
                continue
            if simple is not None and not fnmatch.fnmatch(name, simple):
                continue
            if pattern and simple is None and not _matches_pattern(candidate, pattern):
                continue
            if date and not _matches_date(str(candidate), name, date):
                continue
            if candidate.is_file():
                found.append(candidate)
        return sorted(found)
    if s.is_file():
        return [s]
    return []


# Backwards-compatible alias (older callers/tests).
discover_json_files = discover_source_files


class LocalSource(SourceAdapter):
    def list_files(self, path: str, *, recursive: bool = True, pattern: str | None = None,
                   date: str | None = None) -> list[RemoteFileInfo]:
        path, options = split_local_options(path)
        pattern = pattern or options.get("pattern") or None
        date = date or options.get("date") or None
        recursive = _option_recursive(options, recursive)
        p = Path(path).expanduser()
        if not p.exists():
            raise SourceNotFoundError(f"Local source not found: {p}")
        out: list[RemoteFileInfo] = []
        if p.is_file():
            out.append(self._info(p))
            return out
        if pattern and not _has_glob_chars(pattern) and not _has_path_sep(pattern):
            candidate = p / pattern
            if candidate.is_file():
                return [self._info(candidate)]
        simple = pattern if pattern and not _has_path_sep(pattern) else None
        for child, name in _walk_dir(p, recursive=recursive):
            if simple is not None and not fnmatch.fnmatch(name, simple):
                continue
            if pattern and simple is None and not _matches_pattern(child, pattern):
                continue
            if date and not _matches_date(str(child), name, date):
                continue
            if not child.is_file():
                continue
            out.append(self._info(child))
        out.sort(key=lambda f: f.path)
        return out

    def read_bytes(self, path: str, *, offset: int = 0, length: int | None = None) -> bytes:
        p = Path(path).expanduser()
        if not p.is_file():
            raise SourceNotFoundError(f"File not found: {p}")
        with p.open("rb") as fh:
            fh.seek(offset)
            return fh.read(length) if length is not None else fh.read()

    def download(self, remote: str, local: Path, *, resume: bool = True) -> Path:
        src = Path(remote).expanduser()
        if not src.is_file():
            raise SourceNotFoundError(f"File not found: {src}")
        local.parent.mkdir(parents=True, exist_ok=True)
        import shutil
        shutil.copyfile(src, local)  # read-only source
        return local

    @staticmethod
    def _info(p: Path) -> RemoteFileInfo:
        st = p.stat()
        return RemoteFileInfo(path=str(p), name=p.name, size=st.st_size, mtime=st.st_mtime, is_dir=False)


def _matches_date(full: str, name: str, date: str) -> bool:
    return date in full or date in name
