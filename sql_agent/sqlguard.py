"""The second barrier: is this one read-only statement?

The first barrier is the connection — `mode=ro` on SQLite, a READ ONLY
transaction on PostgreSQL, and ideally a database role that only has SELECT.
This module is what stops a query before it gets there.

It used to be a regular expression over a list of forbidden words, which was
wrong in both directions. It rejected perfectly good queries:

    SELECT replace(name, 'a', 'b') FROM products   -- "REPLACE"
    SELECT * FROM logs WHERE body LIKE '%create%'  -- "CREATE"
    SELECT created_at FROM orders                  -- "CREATE", with \\b
                                                   -- not saving it either

and it was easy to walk past, because a word-list does not know where in the
statement a word sits.

So the statement is parsed instead. The rule is small enough to state in full:

* it has to parse, in the dialect of the database it is going to run against;
* it has to be exactly one statement;
* the top of the tree has to be a query — SELECT, a set operation, or a
  parenthesised one;
* nowhere in the tree, including inside a CTE, may there be a statement that
  writes, attaches, configures or locks anything.

The third rule is what makes `SELECT 1; DROP TABLE orders` fail, and the
fourth is what makes `WITH d AS (DELETE FROM orders RETURNING id) SELECT * FROM d`
fail — a write that a word-list placed before the first SELECT would also have
caught, but that a "starts with SELECT" check would not.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp

__all__ = ["check", "SUPPORTED_DIALECTS"]

SUPPORTED_DIALECTS = ("sqlite", "postgres")

#: A statement may only be one of these at the top. Anything else — ATTACH,
#: PRAGMA, VACUUM, SET, a bare TRUNCATE — is refused by not being on the list,
#: so a statement type sqlglot learns about tomorrow is refused by default
#: rather than allowed by oversight.
_TOP_LEVEL_OK: tuple[type[exp.Expression], ...] = (
    exp.Select,
    exp.SetOperation,   # UNION / INTERSECT / EXCEPT
    exp.Subquery,       # (SELECT …)
)

#: Statements that must not appear anywhere in the tree, including as the body
#: of a CTE. `exp.Command` is sqlglot's fallback for syntax it does not model
#: (VACUUM, EXPLAIN, REPLACE INTO on SQLite), which is exactly the kind of
#: thing we do not want to run blind.
#:
#: `exp.Replace` is deliberately absent: that node is the `REPLACE(a, b, c)`
#: *function*, and treating it as a write is the false positive that started
#: all this. `REPLACE INTO` parses as `exp.Insert` or `exp.Command`.
_FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.TruncateTable,
    exp.Attach,
    exp.Detach,
    exp.Pragma,
    exp.Set,
    exp.Grant,
    exp.Revoke,
    exp.Use,
    exp.Copy,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Analyze,
    exp.Lock,           # SELECT … FOR UPDATE takes a write lock
    exp.Command,
)

_LABELS = {
    exp.Insert: "INSERT",
    exp.Update: "UPDATE",
    exp.Delete: "DELETE",
    exp.Merge: "MERGE",
    exp.Drop: "DROP",
    exp.Create: "CREATE",
    exp.Alter: "ALTER",
    exp.TruncateTable: "TRUNCATE",
    exp.Attach: "ATTACH",
    exp.Detach: "DETACH",
    exp.Pragma: "PRAGMA",
    exp.Set: "SET",
    exp.Grant: "GRANT",
    exp.Revoke: "REVOKE",
    exp.Use: "USE",
    exp.Copy: "COPY",
    exp.Transaction: "BEGIN/START TRANSACTION",
    exp.Commit: "COMMIT",
    exp.Rollback: "ROLLBACK",
    exp.Analyze: "ANALYZE",
    exp.Lock: "FOR UPDATE / FOR SHARE",
}


def _label(node: exp.Expression) -> str:
    for kind, name in _LABELS.items():
        if isinstance(node, kind):
            return name
    if isinstance(node, exp.Command):
        word = (str(node.this) or "").strip().upper().split()[:1]
        return word[0] if word else "that statement"
    return type(node).__name__.upper()


def check(sql: str, *, dialect: str = "sqlite") -> str | None:
    """`None` if `sql` is one read-only query; otherwise why it is not.

    The returned string goes straight back to the model, so it says what to do
    rather than only what went wrong.
    """
    text = (sql or "").strip()
    if not text:
        return "empty query"

    if dialect not in SUPPORTED_DIALECTS:
        dialect = "sqlite"

    try:
        statements = [s for s in sqlglot.parse(text, dialect=dialect) if s is not None]
    except sqlglot.ParseError as exc:
        first = str(exc).strip().splitlines()[0]
        return f"could not parse this as SQL ({dialect}): {first}"
    except Exception as exc:  # pragma: no cover - sqlglot internals
        return f"could not parse this as SQL ({dialect}): {type(exc).__name__}: {exc}"

    if not statements:
        return "empty query"

    if len(statements) > 1:
        kinds = ", ".join(_label(s) for s in statements)
        return (
            f"send one statement at a time; this is {len(statements)} ({kinds}). "
            "Semicolon-separated batches are not allowed."
        )

    statement = statements[0]

    if not isinstance(statement, _TOP_LEVEL_OK):
        return (
            f"only read-only queries are allowed, and this is "
            f"{_label(statement)}. Use a single SELECT or WITH … SELECT."
        )

    for node in statement.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            where = "inside the query" if node is not statement else "here"
            return (
                f"only read-only queries are allowed; found {_label(node)} "
                f"{where}. A CTE that writes is still a write."
            )

    return None
