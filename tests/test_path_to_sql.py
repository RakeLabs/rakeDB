"""Display path -> valid DuckDB SQL expression."""

from __future__ import annotations

from pathlib import Path

from rakedb.engine import DuckDBEngine
from rakedb.engine.nested import path_to_sql

FIXTURES = Path(__file__).parent / "fixtures"


def test_top_level_scalar() -> None:
    assert path_to_sql("e164") == "e164"
    assert path_to_sql("subscriberInfo.firstName") == "subscriberInfo.firstName"


def test_single_array() -> None:
    assert path_to_sql("subscriptions[].bdlRef") == "list_transform(subscriptions, lambda e1: e1.bdlRef)"


def test_nested_arrays() -> None:
    expr = path_to_sql("subscriptions[].csiList[].bcktInsts[].balances[].unit")
    assert expr == (
        "list_transform(subscriptions, lambda e1: "
        "list_transform(e1.csiList, lambda e2: "
        "list_transform(e2.bcktInsts, lambda e3: "
        "list_transform(e3.balances, lambda e4: e4.unit))))"
    )


def test_array_then_struct_field() -> None:
    expr = path_to_sql("subscriptions[].lifecycle.timers[].fireTime")
    assert expr == "list_transform(subscriptions, lambda e1: list_transform(e1.lifecycle.timers, lambda e2: e2.fireTime))"


def test_element_node_is_not_sql() -> None:
    # element marker alone is not a usable expression
    assert path_to_sql("[]") == "[]"


def test_expression_executes(engine: DuckDBEngine) -> None:
    src = str(FIXTURES / "sample_records.jsonl")
    expr = path_to_sql("subscriptions[].bdlRef")
    result = engine.query_json(src, f"SELECT {expr} AS refs FROM {{source}} ORDER BY e164 LIMIT 1")
    assert result.rows

