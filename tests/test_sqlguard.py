"""Tests for the statement guard.

Half of these are the false positives the old word-list regex produced. They
are here because a guard that blocks valid work is a bug with a good excuse,
and the excuse is what makes it survive code review.

The other half are the things a "starts with SELECT" check waves through: a
second statement after a semicolon, and a write hidden in a CTE.
"""

from __future__ import annotations

import pytest

from sql_agent.sqlguard import check

DIALECTS = ("sqlite", "postgres")


# --- queries the old regex wrongly refused ---------------------------------

ALLOWED = [
    # `replace` is a string function. The regex matched the word REPLACE.
    "SELECT replace(name, 'a', 'b') FROM products",
    "SELECT name, replace(replace(name, 'á', 'a'), 'ñ', 'n') AS slug FROM customers",
    # A quoted string that happens to contain a keyword.
    "SELECT * FROM products WHERE name LIKE '%create%'",
    "SELECT 'drop table orders' AS note",
    "SELECT * FROM support_tickets WHERE severity = 'high' AND 1=1",
    # A column whose name contains a keyword.
    "SELECT created_at FROM orders",
    "SELECT id, deleted_at FROM customers",
    # Ordinary analytical SQL.
    "SELECT count(*) AS n FROM orders",
    "WITH per_order AS (SELECT order_id, SUM(quantity) AS q FROM order_items GROUP BY order_id)"
    " SELECT AVG(q) FROM per_order",
    "SELECT channel, count(*) FROM orders GROUP BY channel ORDER BY 2 DESC",
    "SELECT * FROM orders UNION ALL SELECT * FROM orders",
    "SELECT * FROM orders EXCEPT SELECT * FROM orders",
    "(SELECT 1)",
    "SELECT COALESCE(SUM(amount_cents), 0) / 100.0 AS refunded FROM refunds",
    # A trailing semicolon is one statement, not two.
    "SELECT 1;",
    # Lower case, leading whitespace.
    "   select 1 ",
    # The headline trap: this must reach the database so the database can say
    # `no such column: total`.
    "SELECT total FROM orders",
]


@pytest.mark.parametrize("query", ALLOWED)
@pytest.mark.parametrize("dialect", DIALECTS)
def test_valid_read_only_queries_are_allowed(query, dialect):
    assert check(query, dialect=dialect) is None, query


def test_replace_the_function_is_not_replace_the_statement():
    """The exact false positive that retired the regex."""
    assert check("SELECT replace(name,'a','b') FROM products") is None
    assert check("REPLACE INTO products VALUES (1)") is not None


# --- things that must be refused -------------------------------------------

REFUSED = [
    "",
    "   ",
    ";",
    "DELETE FROM orders",
    "UPDATE orders SET status = 'x'",
    "DROP TABLE orders",
    "INSERT INTO orders VALUES (1, 1, '2026-01-01', 'completed', 'web')",
    "CREATE TABLE t (a int)",
    "CREATE TEMP VIEW v AS SELECT 1",
    "ALTER TABLE orders ADD COLUMN x int",
    "TRUNCATE TABLE orders",
    "GRANT ALL ON orders TO nobody",
    "SET statement_timeout = 0",
    "BEGIN",
    "COMMIT",
    "VACUUM",
    "EXPLAIN SELECT 1",
    "this is not sql at all",
]


@pytest.mark.parametrize("query", REFUSED)
def test_non_queries_are_refused(query):
    assert check(query, dialect="sqlite") is not None, query


def test_several_statements_are_refused():
    reason = check("SELECT 1; SELECT 2")
    assert reason is not None
    assert "one statement" in reason

    reason = check("SELECT 1; DROP TABLE orders")
    assert reason is not None
    assert "one statement" in reason
    # The reason names what it found, so the model knows what to drop.
    assert "DROP" in reason


def test_attach_and_pragma_are_refused():
    """Both reach outside the one database the agent was given."""
    assert "ATTACH" in (check("ATTACH DATABASE 'evil.db' AS e") or "")
    assert "DETACH" in (check("DETACH DATABASE e") or "")
    assert "PRAGMA" in (check("PRAGMA table_info(orders)") or "")
    # PRAGMA with an assignment is the dangerous one: it reconfigures SQLite.
    assert check("PRAGMA writable_schema = 1") is not None


def test_a_write_inside_a_cte_is_still_a_write():
    """The case a "starts with SELECT" check lets through.

    PostgreSQL really does run data-modifying CTEs, so `WITH d AS (DELETE …)`
    is a delete that begins with the letters W-I-T-H.
    """
    for query in (
        "WITH d AS (DELETE FROM orders RETURNING id) SELECT * FROM d",
        "WITH i AS (INSERT INTO orders VALUES (1) RETURNING id) SELECT * FROM i",
        "WITH u AS (UPDATE orders SET status='x' RETURNING id) SELECT count(*) FROM u",
    ):
        reason = check(query, dialect="postgres")
        assert reason is not None, query
        assert "CTE that writes" in reason


def test_row_locks_are_refused():
    """`FOR UPDATE` is a SELECT that takes a write lock."""
    assert check("SELECT * FROM orders FOR UPDATE", dialect="postgres") is not None


def test_copy_to_program_is_refused():
    """PostgreSQL's COPY … TO PROGRAM is command execution, not a query."""
    assert "COPY" in (check("COPY orders TO PROGRAM 'sh -c id'", dialect="postgres") or "")


def test_unparseable_sql_says_so_in_the_dialect_it_tried():
    reason = check("SELECT FROM WHERE", dialect="postgres")
    assert reason is not None
    assert "postgres" in reason


def test_an_unknown_dialect_falls_back_rather_than_crashing():
    assert check("SELECT 1", dialect="klingon") is None
