"""Local source discovery and listing options (pattern/date/recursive)."""

from __future__ import annotations

from pathlib import Path

from rakedb.sources.local import build_local_source, discover_source_files, split_local_options


def test_split_and_build_local_options() -> None:
    assert split_local_options(r"C:\dumps?pattern=*.json") == (r"C:\dumps", {"pattern": "*.json"})
    # A '?' that is a glob wildcard, not an option separator, stays in the path.
    assert split_local_options(r"C:\dumps\file?.json") == (r"C:\dumps\file?.json", {})
    built = build_local_source(r"C:\dumps", pattern="*.json", date="2026-12-05")
    assert split_local_options(built) == (r"C:\dumps", {"pattern": "*.json", "date": "2026-12-05"})


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    nested = root / "nested"
    nested.mkdir(parents=True)
    (root / "a.json").write_text('{"n": 1}\n', encoding="utf-8")
    (root / "b.jsonl").write_text('{"n": 2}\n', encoding="utf-8")
    (nested / "c.json").write_text('{"n": 3}\n', encoding="utf-8")
    return root


def test_discover_exact_pattern_resolves_direct_file(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    (root / "nested" / "a.json").write_text('{"n": 9}\n', encoding="utf-8")
    # Exact filename at the given folder wins instead of walking the whole tree.
    assert discover_source_files(str(root), pattern="a.json") == [root / "a.json"]


def test_discover_nested_exact_pattern_when_no_direct_file(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    assert discover_source_files(str(root), pattern="c.json") == [root / "nested" / "c.json"]


def test_discover_wildcard_pattern_across_dirs(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    assert discover_source_files(str(root), pattern="*.json") == [
        root / "a.json", root / "nested" / "c.json"]


def test_discover_options_in_source(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    assert discover_source_files(f"{root}?pattern=*.jsonl") == [root / "b.jsonl"]
    assert discover_source_files(f"{root}?recursive=false") == [root / "a.json", root / "b.jsonl"]
