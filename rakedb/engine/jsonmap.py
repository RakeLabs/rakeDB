"""Map-document detection, streaming flattening and schema inference.

A *map document* is a top-level JSON object whose values are records, e.g.
``{"id_1": {...}, "id_2": {...}}``. Read as one wide record it becomes one
column per key, which is both slow and unusable for large id spaces. This
module turns such a document into rows (``rakedb_key`` + the record fields) while
streaming, so memory is bounded by the largest single entry.

The schema is inferred from every record while flattening (not from a sample),
so fields that only appear late in a large document are never dropped.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from typing import IO, Any

# Shape/size limits are about resources, not about any particular data domain.
MIN_KEYS = 128
HEAD_CHUNK = 65_536
HEAD_MAX = 8 * 1024 * 1024
# Detection skips values structurally, so it can keep reading past HEAD_MAX when
# the keys seen so far all look like records. This bounds how much of a single
# enormous record we are willing to read before classifying it as a record.
STREAM_MAX = 64 * 1024 * 1024
READ_CHUNK = 1024 * 1024
MAX_RECORD_BYTES = 64 * 1024 * 1024
MAX_FILE_BYTES = 512 * 1024 * 1024


def _budget_gb(name: str, default_gb: float) -> int:
    raw = os.environ.get(name)
    if not raw:
        return int(default_gb * 1024 ** 3)
    try:
        value = float(raw)
    except ValueError:
        return int(default_gb * 1024 ** 3)
    return int(value * 1024 ** 3) if value > 0 else int(default_gb * 1024 ** 3)


DEFAULT_TOTAL_BUDGET = _budget_gb("RAKEDB_JSON_MAP_BUDGET_GB", 8)

# Nested objects wider than this are treated as key/value maps rather than
# structs; a 600-field struct is unusable (and DuckDB plans it pathologically).
MAX_STRUCT_FIELDS = 256

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_STRUCTURE = re.compile(r'["{}\[\]]')
_STRING_END = re.compile(r'["\\]')

# Reserved column names added by flattening.
KEY_COLUMN = "rakedb_key"
SCALAR_COLUMN = "rakedb_value"


class JsonMapTooLarge(Exception):
    """A map exceeds the per-file or total flattening budget."""


class JsonMapMalformed(Exception):
    """The document is not a well-formed JSON map."""


class MapShape:
    __slots__ = ("complete", "keys", "object_values")

    def __init__(self, keys: int, object_values: int, complete: bool) -> None:
        self.keys = keys
        self.object_values = object_values
        self.complete = complete

    @property
    def is_map(self) -> bool:
        # A map must have many keys and be overwhelmingly object-valued.
        # A normal wide record with a few nested fields stays a record.
        return (self.keys >= MIN_KEYS
                and self.object_values >= 1
                and self.object_values >= int(self.keys * 0.8))

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, MapShape):
            return NotImplemented
        return (self.keys, self.object_values, self.complete) == (
            other.keys, other.object_values, other.complete)

    def __repr__(self) -> str:
        return (f"MapShape(keys={self.keys}, object_values={self.object_values}, "
                f"complete={self.complete})")


def top_level_shape(text: str) -> MapShape:
    """Inspect a JSON prefix without decoding values.

    Counts top-level keys, how many have object values, and whether the
    top-level object closed inside ``text``. A key whose value is still
    incomplete may be counted, but ``complete`` stays False, so a truncated
    prefix is still safe to classify.
    """
    i, n = 0, len(text)
    while i < n and text[i].isspace():
        i += 1
    if i >= n or text[i] != "{":
        return MapShape(0, 0, False)
    i += 1
    keys = 0
    object_values = 0
    complete = False
    while i < n:
        while i < n and (text[i].isspace() or text[i] == ","):
            i += 1
        if i >= n:
            break
        if text[i] == "}":
            complete = True
            break
        if text[i] != '"':
            break
        j = i + 1
        while j < n:
            if text[j] == "\\":
                j += 2
                continue
            if text[j] == '"':
                break
            j += 1
        if j >= n:
            break
        i = j + 1
        while i < n and text[i].isspace():
            i += 1
        if i >= n or text[i] != ":":
            break
        i += 1
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            break
        if text[i] == "{":
            object_values += 1
        keys += 1
        depth = 0
        while i < n:
            ch = text[i]
            if ch == '"':
                i += 1
                while i < n:
                    if text[i] == "\\":
                        i += 2
                        continue
                    if text[i] == '"':
                        break
                    i += 1
            elif ch in "[{":
                depth += 1
            elif ch in "]}":
                depth -= 1
                if depth == 0:
                    i += 1
                    break
            elif depth == 0 and ch == ",":
                break
            i += 1
    return MapShape(keys, object_values, complete)


class _StreamScanner:
    """Minimal incremental JSON structure walker over a text stream.

    Only the current read chunk is buffered; values are skipped structurally,
    so a top-level object with very large entries can still be classified
    without decoding or materialising those entries.
    """

    __slots__ = ("buf", "consumed", "eof", "fh", "i")

    def __init__(self, fh: IO[str]) -> None:
        self.fh = fh
        self.buf = ""
        self.i = 0
        self.eof = False
        self.consumed = 0

    def fill(self) -> bool:
        if self.eof:
            return False
        chunk = self.fh.read(READ_CHUNK)
        if not chunk:
            self.eof = True
            return False
        self.consumed += len(chunk)
        self.buf = self.buf[self.i:] + chunk
        self.i = 0
        return True

    def has_char(self) -> bool:
        while self.i >= len(self.buf):
            if not self.fill():
                return False
        return True

    def skip_ws(self) -> None:
        while True:
            while self.i < len(self.buf) and self.buf[self.i].isspace():
                self.i += 1
            if self.i < len(self.buf) or not self.fill():
                return

    def skip_string(self) -> None:
        self.i += 1  # opening quote
        while True:
            if self.i >= len(self.buf) and not self.fill():
                raise JsonMapMalformed("unterminated JSON string")
            # Jump to the next quote/escape; value bodies can be megabytes long
            # and a per-character loop would dominate detection.
            found = _STRING_END.search(self.buf, self.i)
            if found is None:
                self.i = len(self.buf)
                if not self.fill():
                    raise JsonMapMalformed("unterminated JSON string")
                continue
            self.i = found.start()
            if self.buf[self.i] == '"':
                self.i += 1
                return
            if self.i + 1 >= len(self.buf):
                if not self.fill():
                    raise JsonMapMalformed("unterminated JSON string")
                continue
            self.i += 2

    def skip_value(self) -> None:
        """Advance past one JSON value without materialising it."""
        self.skip_ws()
        if not self.has_char():
            raise JsonMapMalformed("unexpected end of JSON input")
        ch = self.buf[self.i]
        if ch == '"':
            self.skip_string()
            return
        if ch in "[{":
            depth = 0
            while True:
                if self.i >= len(self.buf) and not self.fill():
                    raise JsonMapMalformed("unterminated JSON value")
                found = _STRUCTURE.search(self.buf, self.i)
                if found is None:
                    self.i = len(self.buf)
                    continue
                self.i = found.start()
                ch = self.buf[self.i]
                if ch == '"':
                    self.skip_string()
                    continue
                self.i += 1
                if ch in "[{":
                    depth += 1
                elif ch in "]}":
                    depth -= 1
                    if depth == 0:
                        return
            return
        # Number, true, false or null: ends at a delimiter or whitespace.
        while True:
            if self.i >= len(self.buf):
                if not self.fill():
                    return
                continue
            ch = self.buf[self.i]
            if ch.isspace() or ch in ",}]":
                return
            self.i += 1


def top_level_shape_stream(fh: IO[str], *, soft_max: int = HEAD_MAX,
                           hard_max: int = STREAM_MAX) -> MapShape:
    """Classify a streamed JSON document without reading all of it.

    Stops as soon as the answer is unambiguous: a complete object, a key whose
    value is not an object, a confirmed map, or a resource bound. A document
    whose keys are all records keeps being scanned past ``soft_max`` up to
    ``hard_max`` so maps with large entries are still recognised, while a
    handful of very large non-record sections is not read indefinitely.
    """
    scanner = _StreamScanner(fh)
    scanner.skip_ws()
    if not scanner.has_char() or scanner.buf[scanner.i] != "{":
        return MapShape(0, 0, False)
    scanner.i += 1
    keys = 0
    object_values = 0
    complete = False
    while True:
        if scanner.consumed > hard_max:
            break
        scanner.skip_ws()
        while scanner.has_char() and scanner.buf[scanner.i] == ",":
            scanner.i += 1
            scanner.skip_ws()
        if not scanner.has_char():
            break
        if scanner.buf[scanner.i] == "}":
            complete = True
            scanner.i += 1
            break
        if scanner.buf[scanner.i] != '"':
            break  # not an object literal
        scanner.skip_string()
        scanner.skip_ws()
        if not scanner.has_char() or scanner.buf[scanner.i] != ":":
            break
        scanner.i += 1
        scanner.skip_ws()
        if scanner.has_char() and scanner.buf[scanner.i] == "{":
            object_values += 1
        keys += 1
        shape = MapShape(keys, object_values, False)
        if shape.is_map:
            return shape  # enough evidence; do not scan the whole document
        if object_values < int(keys * 0.8):
            break  # scalar-valued keys: an ordinary record
        if scanner.consumed >= soft_max and keys < 8:
            break  # a handful of huge sections, not an id map
        scanner.skip_value()
    return MapShape(keys, object_values, complete)


def iter_json_map(fh: IO[str], *, max_record_bytes: int = MAX_RECORD_BYTES
                  ) -> Iterator[tuple[str, Any]]:
    """Yield ``(key, value)`` from a JSON object, reading incrementally.

    The buffer holds at most one top-level entry (plus a read chunk), so memory
    does not grow with the file size.
    """
    decoder = json.JSONDecoder()
    buf = ""
    eof = False

    def fill() -> None:
        nonlocal buf, eof
        if eof:
            return
        chunk = fh.read(READ_CHUNK)
        if not chunk:
            eof = True
        else:
            buf += chunk

    def skip_ws() -> None:
        nonlocal buf
        while True:
            buf = buf.lstrip()
            if buf or eof:
                return
            fill()

    def decode_value() -> tuple[Any, int]:
        nonlocal buf
        while True:
            try:
                value, end = decoder.raw_decode(buf)
            except json.JSONDecodeError:
                if eof:
                    raise
                fill()
                if len(buf) > max_record_bytes + READ_CHUNK:
                    raise JsonMapTooLarge(
                        "one JSON map entry exceeds the "
                        f"{max_record_bytes // (1024 ** 2)} MB per-entry limit; "
                        "split that record or convert the map to JSONL/Parquet")
                continue
            if end == len(buf) and not eof:
                fill()
                continue
            return value, end

    fill()
    skip_ws()
    if not buf.startswith("{"):
        raise JsonMapMalformed("not a JSON object")
    buf = buf[1:]
    while True:
        skip_ws()
        while buf.startswith(","):
            buf = buf[1:]
            skip_ws()
        if not buf:
            if eof:
                return
            fill()
            continue
        if buf[0] == "}":
            return
        key, end = decode_value()
        if not isinstance(key, str):
            raise JsonMapMalformed("JSON map key is not a string")
        buf = buf[end:]
        skip_ws()
        while not buf.startswith(":"):
            if eof:
                raise JsonMapMalformed("malformed JSON map")
            fill()
            skip_ws()
        buf = buf[1:]
        skip_ws()
        value, end = decode_value()
        buf = buf[end:]
        yield key, value


# ------------------------------------------------------------------ type model
# A type is ``None`` (only nulls seen) or a tuple:
#   ("bool",) ("int",) ("float",) ("str",) ("json",)
#   ("list", element_type)
#   ("struct", ((field, type), ...))
#   ("map", value_type)          # string-keyed map with dynamic keys
TypeSpec = tuple[Any, ...] | None


def _dynamic_key(key: str) -> bool:
    """A key that is an identifier is a field; an id/UUID/URL-ish key is data."""
    return not _IDENTIFIER.match(key) or len(key) > 64


def _map_value_type(fields: list[tuple[str, TypeSpec]]) -> TypeSpec:
    value_type: TypeSpec = None
    for _, spec in fields:
        value_type = merge_types(value_type, spec)
    return value_type


def infer_type(value: Any) -> TypeSpec:
    if value is None:
        return None
    if isinstance(value, bool):
        return ("bool",)
    if isinstance(value, int):
        return ("int",) if -(2 ** 63) <= value < 2 ** 63 else ("json",)
    if isinstance(value, float):
        return ("float",)
    if isinstance(value, str):
        return ("str",)
    if isinstance(value, list):
        item: TypeSpec = None
        for element in value:
            item = merge_types(item, infer_type(element))
        return ("list", item)
    if isinstance(value, dict):
        fields: list[tuple[str, TypeSpec]] = []
        for key, element in value.items():
            fields.append((str(key), infer_type(element)))
        if _is_dynamic_map(fields):
            return ("map", _map_value_type(fields))
        return ("struct", tuple(fields))
    return ("json",)


def _is_dynamic_map(fields: list[tuple[str, TypeSpec]]) -> bool:
    """Decide whether an object is a key/value map rather than a record.

    Small objects with identifier-like keys stay structs (stable columns).
    Large objects, or objects whose keys are ids/UUIDs/URLs, are maps; this is
    what keeps a UUID-keyed sub-object from becoming a 600-column struct.
    """
    if len(fields) >= MAX_STRUCT_FIELDS:
        return True
    if len(fields) >= 32:
        dynamic = sum(1 for name, _ in fields if _dynamic_key(name))
        if dynamic >= max(1, len(fields) // 4):
            return True
    return False


def merge_types(left: TypeSpec, right: TypeSpec) -> TypeSpec:
    """Least common type of two observations (pure, no I/O)."""
    if left is None:
        return right
    if right is None:
        return left
    if left == right:
        return left
    lk, rk = left[0], right[0]
    if lk == "json" or rk == "json":
        return ("json",)
    if {lk, rk} == {"int", "float"}:
        return ("float",)
    if lk == "list" and rk == "list":
        return ("list", merge_types(left[1], right[1]))
    if lk == "map" and rk == "map":
        return ("map", merge_types(left[1], right[1]))
    if lk == "struct" and rk == "struct":
        order: list[str] = []
        found: dict[str, TypeSpec] = {}
        for name, spec in left[1]:
            order.append(name)
            found[name] = spec
        for name, spec in right[1]:
            if name in found:
                found[name] = merge_types(found[name], spec)
            else:
                found[name] = spec
                order.append(name)
        # Duplicate names can only come from a malformed Python dict; keep first.
        seen: set[str] = set()
        fields: list[tuple[str, TypeSpec]] = []
        for name in order:
            if name in seen:
                continue
            seen.add(name)
            fields.append((name, found[name]))
        if _is_dynamic_map(fields):
            return ("map", _map_value_type(fields))
        return ("struct", tuple(fields))
    # struct + map, or incompatible scalar/container shapes.
    return ("json",)


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def type_to_sql(spec: TypeSpec) -> str:
    if spec is None:
        return "VARCHAR"
    kind = spec[0]
    if kind == "bool":
        return "BOOLEAN"
    if kind == "int":
        return "BIGINT"
    if kind == "float":
        return "DOUBLE"
    if kind == "str":
        return "VARCHAR"
    if kind == "json":
        return "JSON"
    if kind == "map":
        return f"MAP(VARCHAR, {type_to_sql(spec[1] if spec[1] is not None else ('json',))})"
    if kind == "list":
        return f"{type_to_sql(spec[1])}[]" if spec[1] is not None else "JSON[]"
    if kind == "struct":
        fields = spec[1]
        if not fields:
            return "JSON"
        return "STRUCT(" + ", ".join(f"{quote_ident(n)} {type_to_sql(t)}" for n, t in fields) + ")"
    return "JSON"


def type_to_json(spec: TypeSpec) -> Any:
    if spec is None:
        return None
    if spec[0] == "list":
        return ["list", type_to_json(spec[1])]
    if spec[0] == "map":
        return ["map", type_to_json(spec[1])]
    if spec[0] == "struct":
        return ["struct", [[n, type_to_json(t)] for n, t in spec[1]]]
    return [spec[0]]


def type_from_json(raw: Any) -> TypeSpec:
    if raw is None:
        return None
    if not isinstance(raw, list) or not raw:
        raise ValueError("invalid cached type")
    if raw[0] == "list":
        return ("list", type_from_json(raw[1] if len(raw) > 1 else None))
    if raw[0] == "map":
        return ("map", type_from_json(raw[1] if len(raw) > 1 else None))
    if raw[0] == "struct":
        return ("struct", tuple((str(n), type_from_json(t)) for n, t in raw[1]))
    return (str(raw[0]),)


def merge_columns(schemas: list[list[tuple[str, TypeSpec]]]) -> list[tuple[str, TypeSpec]]:
    """Union per-file schemas, keeping first-seen order and merging types."""
    order: list[str] = []
    types: dict[str, TypeSpec] = {}
    for schema in schemas:
        for name, spec in schema:
            if name in types:
                types[name] = merge_types(types[name], spec)
            else:
                order.append(name)
                types[name] = spec
    if KEY_COLUMN in types:
        order.remove(KEY_COLUMN)
        order.insert(0, KEY_COLUMN)
        types[KEY_COLUMN] = ("str",)
    return [(name, types[name]) for name in order]
