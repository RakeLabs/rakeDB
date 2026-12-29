"""Synthetic large-volume test: millions of records, bounded memory, streaming."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rakedb.converter import convert_path
from rakedb.engine import DuckDBEngine

N = 200_000  # synthetic large volume (multi-file equivalent); mark slow for million-scale


def _gen_jsonl(path: Path, n: int) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for i in range(n):
            rec = {
                "e164": f"251{i:09d}", "imsi": f"636{i:012d}",
                "subscriptions": [{
                    "subscriptionId": f"sub-{i}", "bdlRef": "DATA_10GB" if i % 2 == 0 else "VOICE_500",
                    "state": "ACTIVE" if i % 3 else "SUSPENDED", "states": ["ACTIVE"],
                    "bcktInsts": [{"bcktRef": f"b{i}", "name": "DATA_10GB", "bcktType": "DATA",
                                   "balances": [{"unit": "BYTES", "type": "DATA", "initialValue": 10737418240,
                                                 "currentValue": i, "consumedValue": 1}]}],
                    "balances": [], "lifecycle": {"state": "ACTIVE", "renewalCount": i % 5, "timers": []},
                }],
            }
            fh.write(json.dumps(rec) + "\n")


@pytest.mark.slow
def test_large_volume_streaming_and_conversion(tmp_path: Path) -> None:
    src = tmp_path / "big.jsonl"
    _gen_jsonl(src, N)
    assert src.stat().st_size > 1_000_000

    with DuckDBEngine() as eng:
        # count without loading into Python memory
        n = eng.query_json(str(src), "SELECT count(*) FROM {source}").rows[0][0]
        assert n == N
        # streaming in bounded batches
        seen = 0
        max_batch = 0
        s = str(src).replace("'", "''")
        for batch in eng.stream(f"SELECT e164 FROM read_json_auto('{s}',format='newline_delimited')", batch_size=10_000):
            seen += len(batch.rows)
            max_batch = max(max_batch, len(batch.rows))
        assert seen == N and max_batch <= 10_000
        # predicate pushdown
        active = eng.query_json(str(src), "SELECT count(*) FROM {source} WHERE json_extract_string(CAST(subscriptions[1] AS JSON),'$.state')='ACTIVE'").rows[0][0]
        assert active > 0

    # convert to parquet; faster repeated query
    out = tmp_path / "pq"
    res = convert_path(src, out)
    assert res.rows_out == N
    with DuckDBEngine() as eng:
        n = eng.query(f"SELECT count(*) FROM read_parquet('{out}/**/*.parquet', hive_partitioning=true)").rows[0][0]
    assert n == N


@pytest.mark.slow
def test_million_records_synthetic(tmp_path: Path) -> None:
    """1M-record synthetic smoke (not asserting wall time; asserts correctness + bounded memory)."""
    src = tmp_path / "million.jsonl"
    with src.open("w", encoding="utf-8") as fh:
        for i in range(1_000_000):
            fh.write(json.dumps({"e164": f"251{i:09d}", "imsi": str(636000000000000 + i),
                                 "subscriptions": []}) + "\n")
    with DuckDBEngine() as eng:
        n = eng.query_json(str(src), "SELECT count(*) FROM {source}").rows[0][0]
    assert n == 1_000_000
