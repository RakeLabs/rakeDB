"""Export results to CSV, JSON, Parquet, Excel. Streaming; read-only source query."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import duckdb

from ..exceptions import ExportError

if TYPE_CHECKING:
    from .engine import DuckDBEngine

CSV = "csv"
JSON = "json"
PARQUET = "parquet"
EXCEL = "excel"
SUPPORTED = {CSV, JSON, PARQUET, EXCEL}
ALIASES = {"xlsx": EXCEL, "xls": EXCEL, "ndjson": JSON, "jsonl": JSON}


def normalize_format(fmt: str) -> str:
    f = fmt.lower().lstrip(".")
    f = ALIASES.get(f, f)
    if f not in SUPPORTED:
        raise ExportError(f"Unsupported export format {fmt!r}; supported: {sorted(SUPPORTED)} (xlsx alias for excel)")
    return f


def export_query(engine: DuckDBEngine, sql: str, output_path: str | Path, *, fmt: str,
                 params: Sequence | None = None, csv_header: bool = True, csv_delimiter: str = ",",
                 json_array: bool = True, compression: str = "zstd", row_group_size: int = 122_880,
                 excel_sheet: str = "results", read_only: bool | None = None,
                 variables: Mapping[str, str] | None = None) -> int:
    fmt = normalize_format(fmt)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    ro = engine.read_only if read_only is None else read_only
    if ro:
        engine._reject_non_readonly(sql)
    inner = sql.strip().rstrip(";")

    if fmt == EXCEL:
        return _export_excel(engine, inner, out, params=params, sheet=excel_sheet, read_only=ro,
                             variables=variables)

    target = str(out).replace("'", "''")
    if fmt == CSV:
        options = f"(FORMAT CSV, HEADER {'true' if csv_header else 'false'}, DELIMITER {_sql_str(csv_delimiter)})"
    elif fmt == JSON:
        options = f"(FORMAT JSON, ARRAY {'true' if json_array else 'false'})"
    else:  # parquet
        options = f"(FORMAT PARQUET, COMPRESSION {_sql_str(compression)}, ROW_GROUP_SIZE {int(row_group_size)})"

    copy_sql = f"COPY ({inner}) TO '{target}' {options}"
    try:
        with engine._lock:
            engine.apply_variables(variables)
            result = engine.connection.execute(copy_sql, list(params) if params else None)
            # DuckDB COPY returns count
            row = result.fetchone()
            count = int(row[0]) if row and row[0] is not None else _count_rows(engine, inner, params)
    except duckdb.Error as exc:
        raise ExportError(f"Export to {fmt} failed: {exc}") from exc
    return count


def _count_rows(engine: DuckDBEngine, inner: str, params: Sequence | None) -> int:
    try:
        r = engine.query(f"SELECT COUNT(*) FROM ({inner}) _c", params=params, max_rows=1, read_only=True)
        return int(r.rows[0][0]) if r.rows else 0
    except Exception:  # noqa: BLE001 - count is advisory only
        return 0


def _sql_str(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _export_excel(engine: DuckDBEngine, inner: str, out: Path, *, params: Sequence | None,
                  sheet: str, read_only: bool, variables: Mapping[str, str] | None = None,
                  batch_size: int = 2048) -> int:
    """Stream to a memory-efficient write-only Excel workbook. Never materializes all rows."""
    try:
        from openpyxl import Workbook
    except ImportError as exc:  # pragma: no cover
        raise ExportError("openpyxl is required for Excel export: pip install openpyxl") from exc

    wb = Workbook(write_only=True)
    ws = wb.create_sheet(title=sheet[:31] or "results")
    count = 0
    header_written = False
    try:
        for batch in engine.stream(inner, params=params, batch_size=batch_size, read_only=read_only,
                                   variables=variables):
            if not header_written:
                ws.append(batch.columns)
                header_written = True
            for row in batch.rows:
                ws.append([_excel_cell(v) for v in row])
                count += 1
        if not header_written:
            ws.append([])
        wb.save(str(out))
    except duckdb.Error as exc:
        raise ExportError(f"Excel export failed: {exc}") from exc
    finally:
        try:
            wb.close()  # type: ignore[attr-defined]
        except (OSError, ValueError):  # pragma: no cover
            pass
    return count


def _excel_cell(v):
    import datetime
    import decimal
    if v is None:
        return None
    if isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (datetime.date, datetime.datetime, datetime.time)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return v.decode("utf-8", errors="replace")
    if isinstance(v, (list, tuple, dict)):
        import json
        return json.dumps(v, default=str, ensure_ascii=False)
    return str(v)
