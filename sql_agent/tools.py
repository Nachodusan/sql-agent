"""The four tools the agent can call.

Every tool returns a dict and never raises. A tool that fails returns
`{"ok": False, "error": ...}`, because a raised exception ends the run while a
returned error is something the agent can read and act on. The whole point of
this project is what happens on the step *after* a failure.

Nothing here knows which database engine it is talking to. The engine lives in
`sql_agent.adapters`, the statement guard in `sql_agent.sqlguard`; adding MySQL
means adding an adapter, not editing this file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sql_agent import sqlguard
from sql_agent.adapters import Adapter, ConfigError, QueryError, resolve

MAX_ROWS = 50


class Tools:
    """Bound to one database, so tests can point at a scratch one.

    `target` is a DSN (`postgresql://…`, `sqlite:///…`) or a plain path to a
    SQLite file. With nothing given it falls back to `SQL_AGENT_DSN`, and then
    to the bundled sample database if `SQL_AGENT_DEMO=1`.
    """

    def __init__(
        self,
        target: str | Path | None = None,
        *,
        timeout_s: float = 5.0,
        adapter: Adapter | None = None,
    ):
        self.timeout_s = timeout_s
        self._target = target
        self._adapter = adapter
        self._config_error: str | None = None
        if adapter is None:
            try:
                self._adapter = resolve(target, timeout_s=timeout_s)
            except ConfigError as exc:
                # Deferred, not raised: an unusable DSN should reach the model
                # (and the MCP client) as a readable error, not as a traceback
                # on import.
                self._config_error = str(exc)

    # -- identity --------------------------------------------------------
    @property
    def adapter(self) -> Adapter:
        if self._adapter is None:
            raise ConfigError(self._config_error or "no database configured")
        return self._adapter

    @property
    def engine(self) -> str:
        return self._adapter.name if self._adapter else "unconfigured"

    @property
    def label(self) -> str:
        return self._adapter.label if self._adapter else "unconfigured"

    def _unconfigured(self) -> dict[str, Any] | None:
        if self._adapter is None:
            return {"ok": False, "error": self._config_error or "no database configured"}
        return None

    # -- tool 1 ----------------------------------------------------------
    def list_tables(self) -> dict[str, Any]:
        """Every table, with its row count. The cheapest way to orient."""
        if (err := self._unconfigured()):
            return err
        try:
            tables = self.adapter.tables()
        except (ConfigError, QueryError) as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:  # pragma: no cover - defensive
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return {"ok": True, "engine": self.engine, "tables": tables}

    # -- tool 2 ----------------------------------------------------------
    def describe_table(self, table: str) -> dict[str, Any]:
        """Columns, types, foreign keys and three real rows.

        The sample rows matter more than the types: they are what reveals that
        money is stored in cents and that dates are ISO strings.
        """
        if (err := self._unconfigured()):
            return err
        table = (table or "").strip()
        if not table:
            return {"ok": False, "error": "no table name given"}
        try:
            described = self.adapter.describe(table)
            if described is None:
                known = self.adapter.table_names()
                return {
                    "ok": False,
                    "error": f"no such table: {table}",
                    "hint": f"tables are: {', '.join(known)}" if known
                            else "this database has no tables",
                }
        except (ConfigError, QueryError) as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:  # pragma: no cover - defensive
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return {"ok": True, "engine": self.engine, **described}

    # -- tool 3 ----------------------------------------------------------
    def run_sql(self, query: str) -> dict[str, Any]:
        """Run one read-only SELECT.

        Errors come back as text, deliberately. `no such column: total` is the
        single most useful thing this database can tell an agent, because it is
        the moment it has to stop guessing and go read the schema.
        """
        if (err := self._unconfigured()):
            return err
        query = (query or "").strip().rstrip(";").strip()
        if not query:
            return {"ok": False, "error": "empty query"}

        refused = sqlguard.check(query, dialect=self.adapter.dialect)
        if refused:
            return {"ok": False, "error": refused, "query": query}

        try:
            rows = self.adapter.select(query, MAX_ROWS + 1)
        except QueryError as exc:
            # The agent reads this string. Keep the database's own wording.
            return {"ok": False, "error": str(exc), "query": query}
        except ConfigError as exc:
            return {"ok": False, "error": str(exc), "query": query}
        except Exception as exc:  # pragma: no cover - defensive
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "query": query}

        truncated = len(rows) > MAX_ROWS
        return {
            "ok": True,
            "query": query,
            "rows": rows[:MAX_ROWS],
            "row_count": len(rows[:MAX_ROWS]),
            "truncated": truncated,
        }

    # -- tool 4 ----------------------------------------------------------
    def finish(self, answer: str, sql: str = "") -> dict[str, Any]:
        """Terminal step. The agent states its answer and the SQL behind it."""
        return {"ok": True, "answer": answer, "sql": sql}

    # --------------------------------------------------------------------
    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        fn = {
            "list_tables": lambda a: self.list_tables(),
            "describe_table": lambda a: self.describe_table(a.get("table", "")),
            "run_sql": lambda a: self.run_sql(a.get("query", "")),
            "finish": lambda a: self.finish(a.get("answer", ""), a.get("sql", "")),
        }.get(name)
        if fn is None:
            return {"ok": False, "error": f"unknown tool: {name}"}
        return fn(arguments)


SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_tables",
            "description": "List every table in the database with its row count.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "describe_table",
            "description": (
                "Show a table's columns, types, foreign keys and three sample rows. "
                "Read this before writing SQL against a table you have not inspected."
            ),
            "parameters": {
                "type": "object",
                "properties": {"table": {"type": "string", "description": "Table name."}},
                "required": ["table"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_sql",
            "description": (
                "Execute one read-only SELECT (or WITH) query and return up to 50 rows. "
                "If the query is invalid you get the database error back; read it and fix the query."
            ),
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "A single SELECT statement."}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish",
            "description": (
                "Give the final answer. Call this only once you have run a query whose "
                "result actually answers the question."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "answer": {"type": "string", "description": "The answer, in plain prose, with the figures."},
                    "sql": {"type": "string", "description": "The final SQL the answer rests on."},
                },
                "required": ["answer"],
            },
        },
    },
]
