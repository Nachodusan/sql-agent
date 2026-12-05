"""MCP server, over stdio.

Five tools, in two groups.

`list_tables`, `describe_table` and `run_sql` are the plumbing: a client whose
own model is good at SQL can read the schema and write the query itself. Every
other database MCP server offers roughly this.

`ask` and `evaluate` are the reason this one exists. `ask` runs the whole agent
loop and hands back the answer *together with the SQL that actually executed*,
the rows it returned and the trace — steps, tool path, latency, cost — so the
client can check the answer instead of trusting it. `evaluate` runs a golden
set of the user's own questions against the user's own database and reports how
many the agent got right, with the failures and why. Measuring whether the
answers are correct is the part nobody else ships.

Nothing here prints to stdout. On stdio that is not a style rule: stdout is the
protocol, and one stray print corrupts the session.

    sql-agent-mcp                              # stdio, the usual case
    sql-agent-mcp --transport streamable-http  # for container hosting
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from typing import Any

from mcp.server.mcpserver import MCPServer

from sql_agent import db
from sql_agent.adapters import ConfigError
from sql_agent.tools import MAX_ROWS, Tools

log = logging.getLogger("sql_agent.mcp")

def _version() -> str:
    """The version of the installed distribution.

    Read from the package metadata so the number the server announces over MCP
    cannot drift from the one in pyproject.toml and server.json. The fallback
    is for running straight from a checkout that was never installed.
    """
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("sql-agent-mcp")
    except PackageNotFoundError:
        return "0.0.0+checkout"


VERSION = _version()

INSTRUCTIONS = """Query a SQL database in plain language, and check the answer.

Two ways to use this server:

- `ask` runs an agent that inspects the schema, writes SQL, runs it and
  answers. It returns the SQL that actually executed (`final_sql`), the rows,
  and a trace of every step with its latency and cost. If the agent typed SQL
  into its answer without running it, that is reported separately as
  `claimed_sql` and `sql_was_executed` is false — do not quote unexecuted SQL
  to the user as evidence.
- `list_tables`, `describe_table` and `run_sql` let you write the SQL yourself.
  `run_sql` accepts one read-only SELECT or WITH statement.

`evaluate` runs a golden set — questions with hand-written reference SQL —
against this database and reports accuracy, the failures and what each cost.
It calls the model once per step of every case, so it is not free.

