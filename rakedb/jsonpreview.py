"""Bounded JSON document preview for the JSON Explorer page.

Loads one file from a source (file / folder / glob), parses it as JSON,
JSONL or the first complete JSON value, and prunes the result so a huge
document cannot freeze the browser. Nothing here writes to disk or changes
the source.
"""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .engine.jsonio import JsonParseError, _open_text
from .exceptions import SourceNotFoundError
from .sources.local import discover_source_files

TRUNCATED_KEY = "__rakedb_truncated__"
DEFAULT_MAX_BYTES = 32 * 1024 * 1024
DEFAULT_MAX_NODES = 100_000
DEFAULT_MAX_CHILDREN = 2_000
DEFAULT_MAX_RECORDS = 2_000
MAX_DEPTH = 64


@dataclass
class _Budget:
    left: int


def _read_text(path: Path, max_bytes: int) -> tuple[str, bool]:
    lowered = path.name.lower()
    if lowered.endswith((".zst", ".zstd")):
        raise JsonParseError(
            f"Cannot preview {path.name}: zstd is only readable by DuckDB. "
            "Decompress it first (zstd -d) or query it in the SQL editor."
        )
    try:
        with _open_text(path) as fh:
            text = fh.read(max_bytes + 1)
    except OSError as exc:
        raise SourceNotFoundError(f"Cannot read {path}: {exc}") from exc
    return (text[:max_bytes], True) if len(text) > max_bytes else (text, False)


def _parse(text: str, *, max_records: int) -> tuple[Any, str, str]:
    """Parse JSON or JSONL. Returns (doc, format, note).

    A text/CSV/log file that merely *starts* with a number must not be shown as
    a one-value JSON document, so the "first complete value" fallback is only
    used when the content actually looks like JSON.
    """
    try:
        return json.loads(text), "json", ""
    except json.JSONDecodeError:
        pass
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) > 1:
        records: list[Any] = []
        for i, line in enumerate(lines[:max_records]):
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                if records:
                    return (records, "jsonl",
                            f"line {i + 1} is not valid JSON; showing the first {len(records)} record(s).")
                break
        else:
            if records:
                note = ("" if len(lines) <= max_records
                        else f"only the first {max_records} of {len(lines)} records are shown.")
                return records, "jsonl", note
    stripped = text.lstrip()
    if stripped[:1] in ("{", "["):
        try:
            doc, _end = json.JSONDecoder().raw_decode(stripped)
            return doc, "json", "the file is truncated or has trailing data; showing the first JSON value."
        except json.JSONDecodeError as exc:
            raise JsonParseError(
                "This file is not complete JSON in the first "
                f"{len(text):,} characters: {exc.msg} at line {exc.lineno}, column {exc.colno}. "
                "It may be truncated, or not a JSON file."
            ) from exc
    first = next((ln.strip() for ln in lines), "")
    snippet = (first[:120] + "…") if len(first) > 120 else first
    raise JsonParseError(
        f"This file is not JSON: it starts with {snippet!r}. "
        "If it is CSV/TSV or a log file, query it in the SQL editor; "
        "otherwise pick a JSON/JSONL file from the list."
    )


def _kind(value: Any) -> str:
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    if value is None:
        return "null"
    return type(value).__name__


def _prune(value: Any, budget: _Budget, *, max_children: int) -> Any:
    """Copy a document breadth-first, bounding nodes, children and depth.

    Breadth-first matters for browsing: the top-level keys are all kept (up to
    ``max_children``) before the budget is spent on their descendants, instead
    of the first subtree eating the whole budget.
    """
    if not isinstance(value, (dict, list)):
        return value
    root: Any = {} if isinstance(value, dict) else []
    queue: deque[tuple[Any, Any, int]] = deque([(value, root, 0)])
    while queue:
        source, target, depth = queue.popleft()
        items = list(source.items()) if isinstance(source, dict) else list(enumerate(source))
        added = 0
        for key, child in items:
            if added >= max_children or budget.left <= 0 or depth >= MAX_DEPTH:
                break
            budget.left -= 1
            if isinstance(child, (dict, list)):
                if depth + 1 >= MAX_DEPTH:
                    copy: Any = f"[{_kind(child)} deeper than {MAX_DEPTH} levels]"
                else:
                    copy = {} if isinstance(child, dict) else []
                    queue.append((child, copy, depth + 1))
            else:
                copy = child
            if isinstance(target, dict):
                target[str(key)] = copy
            else:
                target.append(copy)
            added += 1
        remaining = len(items) - added
        if remaining:
            noun = "keys" if isinstance(source, dict) else "items"
            if isinstance(target, dict):
                target[TRUNCATED_KEY] = f"{remaining} more {noun}"
            else:
                target.append({TRUNCATED_KEY: f"{remaining} more {noun}"})
    return root


def preview_payload(
    source: str,
    *,
    file: str = "",
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_nodes: int = DEFAULT_MAX_NODES,
    max_children: int = DEFAULT_MAX_CHILDREN,
    max_records: int = DEFAULT_MAX_RECORDS,
) -> dict[str, Any]:
    """Read one file from ``source`` and return a bounded, JSON-safe preview."""
    files = [str(p) for p in discover_source_files(source)]
    if not files:
        raise SourceNotFoundError(
            f"No JSON/JSONL/CSV/Parquet files found for {source!r}. "
            "Check the path, folder or glob."
        )
    files = sorted(files, key=lambda p: (_file_rank(p), p))
    chosen = Path(file) if file else Path(files[0])
    if file:
        # Only files that the source actually resolved may be previewed. An
        # absolute path or ``..`` must not escape the source/allowlist.
        allowed = {Path(p).resolve() for p in files}
        try:
            resolved = chosen.resolve()
        except OSError as exc:
            raise SourceNotFoundError(f"Cannot resolve {file!r}: {exc}") from exc
        if resolved not in allowed:
            raise SourceNotFoundError(f"{file!r} is not part of {source!r}.")
    text, truncated = _read_text(chosen, max_bytes)
    if not text.strip():
        return {"file": str(chosen), "files": files, "format": "json", "truncated_read": False,
                "bytes_read": 0, "nodes": 0, "document": None, "empty": True, "note": ""}
    doc, fmt, note = _parse(text, max_records=max_records)
    budget = _Budget(left=max_nodes)
    pruned = _prune(doc, budget, max_children=max_children)
    shown = max_nodes - budget.left
    if doc is not None and shown == 0:
        shown = 1  # a scalar document is one node
    return {
        "file": str(chosen),
        "files": files,
        "format": fmt,
        "note": note,
        "truncated_read": truncated,
        "bytes_read": len(text),
        "nodes": shown,
        "document": pruned,
        "empty": False,
    }


def _file_rank(path: str) -> int:
    """Prefer JSON files when a folder contains a mix (JSON, CSV, Parquet)."""
    from .sources.local import detect_source_format
    return {"json": 0, "jsonl": 0, "csv": 1, "tsv": 1, "parquet": 2}.get(
        detect_source_format(Path(path).name) or "", 3)
