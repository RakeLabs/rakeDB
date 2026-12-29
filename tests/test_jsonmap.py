"""Unit tests for map shape detection, type inference and streaming parsing."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from rakedb.engine.jsonio import _open_text
from rakedb.engine.jsonmap import (
    MapShape,
    infer_type,
    iter_json_map,
    merge_types,
    top_level_shape,
    top_level_shape_stream,
    type_from_json,
    type_to_json,
    type_to_sql,
)


def _shape_of(path: Path) -> MapShape:
    with _open_text(path) as fh:
        return top_level_shape_stream(fh)


def test_shape_of_record_map_and_array(tmp_path: Path) -> None:
    record = tmp_path / "record.json"
    record.write_text(json.dumps({"a": 1, "b": {"c": 2}}), encoding="utf-8")
    shape = _shape_of(record)
    assert shape.complete and shape.keys == 2 and not shape.is_map

    mapping = tmp_path / "map.json"
    mapping.write_text(json.dumps({f"K{i}": {"n": i} for i in range(200)}), encoding="utf-8")
    shape = _shape_of(mapping)
    assert shape.is_map and shape.keys >= 128

    array = tmp_path / "array.json"
    array.write_text(json.dumps([{"a": 1}]), encoding="utf-8")
    assert _shape_of(array) == MapShape(0, 0, False)


def test_shape_accepts_utf8_bom_on_map(tmp_path: Path) -> None:
    records = {f"K{i}": {"n": i} for i in range(130)}
    path = tmp_path / "bom.json"
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps(records).encode("utf-8"))
    assert _shape_of(path).is_map


def test_shape_streams_map_with_entries_larger_than_head_budget(tmp_path: Path) -> None:
    # 150 * 60 KB > the 8 MB soft cap; detection must keep scanning by
    # skipping value bodies rather than decoding or buffering them.
    records = {f"K_{i:04d}": {"n": i, "blob": "x" * 60_000} for i in range(150)}
    path = tmp_path / "large-entries.json"
    path.write_text(json.dumps(records), encoding="utf-8")
    assert path.stat().st_size > 8 * 1024 * 1024
    shape = _shape_of(path)
    assert shape.is_map


def test_shape_keeps_large_wide_record_a_record(tmp_path: Path) -> None:
    # A handful of big sections is a record, not an id map, even above 8 MB.
    record = {f"section_{i}": {"blob": "y" * 400_000} for i in range(20)}
    path = tmp_path / "wide.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    shape = _shape_of(path)
    assert shape.complete and shape.keys == 20 and not shape.is_map


def test_shape_of_truncated_prefix_is_partial_not_complete() -> None:
    shape = top_level_shape('{"a": {"x": 1}, "b": {"y": 2}, "c": {"z"')
    assert shape.keys == 3 and shape.object_values == 3 and not shape.complete


def test_streamed_detection_stops_after_enough_keys(tmp_path: Path) -> None:
    # Once 128 object-valued keys are seen, detection must not read the rest.
    records = {f"K_{i:05d}": {"n": i, "pad": "x" * 400} for i in range(5_000)}
    path = tmp_path / "many.json"
    path.write_text(json.dumps(records), encoding="utf-8")

    class CountingReader:
        def __init__(self, text: str) -> None:
            self.text = text
            self.pos = 0
            self.chars = 0

        def read(self, size: int = -1) -> str:
            limit = len(self.text) if size < 0 else size
            chunk = self.text[self.pos:self.pos + min(limit, 65_536)]
            self.pos += len(chunk)
            self.chars += len(chunk)
            return chunk

    reader = CountingReader(path.read_text(encoding="utf-8"))
    shape = top_level_shape_stream(reader)  # type: ignore[arg-type]
    assert shape.is_map
    assert reader.chars < path.stat().st_size


def test_iter_json_map_spans_chunks(tmp_path: Path) -> None:
    records = {f"K{i}": {"blob": "x" * 2_000_000} for i in range(3)}
    path = tmp_path / "spans.json"
    path.write_text(json.dumps(records), encoding="utf-8")
    with _open_text(path) as fh:
        pairs = list(iter_json_map(fh))
    assert [key for key, _ in pairs] == ["K0", "K1", "K2"]
    assert all(len(value["blob"]) == 2_000_000 for _, value in pairs)


def test_iter_json_map_rejects_non_object() -> None:
    from rakedb.engine.jsonmap import JsonMapMalformed

    with pytest.raises(JsonMapMalformed):
        list(iter_json_map(io.StringIO("[1, 2, 3]")))


def test_dynamic_nested_keys_become_map() -> None:
    import uuid

    value = {f"{uuid.UUID(int=i)}": {"n": i} for i in range(40)}
    spec = infer_type(value)
    assert spec is not None and spec[0] == "map"
    assert type_to_sql(spec).startswith("MAP(VARCHAR")


def test_identifier_sections_stay_struct() -> None:
    spec = infer_type({f"section_{i}": i for i in range(40)})
    assert spec is not None and spec[0] == "struct"


def test_merge_types_is_order_independent_for_fields() -> None:
    left = infer_type({"a": 1, "nested": {"x": 1}})
    right = infer_type({"b": "s", "nested": {"y": 2.5}})
    merged = merge_types(left, right)
    assert merged is not None and merged[0] == "struct"
    names = [name for name, _ in merged[1]]
    assert names[:2] == ["a", "nested"] and "b" in names
    nested = dict(merged[1])["nested"]
    assert nested is not None and nested[0] == "struct"
    assert [name for name, _ in nested[1]] == ["x", "y"]


def test_type_json_round_trip() -> None:
    spec = infer_type({"rows": [{"a": 1}], "labels": {"x": True}})
    assert type_from_json(json.loads(json.dumps(type_to_json(spec)))) == spec
