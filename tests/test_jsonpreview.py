"""JSON Explorer preview: pick a file, parse, and bound what is sent to the browser."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from rakedb.engine.jsonio import JsonParseError
from rakedb.exceptions import SourceNotFoundError
from rakedb.jsonpreview import TRUNCATED_KEY, preview_payload


def test_preview_single_file(tmp_path: Path) -> None:
    p = tmp_path / "a.json"
    p.write_text(json.dumps({"a": 1, "b": [1, 2, {"c": "x"}]}), encoding="utf-8")
    data = preview_payload(str(p))
    assert data["format"] == "json" and data["document"]["b"][2]["c"] == "x"
    assert data["files"] == [str(p)] and data["nodes"] > 0


def test_preview_gzip(tmp_path: Path) -> None:
    p = tmp_path / "a.json.gz"
    with gzip.open(p, "wt", encoding="utf-8") as fh:
        json.dump({"x": [1, 2]}, fh)
    assert preview_payload(str(p))["document"]["x"] == [1, 2]


def test_preview_jsonl(tmp_path: Path) -> None:
    p = tmp_path / "rows.jsonl"
    p.write_text("\n".join(json.dumps({"n": i}) for i in range(5)), encoding="utf-8")
    data = preview_payload(str(p))
    assert data["format"] == "jsonl" and len(data["document"]) == 5


def test_preview_picks_file_from_directory(tmp_path: Path) -> None:
    (tmp_path / "a.json").write_text('{"a": 1}', encoding="utf-8")
    (tmp_path / "b.json").write_text('{"b": 2}', encoding="utf-8")
    data = preview_payload(str(tmp_path))
    assert len(data["files"]) == 2
    other = next(f for f in data["files"] if f != data["file"])
    assert preview_payload(str(tmp_path), file=other)["file"] == other


def test_preview_rejects_file_outside_source(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "a.json").write_text('{"a": 1}', encoding="utf-8")
    secret = tmp_path / "secret.json"
    secret.write_text('{"secret": true}', encoding="utf-8")
    with pytest.raises(SourceNotFoundError):
        preview_payload(str(source), file=str(secret))
    with pytest.raises(SourceNotFoundError):
        preview_payload(str(source), file=str(source / ".." / "secret.json"))


def test_preview_prunes_huge_documents(tmp_path: Path) -> None:
    p = tmp_path / "big.json"
    p.write_text(json.dumps([{"i": i, "s": "x" * 20} for i in range(2000)]), encoding="utf-8")
    data = preview_payload(str(p), max_nodes=50, max_children=10)
    assert data["nodes"] <= 50
    doc = data["document"]
    assert len(doc) == 11 and TRUNCATED_KEY in doc[-1]


def test_preview_truncated_read_keeps_first_value(tmp_path: Path) -> None:
    p = tmp_path / "mixed.json"
    p.write_text('{"a": 1}\n' + "x" * 100, encoding="utf-8")
    data = preview_payload(str(p), max_bytes=12)
    assert data["truncated_read"] and data["document"] == [{"a": 1}]
    assert "line 2" in data["note"]


def test_preview_text_file_is_not_json(tmp_path: Path) -> None:
    """A plain-text log starting with a number must not become the document 2026."""
    p = tmp_path / "service_2026-12-12.txt"
    p.write_text("2026-12-12 10:00:00|1001|DATA|10\n2026-12-12 10:01:00|1002|VOICE|2\n",
                 encoding="utf-8")
    with pytest.raises(JsonParseError, match="not JSON"):
        preview_payload(str(p))


def test_preview_jsonl_with_bad_line_keeps_good_prefix(tmp_path: Path) -> None:
    p = tmp_path / "rows.jsonl"
    p.write_text('{"n": 1}\n{"n": 2}\nnot json\n{"n": 4}\n', encoding="utf-8")
    data = preview_payload(str(p))
    assert data["format"] == "jsonl"
    assert data["document"] == [{"n": 1}, {"n": 2}]
    assert "line 3" in data["note"]


def test_preview_directory_prefers_json_over_csv(tmp_path: Path) -> None:
    (tmp_path / "a.csv").write_text("x,y\n1,2\n", encoding="utf-8")
    (tmp_path / "b.json").write_text('{"b": 2}', encoding="utf-8")
    assert preview_payload(str(tmp_path))["file"] == str(tmp_path / "b.json")


def test_preview_empty_file(tmp_path: Path) -> None:
    p = tmp_path / "empty.json"
    p.write_text("", encoding="utf-8")
    assert preview_payload(str(p))["empty"]


def test_preview_missing_source(tmp_path: Path) -> None:
    with pytest.raises(SourceNotFoundError):
        preview_payload(str(tmp_path / "nope"))


def test_preview_invalid_json(tmp_path: Path) -> None:
    p = tmp_path / "bad.json"
    p.write_text("{not json", encoding="utf-8")
    with pytest.raises(JsonParseError):
        preview_payload(str(p))


def test_preview_zstd_has_hint(tmp_path: Path) -> None:
    p = tmp_path / "a.json.zst"
    p.write_bytes(b"\x28\xb5\x2f\xfd")
    with pytest.raises(JsonParseError, match="zstd"):
        preview_payload(str(p))
