"""Parquet conversion + partitioned layout."""

from __future__ import annotations

from pathlib import Path

from rakedb.catalog import Catalog
from rakedb.config import ConverterConfig, JsonConfig
from rakedb.converter import convert_path, convert_paths
from rakedb.converter.scheduler import ConversionScheduler
from rakedb.engine import DuckDBEngine

FIXTURES = Path(__file__).parent / "fixtures"


def test_convert_single_to_partitioned_parquet(tmp_path: Path) -> None:
    out = tmp_path / "parquet"
    cfg = ConverterConfig(partition_by_date=True, date_source="filename", compression="zstd")
    res = convert_path(FIXTURES / "day1" / "records.jsonl", out, converter_config=cfg, json_config=JsonConfig(mode="permissive"))
    assert res.rows_in == 3 and res.rows_out == 3
    parquets = list(out.rglob("*.parquet"))
    assert parquets
    # Hive-style partition dir
    assert any("dt=" in str(p.parent) for p in parquets)
    # query back
    with DuckDBEngine() as eng:
        n = eng.query(f"SELECT count(*) FROM read_parquet('{out}/**/*.parquet', hive_partitioning=true)").rows[0][0]
    assert n == 3


def test_convert_faster_repeated_query_parquet_roundtrip(tmp_path: Path) -> None:
    out = tmp_path / "pq"
    convert_path(FIXTURES / "sample_records.jsonl", out, converter_config=ConverterConfig(partition_by_date=True))
    with DuckDBEngine() as eng:
        rows = eng.query(f"SELECT count(*) FROM read_parquet('{out}/**/*.parquet', hive_partitioning=true) WHERE subscriptions[1].state = 'ACTIVE'").rows
    assert rows and rows[0][0] >= 1


def test_convert_with_catalog(tmp_path: Path) -> None:
    out = tmp_path / "pq"
    cat = Catalog(tmp_path / "catalog.db")
    convert_path(FIXTURES / "sample_records.jsonl", out, converter_config=ConverterConfig(), catalog=cat)
    convs = cat.list_conversions(status="done")
    assert convs and convs[0]["rows_out"] == 3
    assert cat.list_partitions()
    cat.close()


def test_convert_multiple_files(tmp_path: Path) -> None:
    out = tmp_path / "pq"
    sources = [FIXTURES / "day1" / "records.jsonl", FIXTURES / "day2" / "records.jsonl"]
    results = convert_paths(sources, out, converter_config=ConverterConfig(), max_concurrent_files=2)
    assert len(results) == 2
    assert sum(r.rows_out for r in results) == 6


def test_convert_quotes_unusual_column_names(tmp_path: Path) -> None:
    """Columns like ':@region' or 'a b' must be quoted when dropping malformed rows."""
    src = tmp_path / "odd.jsonl"
    src.write_text('{"a b": 1, ":@computed_region": "x"}\nnot json\n', encoding="utf-8")
    out = tmp_path / "pq"
    res = convert_path(src, out, json_config=JsonConfig(mode="permissive"))
    assert res.rows_out == 1
    assert list(out.rglob("*.parquet"))


def test_scheduler_retries_failed_file(tmp_path: Path, monkeypatch) -> None:
    inp = tmp_path / "in"
    inp.mkdir()
    (inp / "dump.jsonl").write_text('{"e164":"1"}\n', encoding="utf-8")
    sched = ConversionScheduler(input_directories=[str(inp)], output_directory=str(tmp_path / "out"),
                                interval_seconds=3600)
    calls: list[str] = []
    real = convert_path

    def flaky(src, out, **kwargs):
        calls.append(str(src))
        if len(calls) == 1:
            raise RuntimeError("transient failure")
        return real(src, out, **kwargs)

    monkeypatch.setattr("rakedb.converter.scheduler.convert_path", flaky)
    assert sched.run_once() == []          # failure is not marked as seen
    assert len(sched.run_once()) == 1      # retried and converted
    assert sched.run_once() == []          # now considered done
    assert len(calls) == 2
