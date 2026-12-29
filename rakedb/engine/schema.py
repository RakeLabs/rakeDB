"""Automatic schema discovery and nested field exploration."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import duckdb


@dataclass
class FieldNode:
    """A node in the nested-field tree.

    ``path`` uses DuckDB-ish notation, e.g. ``subscriptions[].bcktInsts[].balances[].unit``.
    """
    name: str
    path: str
    kind: str  # object | array | scalar | null
    scalar_type: str | None = None
    nullable: bool = True
    children: list[FieldNode] = field(default_factory=list)
    seen_count: int = 0

    @property
    def sql_expr(self) -> str:
        """Valid DuckDB expression for this field path (see ``nested.path_to_sql``)."""
        from .nested import path_to_sql
        return path_to_sql(self.path)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "path": self.path,
            "sql_expr": self.sql_expr,
            "kind": self.kind,
            "scalar_type": self.scalar_type,
            "nullable": self.nullable,
            "seen_count": self.seen_count,
            "children": [c.to_dict() for c in self.children],
        }


@dataclass
class ColumnInfo:
    name: str
    type: str
    nullable: bool = True


@dataclass
class SourceSchema:
    """Result of schema discovery for a source."""
    source: str
    columns: list[ColumnInfo]
    nested_fields: list[FieldNode]
    row_count_estimate: int | None = None
    sample_rows: list[dict[str, Any]] = field(default_factory=list)

    def flat_field_paths(self) -> list[str]:
        out: list[str] = []

        def walk(node: FieldNode) -> None:
            out.append(node.path)
            for c in node.children:
                walk(c)

        for n in self.nested_fields:
            walk(n)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "row_count_estimate": self.row_count_estimate,
            "columns": [c.__dict__ for c in self.columns],
            "nested_fields": [n.to_dict() for n in self.nested_fields],
            "sample_rows": self.sample_rows,
        }


def _scalar_type_name(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    return "unknown"


def _merge_node(existing: FieldNode, value: Any, path: str) -> None:
    existing.seen_count += 1
    _merge_value(existing, value, path)


def _merge_value(node: FieldNode, value: Any, path: str) -> None:
    if value is None:
        node.nullable = True
        return
    if isinstance(value, dict):
        node.kind = "object"
        node.scalar_type = None
        existing = {c.name: c for c in node.children}
        for key, child in value.items():
            child_path = f"{path}.{key}"
            if key in existing:
                _merge_node(existing[key], child, child_path)
            else:
                child_node = FieldNode(name=key, path=child_path, kind="scalar", seen_count=0)
                node.children.append(child_node)
                _merge_node(child_node, child, child_path)
        return
    if isinstance(value, list):
        node.kind = "array"
        node.scalar_type = None
        elem_path = f"{path}[]"
        elem = next((c for c in node.children if c.name == "[]"), None)
        if elem is None:
            elem = FieldNode(name="[]", path=elem_path, kind="scalar", seen_count=0)
            node.children.append(elem)
        for item in value:
            _merge_node(elem, item, elem_path)
        if not value:
            node.nullable = True
        return
    # scalar
    node.kind = "scalar"
    t = _scalar_type_name(value)
    node.scalar_type = t if node.scalar_type in (None, t) else "mixed"


def nested_field_tree(sample_rows: list[dict[str, Any]]) -> list[FieldNode]:
    """Build a merged nested-field tree across heterogeneous sample rows."""
    roots: dict[str, FieldNode] = {}
    for row in sample_rows:
        if not isinstance(row, dict):
            continue
        for key, value in row.items():
            node = roots.get(key)
            if node is None:
                node = FieldNode(name=key, path=key, kind="scalar", seen_count=0)
                roots[key] = node
            _merge_node(node, value, key)
    return list(roots.values())


def _columns_from_description(description: list[tuple]) -> list[ColumnInfo]:
    cols: list[ColumnInfo] = []
    for d in description:
        cols.append(ColumnInfo(name=d[0], type=str(d[1]), nullable=True))
    return cols


def describe_source(conn: duckdb.DuckDBPyConnection, relation_sql: str, *, source: str,
                    sample_limit: int = 50, row_count_sql: str | None = None) -> SourceSchema:
    """Discover columns, nested structure, and capture a bounded sample. Streaming."""
    # Columns
    cur = conn.execute(f"DESCRIBE SELECT * FROM {relation_sql}")
    columns = _columns_from_description(cur.fetchall())
    # Sample (bounded; never full materialization)
    sample_cur = conn.execute(f"SELECT * FROM {relation_sql} LIMIT {int(sample_limit)}")
    sample_cols = [d[0] for d in sample_cur.description]
    sample_rows = [dict(zip(sample_cols, row, strict=False)) for row in sample_cur.fetchall()]
    # nested tree
    nested = nested_field_tree(_jsonable(sample_rows))
    # row count estimate (cheap COUNT(*))
    estimate: int | None = None
    try:
        estimate = conn.execute(f"SELECT COUNT(*) FROM {relation_sql}").fetchone()[0]  # type: ignore[index]
    except duckdb.Error:
        estimate = None
    return SourceSchema(source=source, columns=columns, nested_fields=nested,
                        row_count_estimate=estimate, sample_rows=_jsonable(sample_rows))


def _jsonable(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert DuckDB-native values to JSON-serializable forms for display/serialization."""
    import datetime
    import decimal

    def conv(v: Any) -> Any:
        if v is None or isinstance(v, (bool, int, str)):
            return v
        if isinstance(v, float):
            return v
        if isinstance(v, decimal.Decimal):
            return float(v)
        if isinstance(v, (datetime.date, datetime.datetime, datetime.time)):
            return v.isoformat()
        if isinstance(v, (list, tuple)):
            return [conv(x) for x in v]
        if isinstance(v, dict):
            return {k: conv(x) for k, x in v.items()}
        if isinstance(v, (bytes, bytearray)):
            return v.decode("utf-8", errors="replace")
        return str(v)

    return [{k: conv(v) for k, v in row.items()} for row in rows]