The database is opened read-only. Writes are refused twice over: by the
connection and by a parser that accepts a single SELECT and nothing else.
"""


# --------------------------------------------------------------------------
# shared state


class Session:
    """What the tools share: one database target and one model client.

    Both are resolved lazily. A server that exits because `SQL_AGENT_DSN` has
    a typo in it shows up in the client as "failed to connect", which tells the
    user nothing; a server that starts and returns the actual error from the
    first tool call tells them what to fix.
    """

    def __init__(
        self,
        *,
        target: str | None = None,
        timeout_s: float = 5.0,
        max_steps: int | None = None,
        model: str | None = None,
        llm: Any = None,
        tools: Tools | None = None,
    ):
        self.target = target
        self.timeout_s = timeout_s
        self.max_steps = max_steps
        self.model = model
        self._llm = llm
        self._tools = tools

    @property
    def tools(self) -> Tools:
        if self._tools is None:
            self._tools = Tools(self.target, timeout_s=self.timeout_s)
        return self._tools

    def llm(self) -> Any:
        """The model client, or a ConfigError naming what to set."""
        if self._llm is None:
            from sql_agent.llm import LLM

            try:
                self._llm = LLM(self.model)
            except RuntimeError as exc:
                raise ConfigError(str(exc)) from exc
        return self._llm


def _failure(error: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "error": error, **extra}


def _trace_summary(trace: Any) -> dict[str, Any]:
    return {
        "run_id": trace.run_id,
        "steps": len(trace.steps),
        "tool_calls": trace.tool_calls,
        "recoveries": trace.recoveries,
        "tool_path": trace.tool_path,
        "latency_ms": trace.latency_ms,
        "cost_usd": trace.cost_usd,
        "stopped_reason": trace.stopped_reason,
        "step_detail": [
            {
                "n": s.n,
                "kind": s.kind,
                "name": s.name,
                "ok": s.ok,
                "latency_ms": s.latency_ms,
                "summary": s.summary,
                "error": s.error,
            }
            for s in trace.steps
        ],
    }


# --------------------------------------------------------------------------
# the server


def build_server(session: Session | None = None, **kwargs: Any) -> MCPServer:
    """Build the server. `session` is injectable, which is how the tests
    drive every tool offline against a scripted model."""
    state = session or Session(**kwargs)

    server = MCPServer(
        name="sql-agent",
        title="SQL Agent",
        version=VERSION,
        instructions=INSTRUCTIONS,
        website_url="https://github.com/Nachodusan/sql-agent",
    )

    # -- the distinctive two ---------------------------------------------

    @server.tool(
        title="Ask the database a question",
        description=(
            "Answer a question about the database in plain language. Returns the "
            "answer, the SQL that was actually executed, the rows it returned, "
            "and a trace of every step with its latency and cost. "
            "`sql_was_executed` is false when the agent answered without running "
            "a query; in that case `final_sql` is null and `claimed_sql` holds "
            "whatever SQL the model typed into its answer without running it."
        ),
    )
    def ask(question: str) -> dict[str, Any]:
        question = (question or "").strip()
        if not question:
            return _failure("no question given")

        from sql_agent.agent import ask as run_agent

        try:
            llm = state.llm()
        except ConfigError as exc:
            return _failure(str(exc))

        try:
            trace = run_agent(
                question,
                tools=state.tools,
                llm=llm,
                max_steps=state.max_steps,
            )
        except ConfigError as exc:
            return _failure(str(exc))
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("ask failed")
            return _failure(f"{type(exc).__name__}: {exc}")

        # Re-run the SQL that actually executed, so the client gets the rows
        # the answer rests on and not a summary of them.
        rows: list[dict[str, Any]] | None = None
        rows_error: str | None = None
        if trace.final_sql:
            result = state.tools.run_sql(trace.final_sql)
            if result.get("ok"):
                rows = result["rows"]
            else:
                rows_error = result.get("error")

        return {
            "ok": True,
            "question": question,
            "answer": trace.answer,
            "engine": state.tools.engine,
            "final_sql": trace.final_sql,
            "claimed_sql": trace.claimed_sql,
            "sql_was_executed": bool(trace.final_sql),
            "rows": rows,
            "row_count": None if rows is None else len(rows),
            "rows_truncated_at": MAX_ROWS,
            "rows_error": rows_error,
            "trace": _trace_summary(trace),
        }

    @server.tool(
        title="Evaluate the agent on a golden set",
        description=(
            "Run a golden set of questions with hand-written reference SQL "
            "against this database and report accuracy, every failure with its "
            "reason, the tool path taken and the cost. Pass the path to a YAML "
            "file of cases; omit it to use the one bundled with the sample "
            "database. Each case runs the full agent loop, so this calls the "
            "model once per step of every case and is not free — use `only` to "
            "run a single case first."
        ),
    )
    def evaluate(golden_path: str | None = None, only: str | None = None) -> dict[str, Any]:
        from sql_agent.evaluate import run_suite

        try:
            llm = state.llm()
        except ConfigError as exc:
            return _failure(str(exc))

        try:
            report = run_suite(
                golden_path or None,
                target=state.target,
                only=only or None,
                timeout_s=state.timeout_s,
                max_steps=state.max_steps,
                llm=llm,
            )
        except ConfigError as exc:
            return _failure(str(exc))
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("evaluate failed")
            return _failure(f"{type(exc).__name__}: {exc}")

        return {"ok": True, **report}

    # -- the plumbing ----------------------------------------------------

    @server.tool(
        title="List tables",
        description=(
            "Every table in the database with its row count. On PostgreSQL the "
            "count is the planner's estimate, marked `rows_estimated`, because "
            "counting every row of every table to orient is not cheap."
        ),
    )
    def list_tables() -> dict[str, Any]:
        result = state.tools.list_tables()
        if result.get("ok"):
            result["database"] = state.tools.label
        return result

    @server.tool(
        title="Describe a table",
        description=(
            "A table's columns, types, foreign keys and three real rows. Read "
            "this before writing SQL against a table you have not inspected: "
            "the sample rows are what reveal that an INTEGER column holds cents "
            "and that a TEXT column holds ISO dates."
        ),
    )
    def describe_table(table: str) -> dict[str, Any]:
        return state.tools.describe_table(table)

    @server.tool(
        title="Run a read-only query",
        description=(
            f"Execute one read-only SELECT or WITH statement and return up to "
            f"{MAX_ROWS} rows. Anything else is refused: several statements, a "
            f"write, a write inside a CTE, ATTACH, PRAGMA, SET, a row lock. "
            f"When the database rejects the query you get its own error text "
            f"back, which is usually enough to fix it."
        ),
    )
    def run_sql(query: str) -> dict[str, Any]:
        return state.tools.run_sql(query)

    return server


# --------------------------------------------------------------------------
# entry point


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sql-agent-mcp",
        description="Run sql-agent as an MCP server.",
    )
    parser.add_argument(
        "--dsn",
        default=None,
        help="Connection string. Defaults to $SQL_AGENT_DSN.",
    )
    parser.add_argument(
        "--db", dest="db_path", default=None, help="Path to a SQLite file.",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Serve the bundled sample database, building it if it is not there.",
    )
    parser.add_argument("--model", default=None, help="Override SQL_AGENT_MODEL.")
    parser.add_argument("--max-steps", type=int, default=None, help="Hard cap on steps.")
    parser.add_argument(
        "--transport",
        default="stdio",
        choices=["stdio", "streamable-http", "sse"],
        help="stdio for a local client; streamable-http when hosted in a container.",
    )
    parser.add_argument("--host", default="0.0.0.0", help="For the HTTP transports.")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("PORT", "8000")),
        help="For the HTTP transports. Defaults to $PORT, which is what "
             "container hosts set.",
    )
    args = parser.parse_args(argv)

    # Load .env for the model credentials, but never let it write to stdout.
    from dotenv import load_dotenv

    load_dotenv()
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)

    target = args.dsn or args.db_path
    if args.demo or _demo_env():
        if target:
            print("error: pass one of --demo, --dsn or --db", file=sys.stderr)
            return 2
        target = str(db.ensure_demo())

    session = Session(
        target=target,
        timeout_s=float(os.getenv("SQL_AGENT_SQL_TIMEOUT_S", "5")),
        max_steps=args.max_steps,
        model=args.model,
    )
    server = build_server(session)

    if args.transport == "stdio":
        server.run("stdio")
    else:
        server.run(args.transport, host=args.host, port=args.port)
    return 0


def _demo_env() -> bool:
    return (os.getenv("SQL_AGENT_DEMO") or "").strip().lower() in ("1", "true", "yes", "on")


if __name__ == "__main__":
    sys.exit(main())
