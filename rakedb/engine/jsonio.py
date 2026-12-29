"""Flexible JSON processing.

Supports JSONL (one object per line), JSON arrays, individual JSON objects, and
large JSON documents. Malformed records are handled gracefully in two modes:

* ``strict``     – any malformed record aborts with :class:`JsonParseError`.
* ``permissive`` – malformed records are skipped and reported; valid records load.

Original source data is never modified; source files are opened read-only.
Schemas evolve: unknown/extra fields are kept, missing/nulls are allowed, and
heterogeneous records are unioned by name.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import IO

from ..exceptions import JsonParseError, SourceNotFoundError

_SNIFF_BYTES = 1 << 20  # 1MiB; real records can have very large first lines


class JsonMode(str, Enum):
    STRICT = "strict"
    PERMISSIVE = "permissive"

    @classmethod
    def coerce(cls, value: str | JsonMode | None) -> JsonMode:
        if isinstance(value, cls):
            return value
        if value is None:
            return cls.PERMISSIVE
        try:
            return cls(str(value).lower())
        except ValueError as exc:
            raise JsonParseError(f"Unknown JSON mode {value!r}; expected 'strict' or 'permissive'") from exc


class JsonFormat(str, Enum):
    AUTO = "auto"
    JSONL = "jsonl"  # newline-delimited
    ARRAY = "array"  # a single JSON array of objects
    OBJECT = "object"  # a single JSON object

    @classmethod
    def coerce(cls, value: str | JsonFormat | None) -> JsonFormat:
        if isinstance(value, cls):
            return value
        if value is None:
            return cls.AUTO
        v = str(value).lower()
        aliases = {"newline_delimited": "jsonl", "ndjson": "jsonl", "jsonlines": "jsonl", "line": "jsonl"}
        try:
            return cls(aliases.get(v, v))
        except ValueError as exc:
            raise JsonParseError(f"Unknown JSON format {value!r}") from exc

    @property
    def duckdb_format(self) -> str:
        return {JsonFormat.JSONL: "newline_delimited", JsonFormat.ARRAY: "array", JsonFormat.OBJECT: "array"}[self]


@dataclass
class MalformedRecord:
    source_file: str
    line_number: int
    raw: str  # truncated original text, for debugging; never mutated
    error: str


@dataclass
class JsonlScanReport:
    source_file: str
    total_lines: int = 0
    blank_lines: int = 0
    valid_records: int = 0
    malformed_records: int = 0
    non_object_records: int = 0
    rejects: list[MalformedRecord] = field(default_factory=list)

    @property
    def is_clean(self) -> bool:
        return self.malformed_records == 0 and self.non_object_records == 0


def _is_gzip(path: Path | str) -> bool:
    return str(path).lower().endswith((".gz", ".gzip"))


def _open_text(path: Path) -> IO[str]:
    # Read-only, streaming; never load whole file. Transparent gzip, and
    # ``utf-8-sig`` accepts a BOM on the first JSON document/line.
    if _is_gzip(path):
        import gzip
        return gzip.open(path, "rt", encoding="utf-8-sig", errors="replace", newline="")  # type: ignore[return-value]
    return path.open("r", encoding="utf-8-sig", errors="replace", newline="")


def _open_binary(path: Path) -> IO[bytes]:
    if _is_gzip(path):
        import gzip
        return gzip.open(path, "rb")  # type: ignore[return-value]
    return path.open("rb")


def sniff_format(path: str | Path) -> JsonFormat:
    """Sniff JSONL vs array vs single object by scanning the first bytes (streaming)."""
    p = Path(path)
    if not p.is_file():
        raise SourceNotFoundError(f"Source file not found: {p}")
    name = p.name.lower()
    if name.endswith((".zst", ".zstd")):
        # stdlib cannot decompress zstd; let DuckDB auto-detect.
        return JsonFormat.AUTO
    try:
        with _open_binary(p) as fh:
            # Adaptive read: 64 KiB is enough when a newline is present; huge
            # single-line records need up to _SNIFF_BYTES to find the next record.
            head = fh.read(65_536)
            if b"\n" not in head:
                head += fh.read(_SNIFF_BYTES - len(head))
    except (OSError, EOFError) as exc:
        raise JsonParseError(
            f"Cannot read {p.name}: the file is compressed but corrupt, truncated, "
            f"or not in the format its extension claims ({exc})."
        ) from exc
    if head.startswith(b"\xef\xbb\xbf"):
        head = head[3:]
    if b"\x00" in head:
        raise JsonParseError(
            f"{p.name} contains NUL bytes and looks like binary data, not JSON/JSONL. "
            "Decompress or export it to a text format first.")
    # explicit JSONL extensions always newline-delimited
    if name.endswith((".jsonl", ".ndjson", ".jsonl.gz", ".ndjson.gz")):
        return JsonFormat.JSONL
    if not head.strip():
        return JsonFormat.JSONL  # empty file treated as empty JSONL
    text = head.decode("utf-8", errors="replace")
    kind = _document_kind(text)
    if kind == "jsonl":
        return JsonFormat.JSONL
    if kind == "array":
        return JsonFormat.ARRAY
    if kind == "object":
        return JsonFormat.OBJECT
    # Empty or a top-level scalar document: let DuckDB decide.
    return JsonFormat.ARRAY


def _document_kind(text: str) -> str:
    """Classify a JSON prefix structurally: object, array, jsonl or empty.

    Looks at the first complete top-level value. A multi-line pretty-printed
    object is one document; only a *second* top-level value after it makes the
    stream newline-delimited. This avoids the old ``}\\n{`` regex, which
    misread arrays of objects inside pretty-printed JSON as JSONL.
    """
    i, n = 0, len(text)
    while i < n and text[i].isspace():
        i += 1
    if i >= n:
        return "empty"
    first = text[i]
    if first not in "{[":
        return "scalar"
    depth = 0
    in_string = False
    escaped = False
    end = None
    for j in range(i, n):
        ch = text[j]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
            if depth == 0:
                end = j + 1
                break
    if end is None:
        # Prefix ends inside the first value: it is one (possibly large) document.
        return "object" if first == "{" else "array"
    k = end
    while k < n and (text[k].isspace() or text[k] == ","):
        k += 1
    if k >= n:
        return "object" if first == "{" else "array"
    return "jsonl"


def _looks_like_jsonl(text: str) -> bool:
    """Backwards-compatible helper: True when a prefix holds multiple values."""
    return _document_kind(text) == "jsonl"


def scan_jsonl(path: str | Path, *, max_rejects_kept: int = 100) -> JsonlScanReport:
    """Streaming line-by-line scan of a JSONL file. Never loads the whole file.

    Counts blank/malformed/non-object lines, keeps up to ``max_rejects_kept``
    original raw lines for diagnostics.
    """
    p = Path(path)
    if not p.is_file():
        raise SourceNotFoundError(f"Source file not found: {p}")
    report = JsonlScanReport(source_file=str(p))
    with _open_text(p) as fh:
        for line_number, raw_line in enumerate(fh, start=1):
            report.total_lines += 1
            stripped = raw_line.strip().rstrip(",").strip()
            if not stripped:
                report.blank_lines += 1
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError as exc:
                report.malformed_records += 1
                if len(report.rejects) < max_rejects_kept:
                    report.rejects.append(
                        MalformedRecord(str(p), line_number, stripped[:500], str(exc))
                    )
                continue
            if not isinstance(obj, dict):
                report.non_object_records += 1
                if len(report.rejects) < max_rejects_kept:
                    report.rejects.append(
                        MalformedRecord(str(p), line_number, stripped[:500], "not a JSON object")
                    )
                continue
            report.valid_records += 1
    return report


def iter_jsonl(path: str | Path) -> Iterator[dict]:
    """Stream valid JSON-object records from a JSONL file (memory-bounded)."""
    p = Path(path)
    with _open_text(p) as fh:
        for raw_line in fh:
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                yield obj


def prepare_jsonl(sources: list[str], out_path: str | Path, *, max_rejects_kept: int = 100) -> JsonlScanReport:
    """Streaming pre-clean: copy valid JSON-object lines to ``out_path`` as clean JSONL.

    Strips trailing commas, skips blank/malformed/non-object lines, never loads a
    whole file into memory, never modifies source. Original valid line content is
    preserved (minus a trailing comma). Returns an aggregate scan report.
    """
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    agg = JsonlScanReport(source_file=",".join(sources))
    with out_path.open("w", encoding="utf-8", newline="\n") as out:
        for src in sources:
            sp = Path(src)
            if not sp.is_file():
                continue
            with _open_text(sp) as fh:
                for line_number, raw_line in enumerate(fh, start=1):
                    agg.total_lines += 1
                    stripped = raw_line.strip()
                    if not stripped:
                        agg.blank_lines += 1
                        continue
                    candidate = stripped.rstrip(",").strip()  # tolerate trailing comma
                    try:
                        obj = json.loads(candidate)
                    except json.JSONDecodeError as exc:
                        agg.malformed_records += 1
                        if len(agg.rejects) < max_rejects_kept:
                            agg.rejects.append(MalformedRecord(str(sp), line_number, stripped[:500], str(exc)))
                        continue
                    if not isinstance(obj, dict):
                        agg.non_object_records += 1
                        if len(agg.rejects) < max_rejects_kept:
                            agg.rejects.append(MalformedRecord(str(sp), line_number, stripped[:500], "not a JSON object"))
                        continue
                    agg.valid_records += 1
                    out.write(candidate + "\n")
    return agg


def check_json_strict(path: str | Path, fmt: JsonFormat) -> None:
    """Validate a file fully; raise JsonParseError on any malformed content (strict mode)."""
    p = Path(path)
    try:
        if fmt == JsonFormat.JSONL:
            scan = scan_jsonl(p, max_rejects_kept=1)
            if not scan.is_clean:
                bad = scan.rejects[0] if scan.rejects else None
                loc = f"line {bad.line_number}" if bad else "unknown"
                raise JsonParseError(
                    f"Malformed JSONL in {p} at {loc}: "
                    f"{scan.malformed_records} malformed + {scan.non_object_records} non-object records. "
                    f"Use permissive mode to skip bad records."
                )
        else:
            text = p.read_text(encoding="utf-8", errors="strict")
            json.loads(text)
    except json.JSONDecodeError as exc:
        raise JsonParseError(f"Malformed JSON in {p}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise JsonParseError(f"File {p} is not valid UTF-8: {exc}") from exc

