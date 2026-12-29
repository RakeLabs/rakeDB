"""Rich output helpers + JSON/CSV rendering."""

from __future__ import annotations

import json
import sys as _sys
from collections.abc import Sequence
from typing import Any

from rich.console import Console
from rich.table import Table

for _stream in (_sys.stdout, _sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001, S110 - best-effort console reconfiguration
        pass

console = Console(legacy_windows=False, highlight=False)
err_console = Console(stderr=True, legacy_windows=False, highlight=False)


def _cell(v: Any) -> str:
    if v is None:
        return "[dim]NULL[/dim]"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (dict, list, tuple)):
        s = json.dumps(v, default=str, ensure_ascii=False)
        return s if len(s) <= 200 else s[:197] + "..."
    return str(v)


def render_table(columns: Sequence[str], rows: Sequence[Sequence], *, title: str | None = None,
                 max_col_width: int = 60) -> Table:
    table = Table(title=title, show_lines=False, header_style="bold cyan", expand=False)
    for c in columns:
        table.add_column(str(c), overflow="fold", max_width=max_col_width, no_wrap=False)
    for row in rows:
        table.add_row(*[_cell(v) for v in row])
    return table


def print_result(columns: Sequence[str], rows: Sequence[Sequence], *, title: str | None = None) -> None:
    console.print(render_table(columns, rows, title=title))


def render_table_str(columns: Sequence[str], rows: Sequence[Sequence], *, title: str | None = None) -> str:
    """Render a table to a string (does not print)."""
    import io

    from rich.console import Console as _C
    sink = io.StringIO()
    buf = _C(file=sink, record=True, width=200, force_terminal=False, color_system=None)
    buf.print(render_table(columns, rows, title=title))
    return buf.export_text()


def to_json(columns: Sequence[str], rows: Sequence[Sequence]) -> str:
    def conv(v: Any) -> Any:
        if v is None or isinstance(v, (bool, int, float, str)):
            return v
        if isinstance(v, (list, tuple)):
            return [conv(x) for x in v]
        if isinstance(v, dict):
            return {k: conv(x) for k, x in v.items()}
        return str(v)
    data = [{c: conv(v) for c, v in zip(columns, row, strict=False)} for row in rows]
    return json.dumps(data, indent=2, ensure_ascii=False, default=str)


def to_csv(columns: Sequence[str], rows: Sequence[Sequence]) -> str:
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(list(columns))
    for row in rows:
        w.writerow([_csv_cell(v) for v in row])
    return buf.getvalue()


def _csv_cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (dict, list, tuple)):
        return json.dumps(v, default=str, ensure_ascii=False)
    return str(v)


def error(message: str, *, hint: str | None = None) -> None:
    err_console.print(f"[bold red]Error:[/bold red] {message}")
    if hint:
        err_console.print(f"[yellow]Hint:[/yellow] {hint}")


def success(message: str) -> None:
    console.print(f"[bold green]{message}[/bold green]")


def info(message: str) -> None:
    console.print(message)

