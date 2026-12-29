"""Engine: querying nested structure, UNNEST, read-only, cancellation, streaming, export."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from rakedb.engine import DuckDBEngine, JsonMode
from rakedb.engine.engine import JsonRelationOptions
from rakedb.exceptions import (
    EngineError,
    QueryCancelledError,
    QueryTimeoutError,
    RakeDBError,
    ReadOnlyViolationError,
    SourceError,
    SourceNotFoundError,
)


def test_large_csv_groups_bind_explicit_schema(engine: DuckDBEngine, tmp_path: Path) -> None:
    """Hundreds of homogeneous CSV files must not re-sample every file."""
    paths: list[str] = []
    for variant in ("batch_1", "batch_2"):
        for i in range(34):
            path = tmp_path / f"export_{variant}_{i:03d}.csv-{variant}"
            path.write_text("1,alpha,2.5\n2,beta,3.5\n", encoding="utf-8")
            paths.append(str(path))

    sql = engine.json_relation_sql(
        paths, options=JsonRelationOptions(mode=JsonMode.PERMISSIVE)
    )
    assert sql.count("read_csv(") == 2
    assert "auto_detect=false" in sql
    assert "read_csv_auto" not in sql

    res = engine.query_json(str(tmp_path), "SELECT count(*) AS n, sum(column0) AS s FROM {source}")
    assert res.rows == [[136, 204]]


def test_parquet_source_is_read_as_parquet(engine: DuckDBEngine, tmp_path: Path) -> None:
    pq = tmp_path / "rows.parquet"
    engine.connection.execute(f"COPY (SELECT 1 AS a, 'x' AS b UNION ALL SELECT 2, 'y') TO '{pq}' (FORMAT PARQUET)")
    res = engine.query_json(str(pq), "SELECT count(*) AS n FROM {source} WHERE a > 0")
    assert res.rows[0][0] == 2


def test_query_single_file(engine: DuckDBEngine, sample_path: Path) -> None:
    res = engine.query_json(str(sample_path), "SELECT count(*) AS n FROM {source}")
    assert res.rows[0][0] == 3
    assert res.columns == ["n"]
    assert res.column_types and "BIGINT" in res.column_types[0].upper()


def test_unnest_subscriptions(engine: DuckDBEngine, sample_path: Path) -> None:
    res = engine.query_json(str(sample_path), """
        SELECT json_extract_string(s.subscription, '$.bdlRef') AS bdlRef,
               json_extract_string(s.subscription, '$.state') AS state
        FROM {source}, UNNEST(subscriptions) AS s(subscription) ORDER BY 1
    """)
    bdlrefs = sorted(r[0] for r in res.rows)
    assert "DATA_10GB" in bdlrefs and "VOICE_500" in bdlrefs
    states = {r[1] for r in res.rows}
    assert "ACTIVE" in states and "SUSPENDED" in states and "TERMINATED" in states


def test_nested_csi_and_buckets(engine: DuckDBEngine, sample_path: Path) -> None:
    res = engine.query_json(str(sample_path), """
        SELECT count(*) FROM {source}, UNNEST(subscriptions) s(subscription), UNNEST(s.subscription.csiList) c
    """)
    assert res.rows[0][0] >= 3
    res = engine.query_json(str(sample_path), """
        SELECT bal.balance.unit FROM {source}, UNNEST(subscriptions) s(subscription),
               UNNEST(s.subscription.bcktInsts) b(bckt), UNNEST(b.bckt.balances) bal(balance)
    """)
    units = {r[0] for r in res.rows}
    assert "BYTES" in units


def test_lifecycle_and_timers(engine: DuckDBEngine, sample_path: Path) -> None:
    res = engine.query_json(str(sample_path), """
        SELECT json_extract_string(s.subscription, '$.lifecycle.expiryTime'),
               json_extract_string(s.subscription, '$.lifecycle.renewalCount')
        FROM {source}, UNNEST(subscriptions) s(subscription)
        WHERE json_extract_string(s.subscription, '$.state') = 'ACTIVE'
    """)
    assert res.rows and any(r[0] for r in res.rows)
    res = engine.query_json(str(sample_path), """
        SELECT count(*) FROM {source}, UNNEST(subscriptions) s(subscription), UNNEST(s.subscription.lifecycle.timers) t
    """)
    assert res.rows[0][0] >= 1


def test_glob_multi_file(engine: DuckDBEngine, tmp_path: Path, sample_path: Path) -> None:
    d = tmp_path / "multi"
    d.mkdir()
    (d / "a.jsonl").write_text(sample_path.read_text(encoding="utf-8"), encoding="utf-8")
    (d / "b.jsonl").write_text(sample_path.read_text(encoding="utf-8"), encoding="utf-8")
    res = engine.query_json(str(d / "*.jsonl"), "SELECT count(*) FROM {source}")
    assert res.rows[0][0] == 6


def test_directory_source(engine: DuckDBEngine, tmp_path: Path, sample_path: Path) -> None:
    d = tmp_path / "dir"
    d.mkdir()
    (d / "x.jsonl").write_text(sample_path.read_text(encoding="utf-8"), encoding="utf-8")
    res = engine.query_json(str(d / "*.jsonl"), "SELECT count(*) FROM {source}")
    assert res.rows[0][0] == 3


def test_json_array_and_single_object(engine: DuckDBEngine, tmp_path: Path) -> None:
    sample = Path(__file__).parent / "fixtures" / "sample_records.jsonl"
    records = json.loads(sample.read_text(encoding="utf-8").splitlines()[0])
    # array
    arr = tmp_path / "arr.json"
    arr.write_text(json.dumps([records, records]), encoding="utf-8")
    assert engine.query_json(str(arr), "SELECT count(*) FROM {source}").rows[0][0] == 2
    # single object
    obj = tmp_path / "obj.json"
    obj.write_text(json.dumps(records), encoding="utf-8")
    assert engine.query_json(str(obj), "SELECT count(*) FROM {source}").rows[0][0] == 1


def test_heterogeneous_records(engine: DuckDBEngine, tmp_path: Path) -> None:
    p = tmp_path / "hetero.jsonl"
    p.write_text('{"a":1}\n{"a":2,"b":"x"}\n{"c":true}\n', encoding="utf-8")
    res = engine.query_json(str(p), "SELECT count(*) FROM {source}")
    assert res.rows[0][0] == 3


def test_source_not_found(engine: DuckDBEngine) -> None:
    with pytest.raises((SourceNotFoundError, EngineError)):
        engine.query_json("nope_missing_*.jsonl", "SELECT * FROM {source}")


def test_readonly_rejects_mutation(engine: DuckDBEngine, sample_path: Path) -> None:
    for sql in [
        "CREATE TABLE t(i int)",
        "INSERT INTO t VALUES (1)",
        "COPY (SELECT 1) TO 'x.csv'",
        "ATTACH ':memory:' AS x",
        "SELECT 1; DROP TABLE t",
        "DELETE FROM t",
    ]:
        with pytest.raises(ReadOnlyViolationError):
            engine.query(sql, read_only=True)


def test_streaming_batches(engine: DuckDBEngine, sample_path: Path) -> None:
    src = str(sample_path).replace("'", "''")
    total = 0
    for batch in engine.stream(f"SELECT e164 FROM read_json_auto('{src}', format='newline_delimited')", batch_size=1):
        total += len(batch.rows)
    assert total == 3


def test_explain(engine: DuckDBEngine, sample_path: Path) -> None:
    src = str(sample_path).replace("'", "''")
    plan = engine.explain(f"SELECT e164 FROM read_json_auto('{src}', format='newline_delimited')")
    assert "e164" in plan or "READ" in plan.upper()


def test_explain_rejects_non_readonly_sql(engine: DuckDBEngine) -> None:
    for sql in ("CREATE TABLE t(i int)", "COPY (SELECT 1) TO 'x.csv'", "SELECT 1; DROP TABLE t"):
        with pytest.raises(ReadOnlyViolationError):
            engine.explain(sql)
    with pytest.raises(ReadOnlyViolationError):
        engine.explain("CREATE TABLE t(i int)", analyze=True)


def test_resource_limits_escape_quotes_in_temp_directory(tmp_path: Path) -> None:
    from rakedb.config import EngineConfig
    tmp = tmp_path / "tmp'quoted"
    with DuckDBEngine(EngineConfig(memory_limit="1GB"), temp_directory=str(tmp)) as eng:
        assert eng.query("SELECT 1 AS n").rows == [[1]]
    assert tmp.is_dir()


def test_engine_does_not_autoload_duckdb_extensions(engine: DuckDBEngine) -> None:
    """DuckDB must not auto-install/load httpfs and fetch URLs behind our back."""
    with pytest.raises(EngineError):
        engine.query("SELECT * FROM read_json_auto('http://127.0.0.1:9/never.json')")


def test_export_csv_json_parquet_excel(engine: DuckDBEngine, tmp_path: Path, sample_path: Path) -> None:
    src = str(sample_path).replace("'", "''")
    sql = f"SELECT e164, imsi FROM read_json_auto('{src}', format='newline_delimited')"
    csv_out = tmp_path / "out.csv"
    assert engine.export(sql, csv_out, fmt="csv") == 3
    assert csv_out.read_text(encoding="utf-8").count("\n") >= 4
    json_out = tmp_path / "out.json"
    assert engine.export(sql, json_out, fmt="json") == 3
    assert json.loads(json_out.read_text(encoding="utf-8"))[0]["e164"] == "251711234567"
    pq = tmp_path / "out.parquet"
    assert engine.export(sql, pq, fmt="parquet") == 3
    assert pq.exists() and pq.stat().st_size > 0
    xlsx = tmp_path / "out.xlsx"
    assert engine.export(sql, xlsx, fmt="excel") == 3
    assert xlsx.exists() and xlsx.stat().st_size > 0
    # parquet round-trip
    assert engine.query(f"SELECT count(*) FROM read_parquet('{pq}')").rows[0][0] == 3


def test_permissive_jsonl_malformed(engine: DuckDBEngine, tmp_path: Path) -> None:
    p = tmp_path / "bad.jsonl"
    p.write_text('{"e164":"1"}\nNOT JSON\n{"e164":"2"}\n\n', encoding="utf-8")
    opts = JsonRelationOptions(mode=JsonMode.PERMISSIVE)
    res = engine.query_json(str(p), "SELECT count(*) FROM {source}", options=opts)
    assert res.rows[0][0] == 2  # malformed + blank skipped


def test_strict_jsonl_malformed_raises(engine: DuckDBEngine, tmp_path: Path) -> None:
    p = tmp_path / "bad.jsonl"
    p.write_text('{"e164":"1"}\nNOT JSON\n', encoding="utf-8")
    opts = JsonRelationOptions(mode=JsonMode.STRICT)
    with pytest.raises(RakeDBError):
        engine.query_json(str(p), "SELECT count(*) FROM {source}", options=opts)


def test_query_variables(engine: DuckDBEngine) -> None:
    res = engine.query("SELECT getvariable('name') AS n, getvariable('limit') + 1 AS l",
                       variables={"name": "prod", "limit": "41"})
    assert res.rows == [["prod", 42]]


def test_variables_cannot_inject_sql(engine: DuckDBEngine) -> None:
    evil = "x' OR 1=1; DROP TABLE t; --"
    res = engine.query("SELECT getvariable('v') AS v", variables={"v": evil})
    assert res.rows[0][0] == evil


def test_invalid_variable_name(engine: DuckDBEngine) -> None:
    with pytest.raises(EngineError):
        engine.query("SELECT 1", variables={"bad-name": "x"})


def test_query_per_file(engine: DuckDBEngine) -> None:
    fixtures = Path(__file__).parent / "fixtures"
    res = engine.query_per_file(str(fixtures), "SELECT count(*) AS n FROM src")
    assert res.columns == ["_rakedb_file", "n"]
    assert res.files_total == 4 and res.files_ok == 4 and res.files_failed == 0
    assert len(res.rows) == 4
    assert all(row[1] >= 1 for row in res.rows)


def test_query_per_file_isolates_errors(engine: DuckDBEngine, tmp_path: Path) -> None:
    (tmp_path / "good.jsonl").write_text(
        '{"e164":"1","subscriptions":[{"bdlRef":"A"}]}\n', encoding="utf-8")
    (tmp_path / "bad.jsonl").write_text('{"a":1}\n', encoding="utf-8")
    res = engine.query_per_file(str(tmp_path), "SELECT subscriptions[1].bdlRef AS b FROM src")
    assert res.files_total == 2 and res.files_ok == 1 and res.files_failed == 1
    assert len(res.rows) == 1 and res.rows[0][1] == "A"
    assert res.errors and res.errors[0]["file"].endswith("bad.jsonl")
    with pytest.raises(EngineError):
        engine.query_per_file(str(tmp_path), "SELECT subscriptions[1].bdlRef FROM src", stop_on_error=True)


def test_create_macros(engine: DuckDBEngine) -> None:
    names = engine.create_macros([
        {"name": "add2", "args": "x, y", "body": "x + y"},
        {"name": "triple", "args": "x", "body": "x * 3"},
    ])
    assert names == ["add2", "triple"]
    assert engine.query("SELECT add2(2, 3) AS a, triple(4) AS b").rows == [[5, 12]]
    # Redefining replaces the macro for the session.
    engine.create_macros([{"name": "add2", "args": "x, y", "body": "x * y"}])
    assert engine.query("SELECT add2(2, 3)").rows == [[6]]


def test_create_macros_rejects_invalid_input(engine: DuckDBEngine) -> None:
    for definition in (
        {"name": "bad name", "body": "1"},
        {"name": "f", "args": "x); DROP TABLE t", "body": "1"},
        {"name": "empty", "body": "   "},
        {"name": "inject", "body": "1) ; SELECT 2"},
    ):
        with pytest.raises(EngineError):
            engine.create_macros([definition])


def test_query_per_file_unions_columns_by_name(engine: DuckDBEngine, tmp_path: Path) -> None:
    """Heterogeneous files keep every row: missing fields become NULL, not errors."""
    (tmp_path / "a.jsonl").write_text('{"x": 1}\n', encoding="utf-8")
    (tmp_path / "b.jsonl").write_text('{"y": 2}\n', encoding="utf-8")
    res = engine.query_per_file(str(tmp_path), "SELECT * FROM src")
    assert res.columns == ["_rakedb_file", "x", "y"]
    assert res.files_ok == 2 and res.files_failed == 0
    assert {tuple(row[1:]) for row in res.rows} == {(1, None), (None, 2)}


def test_query_per_file_max_rows(engine: DuckDBEngine) -> None:
    fixtures = Path(__file__).parent / "fixtures"
    res = engine.query_per_file(str(fixtures), "SELECT * FROM src", max_rows=1)
    assert len(res.rows) == 1 and res.truncated


def test_query_per_file_accepts_lazy_files_and_cleans_up(engine: DuckDBEngine, tmp_path: Path) -> None:
    """Streaming callers hand over one file at a time and release it afterwards."""
    a = tmp_path / "a.jsonl"; a.write_text('{"n":1}\n', encoding="utf-8")
    b = tmp_path / "b.jsonl"; b.write_text('{"n":2}\n{"n":3}\n', encoding="utf-8")
    done: list[str] = []

    def files():
        yield str(a)
        yield str(b)

    res = engine.query_per_file(None, "SELECT count(*) AS n FROM src", files=files(), total_files=2,
                                on_file_done=done.append)
    assert res.files_total == 2 and res.files_ok == 2
    assert [row[1] for row in res.rows] == [1, 2]
    assert done == [str(a), str(b)]


def test_list_functions_and_settings(engine: DuckDBEngine) -> None:
    funcs = engine.list_functions()
    names = {f["name"] for f in funcs}
    assert {"list_transform", "rakedb_subscriptions", "json_extract"} <= names
    entry = next(f for f in funcs if f["name"] == "list_transform")
    assert entry["signatures"] and entry["type"]
    settings = engine.session_settings()
    assert settings and all({"name", "value"} <= set(s) for s in settings)
    info = engine.session_info()
    assert info["duckdb_version"].startswith("v") and info["functions"] == len(funcs)


def test_json_map_document_becomes_rows(engine: DuckDBEngine, tmp_path: Path) -> None:
    # A dump shaped {"D_1": {...}, ...} is a map, not hundreds of wide columns.
    records = {f"D_{i:04d}": {"deviceName": f"D_{i:04d}", "n": i} for i in range(200)}
    path = tmp_path / "devices.json"
    path.write_text(json.dumps(records), encoding="utf-8")
    engine.create_view("src", str(path))
    assert engine.query("SELECT count(*) FROM src").rows[0][0] == 200
    result = engine.query("SELECT * FROM src WHERE rakedb_key = 'D_0007'")
    assert "rakedb_key" in result.columns and "deviceName" in result.columns
    assert result.rows[0][result.columns.index("n")] == 7


def test_json_map_document_gzip(engine: DuckDBEngine, tmp_path: Path) -> None:
    import gzip
    records = {f"D_{i:04d}": {"n": i} for i in range(200)}
    path = tmp_path / "devices.json.gz"
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        json.dump(records, fh)
    engine.create_view("src", str(path))
    assert engine.query("SELECT count(*) FROM src").rows[0][0] == 200


def test_pretty_printed_json_map_is_not_mistaken_for_jsonl(
        engine: DuckDBEngine, tmp_path: Path) -> None:
    records = {f"D_{i:04d}": {"items": [{"k": i}, {"k": i + 1}]} for i in range(200)}
    path = tmp_path / "devices-pretty.json"
    path.write_text(json.dumps(records, indent=2), encoding="utf-8")
    engine.create_view("src", str(path))
    assert engine.query("SELECT count(*) FROM src").rows[0][0] == 200


def test_wide_config_object_stays_one_wide_row(engine: DuckDBEngine, tmp_path: Path) -> None:
    # 40 sections are a configuration record, not a 40-row id map.
    config = {f"section_{i}": {"value": i, "enabled": i % 2 == 0} for i in range(40)}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    engine.create_view("src", str(path))
    result = engine.query("SELECT * FROM src")
    assert len(result.rows) == 1 and len(result.columns) == 40


def test_small_json_object_stays_one_wide_row(engine: DuckDBEngine, tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"a": {"x": 1}, "b": {"x": 2}}), encoding="utf-8")
    engine.create_view("src", str(path))
    result = engine.query("SELECT * FROM src")
    assert result.columns == ["a", "b"] and len(result.rows) == 1


def test_json_map_streams_large_entries(engine: DuckDBEngine, tmp_path: Path) -> None:
    # One record larger than the 1 MB read chunk: the parser must span chunks.
    records = {f"K_{i:04d}": {"n": i} for i in range(200)}
    records["K_0007"]["blob"] = "x" * (2 * 1024 * 1024)
    path = tmp_path / "big-map.json"
    path.write_text(json.dumps(records), encoding="utf-8")
    engine.create_view("src", str(path))
    result = engine.query("SELECT rakedb_key, n, length(blob) FROM src WHERE rakedb_key = 'K_0007'")
    assert result.rows == [["K_0007", 7, 2 * 1024 * 1024]]
    assert engine.query("SELECT count(*) FROM src").rows[0][0] == 200


def test_json_map_group_of_files(engine: DuckDBEngine, tmp_path: Path) -> None:
    paths: list[str] = []
    for f in range(5):
        records = {f"F{f}_K_{i:04d}": {"file": f, "n": i} for i in range(200)}
        path = tmp_path / f"devices-{f}.json"
        path.write_text(json.dumps(records), encoding="utf-8")
        paths.append(str(path))
    engine.create_view("src", paths)
    assert engine.query("SELECT count(*) FROM src").rows[0][0] == 1000
    assert engine.query("SELECT count(DISTINCT file) FROM src").rows[0][0] == 5


def test_json_map_directory_unions_map_with_plain_records(
        engine: DuckDBEngine, tmp_path: Path) -> None:
    records = {f"K_{i:04d}": {"n": i, "extra": "m"} for i in range(130)}
    (tmp_path / "map.json").write_text(json.dumps(records), encoding="utf-8")
    (tmp_path / "rows.jsonl").write_text(
        "\n".join(json.dumps({"n": i, "other": i}) for i in range(5)), encoding="utf-8")
    engine.create_view("src", str(tmp_path))
    assert engine.query("SELECT count(*) FROM src").rows[0][0] == 135
    result = engine.query("SELECT rakedb_key, n, extra, other FROM src WHERE rakedb_key IS NULL")
    assert len(result.rows) == 5 and result.rows[0][3] is not None


def test_json_map_mixed_values_keep_rows_and_scalar_column(
        engine: DuckDBEngine, tmp_path: Path) -> None:
    records = {f"K_{i:04d}": {"n": i} for i in range(200)}
    records["SCALAR"] = 42
    path = tmp_path / "mixed-map.json"
    path.write_text(json.dumps(records), encoding="utf-8")
    engine.create_view("src", str(path))
    assert engine.query("SELECT count(*) FROM src").rows[0][0] == 201
    result = engine.query("SELECT n, rakedb_value FROM src WHERE rakedb_key = 'SCALAR'")
    assert result.columns == ["n", "rakedb_value"] and result.rows == [[None, 42]]


def test_json_map_keeps_fields_that_appear_late(engine: DuckDBEngine, tmp_path: Path) -> None:
    # DuckDB's sampling would drop a field that first appears after 20k rows.
    records = {f"K_{i:04d}": {"id": i, **({"late": i} if i >= 150 else {})}
               for i in range(200)}
    path = tmp_path / "late.json"
    path.write_text(json.dumps(records), encoding="utf-8")
    engine.create_view("src", str(path))
    result = engine.query("SELECT count(late) FROM src")
    assert result.rows == [[50]]


def test_json_map_dynamic_nested_keys_become_map_not_giant_struct(
        engine: DuckDBEngine, tmp_path: Path) -> None:
    import uuid
    records = {}
    for i in range(200):
        nested = {f"{uuid.UUID(int=i * 1000 + j)}": {"n": j} for j in range(40)}
        records[f"K_{i:04d}"] = {"id": i, "nested": nested}
    path = tmp_path / "nested.json"
    path.write_text(json.dumps(records), encoding="utf-8")
    engine.create_view("src", str(path))
    types = {r[0]: r[1] for r in engine.query("DESCRIBE SELECT * FROM src").rows}
    assert types["nested"].startswith("MAP(VARCHAR")
    result = engine.query("SELECT id, nested FROM src WHERE rakedb_key = 'K_0003'")
    assert result.rows[0][0] == 3 and isinstance(result.rows[0][1], dict)


def test_json_map_unicode_and_spaced_field_names(engine: DuckDBEngine, tmp_path: Path) -> None:
    records = {f"K_{i:04d}": {"full name": f"v{i}", "日本語": i} for i in range(200)}
    path = tmp_path / "unicode-map.json"
    path.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    engine.create_view("src", str(path))
    result = engine.query('SELECT "full name", "日本語" FROM src WHERE rakedb_key = \'K_0002\'')
    assert result.rows == [["v2", 2]]


def test_json_map_cache_is_reused_across_engines(
        engine: DuckDBEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    records = {f"K_{i:04d}": {"n": i} for i in range(200)}
    path = tmp_path / "cached.json"
    path.write_text(json.dumps(records), encoding="utf-8")
    engine.create_view("src", str(path))
    from rakedb.config import JsonConfig
    cfg = engine.config

    def fail(*args, **kwargs):  # pragma: no cover - only hit if cache misses
        raise AssertionError("map was flattened again instead of using the cache")

    monkeypatch.setattr("rakedb.engine.engine._iter_json_map", fail)
    with DuckDBEngine(cfg, JsonConfig(), temp_directory=str(tmp_path / "tmp")) as second:
        second.create_view("src", str(path))
        assert second.query("SELECT count(*) FROM src").rows[0][0] == 200


def test_json_map_over_budget_is_reported(engine: DuckDBEngine, tmp_path: Path) -> None:
    records = {f"K_{i:04d}": {"n": i} for i in range(200)}
    path = tmp_path / "map.json"
    path.write_text(json.dumps(records), encoding="utf-8")
    engine._json_map_bytes_left = 1
    with pytest.raises(SourceError, match="flattening budget"):
        engine.create_view("src", str(path))


def test_interrupt_before_query_is_not_lost(engine: DuckDBEngine) -> None:
    """A Stop that lands before SQL starts must still cancel, not be cleared."""
    engine.interrupt()
    with pytest.raises(QueryCancelledError):
        engine.query("SELECT 1 AS x")


def test_timeout_is_reported_as_timeout_not_cancel(engine: DuckDBEngine) -> None:
    with pytest.raises(QueryTimeoutError):
        engine.query("SELECT sum(i) FROM range(1000000000000) t(i)", timeout_seconds=0.1)


def test_query_per_file_honors_cancel_event(engine: DuckDBEngine, sample_path: Path) -> None:
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(QueryCancelledError):
        engine.query_per_file(str(sample_path), "SELECT * FROM src", cancel_event=cancel)


def test_per_file_quotes_unusual_column_names(engine: DuckDBEngine, tmp_path: Path) -> None:
    """Columns like ':@region' or 'a b' must be quoted, not sanitized, when
    the permissive reader drops all-null (malformed) rows."""
    path = tmp_path / "odd.jsonl"
    path.write_text('{"a b": 1, ":@computed_region": "x"}\nnot json\n', encoding="utf-8")
    result = engine.query_per_file(None, "SELECT count(*) AS n FROM src",
                                   files=[str(path)], total_files=1)
    assert result.errors == []
    assert result.files_ok == 1 and result.rows[0][-1] == 1
    engine.create_view("src", str(path))
    assert engine.query("SELECT count(*) FROM src").rows[0][0] == 1


def test_interrupt_while_query_runs(engine: DuckDBEngine) -> None:
    seen: list[BaseException] = []

    def work() -> None:
        try:
            engine.query("SELECT sum(i) FROM range(1000000000000) t(i)")
        except BaseException as exc:  # noqa: BLE001 - reported to the test below
            seen.append(exc)

    worker = threading.Thread(target=work)
    worker.start()
    time.sleep(0.3)
    engine.interrupt()
    worker.join(30)
    assert not worker.is_alive()
    assert seen and isinstance(seen[0], QueryCancelledError)
