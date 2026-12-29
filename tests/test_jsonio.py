"""Flexible JSON processing + malformed handling."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rakedb.engine.jsonio import JsonFormat, JsonMode, scan_jsonl, sniff_format
from rakedb.exceptions import JsonParseError

FIXTURES = Path(__file__).parent / "fixtures"


def test_sniff_jsonl(tmp_path: Path) -> None:
    p = tmp_path / "x.jsonl"
    p.write_text('{"a":1}\n{"a":2}\n', encoding="utf-8")
    assert sniff_format(p) == JsonFormat.JSONL


def test_sniff_array(tmp_path: Path) -> None:
    p = tmp_path / "x.json"
    p.write_text(json.dumps([{"a": 1}, {"a": 2}]), encoding="utf-8")
    assert sniff_format(p) == JsonFormat.ARRAY


def test_sniff_single_object(tmp_path: Path) -> None:
    p = tmp_path / "x.json"
    p.write_text(json.dumps({"a": 1, "b": {"c": 2}}), encoding="utf-8")
    assert sniff_format(p) == JsonFormat.OBJECT


def test_sniff_pretty_object_with_nested_object_array(tmp_path: Path) -> None:
    # A pretty-printed object with arrays of objects must not look like JSONL.
    p = tmp_path / "x.json"
    payload = {"id": 1, "items": [{"a": 1}, {"a": 2}], "more": [{"b": 3}]}
    p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    assert sniff_format(p) == JsonFormat.OBJECT


def test_sniff_corrupt_gzip_has_actionable_error(tmp_path: Path) -> None:
    p = tmp_path / "broken.json.gz"
    p.write_bytes(b"this is not gzip")
    with pytest.raises(JsonParseError, match="corrupt"):
        sniff_format(p)


def test_sniff_binary_file_has_actionable_error(tmp_path: Path) -> None:
    p = tmp_path / "dump.json"
    p.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x00")
    with pytest.raises(JsonParseError, match="binary"):
        sniff_format(p)


def test_scan_jsonl_counts_malformed(tmp_path: Path) -> None:
    p = tmp_path / "x.jsonl"
    p.write_text('{"a":1}\nBAD\n{"a":2}\n\n[]\n"scalar"\n', encoding="utf-8")
    rep = scan_jsonl(p)
    assert rep.valid_records == 2
    assert rep.malformed_records == 1
    assert rep.non_object_records == 2  # [] and "scalar"
    assert rep.blank_lines == 1
    assert rep.rejects  # kept original raw lines
    assert not rep.is_clean


def test_json_mode_coerce() -> None:
    assert JsonMode.coerce("strict") == JsonMode.STRICT
    assert JsonMode.coerce("permissive") == JsonMode.PERMISSIVE


def test_original_source_unmodified(tmp_path: Path) -> None:
    p = tmp_path / "x.jsonl"
    original = '{"a":1}\n{"a":2}\n'
    p.write_text(original, encoding="utf-8")
    scan_jsonl(p)
    assert p.read_text(encoding="utf-8") == original
