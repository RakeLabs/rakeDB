"""Remote-query planning helpers.

A remote source is deliberately *not* downloaded when the user opens it. The
web app keeps the ``sftp://`` / ``http(s)://`` URI as the source and decides how
to execute the query only when the user runs it:

* ``stream`` - a plain scan/filter can be evaluated once per file, so only one
  bounded window of raw files is on disk at a time. Safe because there is no
  global sort/group/aggregate/join to reconcile across files.
* ``stage`` - anything else (aggregates, ``GROUP BY``, ``ORDER BY``, joins,
  CTEs, window functions) is staged to compact Parquet, which preserves full
  SQL semantics while keeping raw disk bounded.

The classifier is intentionally conservative: when in doubt it chooses
``stage``. A false negative only costs a staging pass; a false positive would
change query results.
"""

from __future__ import annotations

import re

REMOTE_SCHEMES = ("sftp://", "http://", "https://")

# Functions whose value cannot simply be concatenated across independent files.
_AGGREGATES = (
    "count", "sum", "avg", "min", "max", "median", "stddev", "stddev_pop",
    "stddev_samp", "variance", "var_pop", "var_samp", "quantile", "quantile_cont",
    "quantile_disc", "list", "array_agg", "string_agg", "group_concat", "bool_and",
    "bool_or", "first", "last", "any_value", "arg_min", "arg_max", "histogram",
    "mode", "product", "approx_count_distinct", "approx_quantile", "corr", "covar_pop",
    "covar_samp", "entropy", "kurtosis", "skewness",
)

_GLOBAL_CLAUSES = (
    "group by", "order by", "having", "distinct", "union", "intersect", "except",
    "join", "over (", "over(",
)

# A trailing LIMIT/OFFSET on an otherwise per-file query can be applied after the
# per-file results are concatenated, so previews do not have to stage everything.
_LIMIT_RE = re.compile(
    r"(?is)^(?P<body>.*?)\s+limit\s+(?P<limit>\d+)(?:\s+offset\s+(?P<offset>\d+))?\s*;?\s*$"
)

# Keep streamed web results bounded; the query is a preview/scan, not an export.
STREAM_ROW_CAP = 100_000


def is_remote_source(source: str) -> bool:
    return source.strip().lower().startswith(REMOTE_SCHEMES)


def scrub_sql(sql: str) -> str:
    """Remove comments and quoted literals before keyword inspection."""
    out: list[str] = []
    i = 0
    length = len(sql)
    while i < length:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < length else ""
        if ch == "-" and nxt == "-":
            end = sql.find("\n", i)
            i = length if end == -1 else end + 1
            out.append(" ")
        elif ch == "/" and nxt == "*":
            end = sql.find("*/", i + 2)
            i = length if end == -1 else end + 2
            out.append(" ")
        elif ch in {"'", '"', "`"}:
            quote = ch
            i += 1
            while i < length:
                if sql[i] == quote:
                    if i + 1 < length and sql[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append(" ")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def classify_query(sql: str) -> str:
    """Return ``stream`` when per-file evaluation is equivalent, else ``stage``."""
    body, _limit, _offset = split_outer_limit(sql)
    text = scrub_sql(body).strip().upper()
    if not text.startswith("SELECT"):
        return "stage"
    if not re.search(r"\bFROM\s+\"?SRC\"?\b", text):
        return "stage"
    # A LIMIT/OFFSET that was not the outer one changes per-file semantics.
    if re.search(r"\b(LIMIT|OFFSET)\b", text):
        return "stage"
    for clause in _GLOBAL_CLAUSES:
        if clause.upper() in text:
            return "stage"
    for func in _AGGREGATES:
        if re.search(rf"\b{re.escape(func.upper())}\s*\(", text):
            return "stage"
    return "stream"


_AGGREGATE_IN_SELECT = (
    "count", "sum", "avg", "min", "max", "median", "stddev", "variance",
    "quantile", "string_agg", "array_agg", "list", "group_concat", "bool_and",
    "bool_or", "first", "last", "any_value", "arg_min", "arg_max",
)
_OUTER_AGG_RE = re.compile(r"\b(?:" + "|".join(_AGGREGATE_IN_SELECT) + r")\s*\(", re.IGNORECASE)


def is_single_row_aggregate(sql: str) -> bool:
    """True when the query is one ungrouped aggregate (always one row).

    The web UI computes ``COUNT(*)`` for pagination before running the page
    query. For ``SELECT count(*) FROM src`` that means scanning a huge remote
    dataset twice. Detecting the trivial single-row shape skips the first scan.
    The check is deliberately conservative: CTEs, grouping, set operations,
    window functions and scalar subqueries fall back to the normal count.
    """
    text = scrub_sql(sql)
    match = re.match(r"(?is)^\s*SELECT\b", text)
    if not match:
        return False
    if re.search(r"(?is)\b(GROUP\s+BY|HAVING|UNION|INTERSECT|EXCEPT)\b", text):
        return False
    if re.search(r"(?is)\bLIMIT\s+0\b", text):
        return False

    # Isolate the outermost select list, stopping at its top-level FROM.
    i, depth = match.end(), 0
    while i < len(text):
        ch = text[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and text[i:i + 4].upper() == "FROM":
            before = text[i - 1] if i else " "
            after = text[i + 4] if i + 4 < len(text) else " "
            if not (before.isalnum() or before == "_") and not (after.isalnum() or after == "_"):
                break
        i += 1
    select_list = text[match.end():i]
    if re.search(r"(?is)\bOVER\s*\(", select_list):
        return False
    # Only an aggregate in the outer select list counts. A scalar rakedb such
    # as ``SELECT (SELECT count(*) FROM src) FROM src`` returns many rows.
    depth = 0
    for pos, ch in enumerate(select_list):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and _OUTER_AGG_RE.match(select_list, pos):
            return True
    return False


def split_outer_limit(sql: str) -> tuple[str, int | None, int]:
    """Split a trailing ``LIMIT n [OFFSET m]`` from a simple scan.

    Only meaningful when :func:`classify_query` returned ``stream`` (no global
    sort/group). Returns ``(body, limit, offset)``; the body is the SQL to run per
    file, and the limit/offset are applied to the concatenated rows.
    """
    match = _LIMIT_RE.match(sql.strip())
    if not match:
        return sql, None, 0
    body = match.group("body").strip()
    limit = int(match.group("limit"))
    offset = int(match.group("offset") or 0)
    return body, limit, offset


def choose_mode(requested: str, sql: str) -> str:
    """Resolve the UI's remote mode. ``auto`` picks stream vs stage."""
    chosen = (requested or "auto").lower()
    if chosen not in {"auto", "stream", "stage", "direct"}:
        chosen = "auto"
    if chosen == "auto":
        return classify_query(sql)
    return chosen
