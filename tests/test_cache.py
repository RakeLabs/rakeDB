"""Local cache manager: LRU + age eviction, unchanged detection."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from rakedb.config import CacheConfig
from rakedb.exceptions import CacheError
from rakedb.sources.cache import CacheManager


def test_store_and_get(tmp_path: Path) -> None:
    cfg = CacheConfig(directory=str(tmp_path), max_size_bytes=10**9, max_age_days=30)
    cache = CacheManager(tmp_path, cfg)
    f = tmp_path / "x.jsonl"
    f.write_text("{}\n", encoding="utf-8")
    cache.store("key1", f, source_path="/remote/x.jsonl", source_size=3, source_mtime=1.0)
    assert cache.get("key1") is not None


def test_skip_unchanged(tmp_path: Path) -> None:
    cfg = CacheConfig(directory=str(tmp_path), skip_unchanged=True)
    cache = CacheManager(tmp_path, cfg)
    f = tmp_path / "x.jsonl"
    f.write_text("{}\n", encoding="utf-8")
    cache.store("k", f, source_path="/r", source_size=3, source_mtime=100.0)
    assert cache.is_unchanged("k", source_size=3, source_mtime=100.0) is True
    assert cache.is_unchanged("k", source_size=99, source_mtime=100.0) is False


def test_lru_eviction(tmp_path: Path) -> None:
    cfg = CacheConfig(directory=str(tmp_path), max_size_bytes=10, max_age_days=0)
    cache = CacheManager(tmp_path, cfg)
    a = tmp_path / "a"; a.write_bytes(b"x" * 8)
    b = tmp_path / "b"; b.write_bytes(b"x" * 8)
    cache.store("a", a, source_path="/a", source_size=8, source_mtime=1.0)
    time.sleep(0.01)
    cache.store("b", b, source_path="/b", source_size=8, source_mtime=1.0)
    # adding b evicts LRU 'a' to stay under 10 bytes
    assert cache.get("a") is None or cache.total_size() <= 10


def test_age_eviction(tmp_path: Path) -> None:
    cfg = CacheConfig(directory=str(tmp_path), max_age_days=1, max_size_bytes=0)
    cache = CacheManager(tmp_path, cfg)
    f = tmp_path / "x"; f.write_text("x", encoding="utf-8")
    cache.store("old", f, source_path="/x", source_size=1, source_mtime=1.0)
    # backdate
    cache._index["old"].last_accessed = time.time() - 10 * 86400
    cache._save_index()
    assert cache.evict() >= 1


def test_pinned_entries_are_never_evicted(tmp_path: Path) -> None:
    cfg = CacheConfig(directory=str(tmp_path), max_size_bytes=10, max_age_days=0)
    cache = CacheManager(tmp_path, cfg)
    a = tmp_path / "a"; a.write_bytes(b"x" * 8)
    b = tmp_path / "b"; b.write_bytes(b"x" * 8)
    cache.pin("a")
    cache.store("a", a, source_path="/a", source_size=8, source_mtime=1.0)
    cache.store("b", b, source_path="/b", source_size=8, source_mtime=1.0)
    # The lease protects 'a' even though it is the least-recently used entry.
    assert cache.get("a") is not None and a.exists()
    assert cache.is_pinned("a") and cache.pinned_keys() == {"a"}
    assert cache.get("b") is None
    cache.unpin("a")
    assert not cache.is_pinned("a")


def test_discard_deletes_file_and_index(tmp_path: Path) -> None:
    cfg = CacheConfig(directory=str(tmp_path))
    cache = CacheManager(tmp_path, cfg)
    f = tmp_path / "raw.csv"; f.write_text("a,b\n", encoding="utf-8")
    cache.store("k", f, source_path="/raw.csv", source_size=4, source_mtime=1.0)
    assert cache.discard("k") is True
    assert not f.exists()
    assert cache.peek("k") is None
    assert cache.discard("missing") is False


def test_ensure_free_space_refuses_when_reserve_would_be_crossed(tmp_path: Path) -> None:
    cfg = CacheConfig(directory=str(tmp_path), min_free_bytes=10**18)
    cache = CacheManager(tmp_path, cfg)
    with pytest.raises(CacheError, match="Not enough free disk space"):
        cache.ensure_free_space(1)
