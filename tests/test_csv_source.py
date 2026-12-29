"""First-class CSV/TSV source support alongside JSON/JSONL."""

from __future__ import annotations

import gzip
from pathlib import Path

from rakedb.config import ConverterConfig, JsonConfig
from rakedb.converter import convert_path
from rakedb.engine import DuckDBEngine

CSV = "e164,imsi,bundle,amount\n251711234567,636010123456789,DATA_10GB,100\n251722345678,636010987654321,VOICE_500,50\n"


def _csv(tmp_path: Path, name: str = "subs.csv", text: str = CSV) -> Path:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def test_csv_query_and_schema(engine: DuckDBEngine, tmp_path: Path) -> None:
    p = _csv(tmp_path)
    res = engine.query_json(str(p), "SELECT count(*) AS n, sum(amount) AS total FROM {source}")
    assert res.rows == [[2, 150]]
    sch = engine.describe_json(str(p))
    assert {c.name for c in sch.columns} == {"e164", "imsi", "bundle", "amount"}
    assert sch.row_count_estimate == 2


def test_csv_where_and_group(engine: DuckDBEngine, tmp_path: Path) -> None:
    p = _csv(tmp_path)
    rows = engine.query_json(str(p), "SELECT bundle, amount FROM {source} WHERE amount > 60 ORDER BY 1").rows
    assert rows == [["DATA_10GB", 100]]


def test_tsv(engine: DuckDBEngine, tmp_path: Path) -> None:
    p = tmp_path / "subs.tsv"
    p.write_text("e164\tamount\n2517\t5\n2518\t7\n", encoding="utf-8")
    assert engine.query_json(str(p), "SELECT sum(amount) FROM {source}").rows[0][0] == 12


def test_gzip_csv(engine: DuckDBEngine, tmp_path: Path) -> None:
    p = tmp_path / "subs.csv.gz"
    with gzip.open(p, "wt", encoding="utf-8") as fh:
        fh.write(CSV)
    assert engine.query_json(str(p), "SELECT count(*) FROM {source}").rows[0][0] == 2


def test_mixed_json_and_csv_directory(engine: DuckDBEngine, tmp_path: Path) -> None:
    _csv(tmp_path, "a.csv", "e164,bundle\n251700000001,A\n")
    (tmp_path / "b.jsonl").write_text('{"e164":"251700000002","bundle":"B"}\n', encoding="utf-8")
    assert engine.query_json(str(tmp_path), "SELECT count(*) FROM {source}").rows[0][0] == 2
    rows = engine.query_json(str(tmp_path), "SELECT e164, bundle FROM {source} ORDER BY e164").rows
    assert rows == [["251700000001", "A"], ["251700000002", "B"]]


def test_csv_per_file(engine: DuckDBEngine, tmp_path: Path) -> None:
    _csv(tmp_path, "a.csv")
    _csv(tmp_path, "b.csv", "e164,amount\n1,9\n")
    res = engine.query_per_file(str(tmp_path), "SELECT count(*) AS n FROM src")
    assert res.files_total == 2 and res.files_ok == 2
    assert sorted(r[1] for r in res.rows) == [1, 2]


def test_csv_convert_to_parquet(tmp_path: Path) -> None:
    p = _csv(tmp_path)
    out = tmp_path / "pq"
    res = convert_path(p, out, converter_config=ConverterConfig(partition_by_date=False), json_config=JsonConfig())
    assert res.rows_out == 2
    with DuckDBEngine() as eng:
        n = eng.query(f"SELECT count(*) FROM read_parquet('{out}/**/*.parquet')").rows[0][0]
    assert n == 2


def test_detect_source_format_decorated_names() -> None:
    from rakedb.sources.local import detect_source_format
    assert detect_source_format("export_2026-12-05_366.csv-batch_2") == "csv"
    assert detect_source_format("export_402.csv-batch_1.gz") == "csv"
    assert detect_source_format("x.jsonl.gz") == "jsonl"
    assert detect_source_format("x.json.gz.123.csv.gz") == "csv"
    assert detect_source_format("x.csv.json") == "json"
    assert detect_source_format("x.parquet") == "parquet"
    assert detect_source_format("notes.txt") is None


def test_decorated_csv_files_in_directory(engine: DuckDBEngine, tmp_path: Path) -> None:
    """Dump suffixes after .csv (``-batch_2``, ``.gz``) must still be read as CSV."""
    (tmp_path / "a.csv-batch_2").write_text("1,2\n3,4\n", encoding="utf-8")
    with gzip.open(tmp_path / "b.csv-batch_1.gz", "wt", encoding="utf-8") as fh:
        fh.write("5,6\n7,8\n")
    res = engine.query_json(str(tmp_path), "SELECT count(*) FROM {source}")
    assert res.rows[0][0] == 4
