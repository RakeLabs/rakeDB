"""Schema discovery + nested field exploration."""

from __future__ import annotations

from pathlib import Path

from rakedb.engine import DuckDBEngine
from rakedb.engine.schema import nested_field_tree

FIXTURES = Path(__file__).parent / "fixtures"


def test_describe_source(engine: DuckDBEngine) -> None:
    src = str(FIXTURES / "sample_records.jsonl")
    sch = engine.describe_json(src, sample_limit=10)
    names = {c.name for c in sch.columns}
    assert {"e164", "imsi", "subscriptions"} <= names
    assert sch.row_count_estimate == 3
    paths = set(sch.flat_field_paths())
    assert "subscriptions[].bdlRef" in paths
    assert "subscriptions[].csiList[].csiRef" in paths
    assert "subscriptions[].bcktInsts[].balances[].unit" in paths
    assert "subscriptions[].lifecycle.expiryTime" in paths
    assert "subscriptions[].lifecycle.timers[].timerType" in paths
    assert "subscriptions[].states[]" in paths


def test_nested_field_tree_merges_heterogeneous() -> None:
    rows = [
        {"e164": "1", "subscriptions": [{"bdlRef": "A", "states": ["ACTIVE"]}]},
        {"e164": "2", "subscriptions": [{"bdlRef": "B", "csiList": [{"x": 1}]}], "extra": 3},
    ]
    tree = {n.name: n for n in nested_field_tree(rows)}
    assert "e164" in tree and "subscriptions" in tree and "extra" in tree
    subs = tree["subscriptions"]
    sub_child_names = {c.name for c in next(c for c in subs.children if c.name == "[]").children}
    assert {"bdlRef", "states", "csiList"} <= sub_child_names
