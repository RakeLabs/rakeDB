"""Server-side pagination wrapper."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class PageRequest:
    page: int = 1
    page_size: int = 100

    @property
    def offset(self) -> int:
        return max(0, (self.page - 1) * self.page_size)


@dataclass
class Page:
    rows: list[list]
    columns: list[str]
    page: int
    page_size: int
    total_rows: int

    @property
    def total_pages(self) -> int:
        if self.page_size <= 0:
            return 0
        return (self.total_rows + self.page_size - 1) // self.page_size

    @property
    def has_next(self) -> bool:
        return self.page < self.total_pages

    @property
    def has_prev(self) -> bool:
        return self.page > 1


def wrap_query_for_page(user_sql: str, req: PageRequest) -> tuple[str, list[int]]:
    """Wrap arbitrary read-only SQL for server-side pagination. Returns (sql, params).

    ``LIMIT``/``OFFSET`` are only meaningful on an ordered result. Without an
    ``ORDER BY`` in ``user_sql``, rows may move between pages (DuckDB may also
    parallelise the scan). Callers should add a deterministic ``ORDER BY`` when
    they page through results.
    """
    inner = user_sql.strip().rstrip(";")
    sql = f"SELECT * FROM ({inner}) AS _rakedb_page LIMIT ? OFFSET ?"
    return sql, [req.page_size, req.offset]


def wrap_count(user_sql: str) -> str:
    inner = user_sql.strip().rstrip(";")
    return f"SELECT COUNT(*) FROM ({inner}) AS _rakedb_count"
