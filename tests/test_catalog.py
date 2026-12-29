"""Catalog: files, schemas, partitions, conversion status."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from rakedb.catalog import Catalog, FileRecord, PartitionRecord


def test_catalog_files(tmp_path: Path) -> None:
    cat = Catalog(tmp_path / "catalog.db")
    cat.upsert_file(FileRecord(source="local", path="/d/x.jsonl", name="x.jsonl", size=10, mtime=1.0, format="jsonl", row_count=3))
    cat.upsert_file(FileRecord(source="local", path="/d/x.jsonl", name="x.jsonl", size=20, mtime=2.0, format="jsonl", row_count=4))
    files = cat.list_files(source="local")
    assert len(files) == 1 and files[0]["size"] == 20 and files[0]["row_count"] == 4
    cat.record_schema("/d/x.jsonl", {"columns": ["e164"]})
    assert cat.latest_schema("/d/x.jsonl") == {"columns": ["e164"]}
    cat.close()


def test_catalog_conversions_and_partitions(tmp_path: Path) -> None:
    cat = Catalog(tmp_path / "catalog.db")
    cid = cat.start_conversion("/d/x.jsonl", "/out", partitioned=True)
    cat.finish_conversion(cid, status="done", rows_in=10, rows_out=10)
    convs = cat.list_conversions(source_path="/d/x.jsonl", status="done")
    assert len(convs) == 1 and convs[0]["rows_out"] == 10
    cat.record_partition(PartitionRecord(parquet_path="/out/dt=2026-12-05/p.parquet", source_path="/d/x.jsonl",
                                         partition={"dt": "2026-12-05"}, row_count=10))
    parts = cat.list_partitions(source_path="/d/x.jsonl")
    assert parts and parts[0]["partition_json"] == '{"dt": "2026-12-05"}'
    cat.close()


def test_saved_sources_crud(tmp_path: Path) -> None:
    from rakedb.catalog import SavedSource
    cat = Catalog(tmp_path / "catalog.db")
    sid = cat.save_source(SavedSource(name="daily-local", kind="local", config={"path": "C:/dumps"}))
    assert sid > 0
    saved = cat.list_sources()
    assert len(saved) == 1 and saved[0].location == "C:/dumps"
    cat.touch_source(sid)
    assert cat.get_source(sid).last_used is not None
    # upsert by name
    sid2 = cat.save_source(SavedSource(name="daily-local", kind="http", config={"url": "https://h/x"}))
    assert sid2 == sid
    assert cat.get_source(sid).kind == "http"
    assert cat.delete_source(sid)
    assert cat.list_sources() == []
    cat.close()


def test_saved_queries_crud(tmp_path: Path) -> None:
    from rakedb.catalog import SavedQuery
    cat = Catalog(tmp_path / "catalog.db")
    qid = cat.save_query(SavedQuery(name="daily count", sql="SELECT count(*) FROM src",
                                    folder="ops", tags="daily, count"))
    assert qid > 0
    rows = cat.list_queries()
    assert len(rows) == 1 and rows[0].tag_list == ["daily", "count"]
    assert cat.query_folders() == ["ops"]
    # same name + folder updates in place
    assert cat.save_query(SavedQuery(name="daily count", sql="SELECT 1", folder="ops")) == qid
    assert cat.get_query(qid).sql == "SELECT 1"
    assert cat.list_queries(search="daily")[0].id == qid
    assert cat.list_queries(search="nope") == []
    assert cat.delete_query(qid)
    assert cat.list_queries() == []
    cat.close()


def test_catalog_uses_wal_and_busy_timeout(tmp_path: Path) -> None:
    """Concurrent web requests and the converter must not hit 'database is locked'."""
    cat = Catalog(tmp_path / "catalog.db")
    try:
        mode = cat._conn.execute("PRAGMA journal_mode").fetchone()[0]
        timeout = cat._conn.execute("PRAGMA busy_timeout").fetchone()[0]
    finally:
        cat.close()
    assert str(mode).lower() == "wal"
    assert int(timeout) >= 5000


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_catalog_db_is_owner_only(tmp_path: Path) -> None:
    cat = Catalog(tmp_path / "catalog.db")
    cat.close()
    assert (tmp_path / "catalog.db").stat().st_mode & 0o777 == 0o600

