"""DuckDB engine wrapper, schema inference, nested helpers, UNNEST macros."""

from __future__ import annotations

from .engine import DuckDBEngine, PerFileQueryResult, QueryResult, StreamBatch
from .jsonio import (
    JsonFormat,
    JsonlScanReport,
    JsonMode,
    MalformedRecord,
    scan_jsonl,
    sniff_format,
)
from .schema import FieldNode, SourceSchema, describe_source, nested_field_tree

__all__ = [
    "DuckDBEngine",
    "FieldNode",
    "JsonFormat",
    "JsonMode",
    "JsonlScanReport",
    "MalformedRecord",
    "PerFileQueryResult",
    "QueryResult",
    "SourceSchema",
    "StreamBatch",
    "describe_source",
    "nested_field_tree",
    "scan_jsonl",
    "sniff_format",
]

