"""Remote query planning: stream vs stage classification and LIMIT splitting."""

from __future__ import annotations

from rakedb.web.remote_query import choose_mode, classify_query, is_single_row_aggregate, split_outer_limit


def test_simple_scan_streams() -> None:
    assert classify_query("SELECT * FROM src") == "stream"
    assert classify_query("SELECT e164, msisdn FROM src WHERE e164 LIKE '2517%'") == "stream"
    assert classify_query("SELECT * FROM src LIMIT 100") == "stream"


def test_aggregates_stage() -> None:
    assert classify_query("SELECT count(*) FROM src") == "stage"
    assert classify_query("SELECT e164, count(*) FROM src GROUP BY e164") == "stage"
    assert classify_query("SELECT sum(amount) FROM src") == "stage"


def test_global_clauses_stage() -> None:
    assert classify_query("SELECT * FROM src ORDER BY e164") == "stage"
    assert classify_query("SELECT DISTINCT e164 FROM src") == "stage"
    assert classify_query("SELECT * FROM src a JOIN src b ON a.e164 = b.e164") == "stage"
    assert classify_query("SELECT e164, row_number() OVER (ORDER BY e164) FROM src") == "stage"


def test_non_scan_and_other_tables_stage() -> None:
    assert classify_query("WITH x AS (SELECT * FROM src) SELECT * FROM x") == "stage"
    assert classify_query("SELECT * FROM other_table") == "stage"
    assert classify_query("SELECT 1") == "stage"


def test_keywords_in_strings_and_comments_are_ignored() -> None:
    sql = "SELECT * FROM src -- group by nothing\nWHERE note = 'order by count(*)'"
    assert classify_query(sql) == "stream"


def test_single_row_aggregate_detection() -> None:
    assert is_single_row_aggregate("SELECT count(*) FROM src")
    assert is_single_row_aggregate("SELECT sum(amount) AS total FROM src WHERE x > 0")
    assert is_single_row_aggregate("SELECT count(*) FILTER (WHERE x > 0) FROM src ORDER BY 1")
    # Grouping, windows, set operations and scalar subqueries are not single-row.
    assert not is_single_row_aggregate("SELECT e164, count(*) FROM src GROUP BY e164")
    assert not is_single_row_aggregate("SELECT count(*) OVER () FROM src")
    assert not is_single_row_aggregate("SELECT count(*) FROM src UNION ALL SELECT 1")
    assert not is_single_row_aggregate("SELECT (SELECT count(*) FROM src) FROM src")
    assert not is_single_row_aggregate("WITH x AS (SELECT * FROM src) SELECT count(*) FROM x")
    assert not is_single_row_aggregate("SELECT count(*) FROM src LIMIT 0")
    assert not is_single_row_aggregate("SELECT * FROM src")


def test_split_outer_limit() -> None:
    assert split_outer_limit("SELECT * FROM src LIMIT 10") == ("SELECT * FROM src", 10, 0)
    assert split_outer_limit("SELECT * FROM src LIMIT 10 OFFSET 5") == ("SELECT * FROM src", 10, 5)
    assert split_outer_limit("SELECT * FROM src") == ("SELECT * FROM src", None, 0)
    # A nested LIMIT is not an outer LIMIT and must not be stripped.
    sql = "SELECT * FROM (SELECT * FROM src LIMIT 3) t LIMIT 10"
    body, limit, offset = split_outer_limit(sql)
    assert limit == 10 and offset == 0 and body.endswith("t")


def test_choose_mode_auto_uses_classifier() -> None:
    assert choose_mode("auto", "SELECT * FROM src") == "stream"
    assert choose_mode("auto", "SELECT count(*) FROM src") == "stage"
    assert choose_mode("stage", "SELECT * FROM src") == "stage"
    assert choose_mode("direct", "SELECT count(*) FROM src") == "direct"
    assert choose_mode("bogus", "SELECT count(*) FROM src") == "stage"
