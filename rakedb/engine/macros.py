"""Reusable SQL macros: registers the engine-level nested/UNNEST macros."""

from __future__ import annotations

import duckdb

from .nested import UNNEST_MACROS_SQL


def register_engine_macros(conn: duckdb.DuckDBPyConnection) -> None:
    for sql in UNNEST_MACROS_SQL:
        conn.execute(sql)
