"""Streaming PII-masked export to CSV, JSON and Excel.

Parquet is intentionally refused: masking is applied at render time, and writing a
masked Parquet file would require rewriting the schema/types. Callers should export
masked CSV/JSON/Excel, or query with masked columns, when PII masking is enabled.
"""

from __future__ import annotations

import csv
import datetime
import decimal
import json
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..exceptions import ExportError
from ..pii import PiiMasker

if TYPE_CHECKING:  # pragma: no cover
    from .engine import DuckDBEngine


def _masked_cell(value: Any) -> Any:
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, default=str, ensure_ascii=False)
    if isinstance(value, (datetime.date, datetime.datetime, datetime.time)):
        # Excel rejects timezone-aware datetimes; mirror the plain exporter's
        # ISO-8601 rendering so masked exports accept every DuckDB date/time type.
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", errors="replace")
    return value


def export_masked(
    engine: DuckDBEngine,
    sql: str,
    output_path: str | Path,
    fmt: str,
    masker: PiiMasker,
    *,
    csv_delimiter: str = ",",
    variables: Mapping[str, str] | None = None,
    batch_size: int = 2048,
) -> int:
    """Stream ``sql`` through ``masker`` and write CSV/JSON/Excel. Returns row count."""
    chosen = fmt.lower().lstrip(".")
    chosen = {"xlsx": "excel", "xls": "excel", "ndjson": "json", "jsonl": "json"}.get(chosen, chosen)
    if chosen == "parquet":
        raise ExportError(
            "PII masking is not supported for Parquet export. "
            "Export masked CSV/JSON/Excel, or query with masked columns and export that."
        )
    if chosen not in {"csv", "json", "excel"}:
        raise ExportError(f"Unsupported masked export format {fmt!r}; use csv, json or excel.")

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    count = 0

    if chosen == "excel":
        try:
            from openpyxl import Workbook
        except ImportError as exc:  # pragma: no cover
            raise ExportError("openpyxl is required for Excel export: pip install openpyxl") from exc
        wb = Workbook(write_only=True)
        ws = wb.create_sheet(title="results")
        header_written = False
        for batch in engine.stream(sql, batch_size=batch_size, variables=variables):
            if not header_written:
                ws.append(batch.columns)
                header_written = True
            for row in batch.rows:
                ws.append([_masked_cell(v) for v in masker.mask_row(batch.columns, list(row))])
                count += 1
        if not header_written:
            ws.append([])
        wb.save(str(out))
        try:
            wb.close()
        except (OSError, ValueError):  # pragma: no cover - best-effort cleanup
            pass
        return count

    if chosen == "csv":
        with out.open("w", encoding="utf-8", newline="") as fh:
            writer: Any = None
            for batch in engine.stream(sql, batch_size=batch_size, variables=variables):
                if writer is None:
                    writer = csv.writer(fh, delimiter=csv_delimiter)
                    writer.writerow(batch.columns)
                for row in batch.rows:
                    writer.writerow([_masked_cell(v) for v in masker.mask_row(batch.columns, list(row))])
                    count += 1
        return count

    with out.open("w", encoding="utf-8") as fh:
        fh.write("[")
        first = True
        for batch in engine.stream(sql, batch_size=batch_size, variables=variables):
            for row in batch.rows:
                masked = masker.mask_row(batch.columns, list(row))
                obj = {c: _masked_cell(v) for c, v in zip(batch.columns, masked, strict=False)}
                if not first:
                    fh.write(",")
                fh.write(json.dumps(obj, default=str, ensure_ascii=False))
                first = False
                count += 1
        fh.write("]")
    return count
