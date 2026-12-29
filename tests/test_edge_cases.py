"""Edge cases found by large-scale regression: encodings, compression, malformed data, limits."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from rakedb.engine import DuckDBEngine
from rakedb.exceptions import EngineError, JsonParseError


def _count(engine: DuckDBEngine, path: Path) -> int:
    return engine.query_json(str(path), "SELECT count(*) FROM {source}").rows[0][0]


def test_gzip_jsonl(engine: DuckDBEngine, tmp_path: Path) -> None:
    p = tmp_path / "x.jsonl.gz"
    with gzip.open(p, "wt", encoding="utf-8") as fh:
        fh.write('{"e164":"1"}\n{"e164":"2"}\n')
    assert _count(engine, p) == 2


def test_gzip_json_array(engine: DuckDBEngine, tmp_path: Path) -> None:
    p = tmp_path / "x.json.gz"
    with gzip.open(p, "wt", encoding="utf-8") as fh:
        json.dump([{"e164": "1"}, {"e164": "2"}], fh)
    assert _count(engine, p) == 2


def test_utf8_bom_and_crlf(engine: DuckDBEngine, tmp_path: Path) -> None:
    bom = tmp_path / "bom.jsonl"
    bom.write_bytes(b"\xef\xbb\xbf" + b'{"e164":"1"}\n{"e164":"2"}\n')
    assert _count(engine, bom) == 2
    crlf = tmp_path / "crlf.jsonl"
    crlf.write_bytes(b'{"e164":"1"}\r\n{"e164":"2"}\r\n')
    assert _count(engine, crlf) == 2


def test_jsonl_with_non_object_line(engine: DuckDBEngine, tmp_path: Path) -> None:
    p = tmp_path / "mixed.jsonl"
    p.write_text('{"e164":"1"}\n[1,2,3]\n{"e164":"2"}\n', encoding="utf-8")
    assert _count(engine, p) == 2


def test_duplicate_keys_permissive(engine: DuckDBEngine, tmp_path: Path) -> None:
    p = tmp_path / "dup.jsonl"
    p.write_text('{"a":1,"a":2}\n', encoding="utf-8")
    rows = engine.query_json(str(p), "SELECT a FROM {source}").rows
    # DuckDB's permissive JSON reader keeps the first value
    assert rows == [[1]]


def test_deep_nesting_limit_is_reported(engine: DuckDBEngine, tmp_path: Path) -> None:
    deep = cur = {}
    for _ in range(150):
        nxt = {}
        cur["l"] = nxt
        cur = nxt
    cur["leaf"] = "bottom"
    p = tmp_path / "deep.jsonl"
    p.write_text(json.dumps({"e164": "deep", "tree": deep}) + "\n", encoding="utf-8")
    with pytest.raises(JsonParseError) as exc:
        _count(engine, p)
    assert "recursion depth" in str(exc.value).lower()


def test_malformed_json_array_fails_whole_file(engine: DuckDBEngine, tmp_path: Path) -> None:
    p = tmp_path / "bad.json"
    p.write_text('[{"e164":"1"}, {"e164": bad}, {"e164":"3"}]', encoding="utf-8")
    with pytest.raises(JsonParseError):
        _count(engine, p)


def test_top_level_scalar_unsupported(engine: DuckDBEngine, tmp_path: Path) -> None:
    p = tmp_path / "scalar.json"
    p.write_text("42", encoding="utf-8")
    with pytest.raises((JsonParseError, EngineError)):
        _count(engine, p)


def test_conflicting_types_become_json(engine: DuckDBEngine, tmp_path: Path) -> None:
    d = tmp_path / "conflict"
    d.mkdir()
    (d / "a.jsonl").write_text('{"e164":"2517","n":1}\n', encoding="utf-8")
    (d / "b.jsonl").write_text('{"e164":2517,"n":"x"}\n', encoding="utf-8")
    assert _count(engine, d) == 2
    cols = {c.name: c.type for c in engine.describe_json(str(d)).columns}
    assert cols["e164"] == "JSON"


def test_no_source_mutation(engine: DuckDBEngine, tmp_path: Path) -> None:
    p = tmp_path / "x.jsonl"
    original = '{"e164":"1"}\nBAD\n'
    p.write_text(original, encoding="utf-8")
    _count(engine, p)
    assert p.read_text(encoding="utf-8") == original
