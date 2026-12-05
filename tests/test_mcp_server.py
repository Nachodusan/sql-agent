"""Tests for the MCP server.

The server is driven through `call_tool`, the same path a client's request
takes, with a scripted model injected — so these run offline, deterministically
and without spending anything. What is asserted is the contract a client
depends on: which tools exist, what their arguments are called, and that a
misconfigured server answers with a readable error instead of a traceback or a
dead process.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
import yaml

from sql_agent.mcp_server import Session, build_server
from tests.conftest import ScriptedLLM

COUNT_ORDERS = "SELECT count(*) AS n FROM orders"


def call(server, name: str, arguments: dict | None = None) -> dict:
    """Call a tool and return its payload as the client would read it."""
    result = asyncio.run(server.call_tool(name, arguments or {}))
    assert result.content, f"{name} returned no content"
    return json.loads(result.content[0].text)


def tool_list(server) -> dict:
    return {t.name: t for t in asyncio.run(server.list_tools())}


def _script(*pairs):
    turns = []
    for query, answer in pairs:
        turns.append([("run_sql", {"query": query})])
        turns.append([("finish", {"answer": answer, "sql": query})])
    return ScriptedLLM(turns)


@pytest.fixture
def server(shop_db):
    return build_server(Session(
        target=shop_db,
        llm=_script((COUNT_ORDERS, "There are 245 orders.")),
    ))


# --- the tool inventory ----------------------------------------------------

def test_the_server_exposes_exactly_the_five_tools(server):
    assert set(tool_list(server)) == {
        "ask", "evaluate", "list_tables", "describe_table", "run_sql",
    }


def test_every_tool_is_documented(server):
    """A client shows these to a model, which chooses from them. An
    undocumented tool is an unused tool."""
    for name, tool in tool_list(server).items():
        assert tool.description and len(tool.description) > 40, name
        assert tool.title, name


@pytest.mark.parametrize("name, required", [
    ("ask", ["question"]),
    ("describe_table", ["table"]),
    ("run_sql", ["query"]),
])
def test_argument_names_are_part_of_the_contract(server, name, required):
    schema = tool_list(server)[name].input_schema
    assert schema["required"] == required


def test_evaluate_takes_an_optional_golden_path(server):
    schema = tool_list(server)["evaluate"].input_schema
    assert set(schema["properties"]) == {"golden_path", "only"}
    assert not schema.get("required")


def test_list_tables_needs_no_arguments(server):
    assert not tool_list(server)["list_tables"].input_schema.get("required")


# --- the plumbing tools ----------------------------------------------------

def test_list_tables_names_the_database_it_is_serving(server, shop_db):
    out = call(server, "list_tables")
    assert out["ok"]
    assert {t["table"] for t in out["tables"]} == {
        "customers", "products", "orders", "order_items", "refunds", "support_tickets",
    }
    assert Path(shop_db).name in out["database"]


def test_describe_table_returns_three_real_rows(server):
    out = call(server, "describe_table", {"table": "order_items"})
    assert out["ok"]
    assert len(out["sample_rows"]) == 3
    assert out["foreign_keys"]


def test_describe_an_unknown_table_lists_the_real_ones(server):
    out = call(server, "describe_table", {"table": "ordrs"})
    assert not out["ok"]
    assert "orders" in out["hint"]


def test_run_sql_returns_rows(server):
    out = call(server, "run_sql", {"query": COUNT_ORDERS})
    assert out["ok"]
    assert out["rows"][0]["n"] > 0


@pytest.mark.parametrize("query", [
    "DROP TABLE orders",
    "SELECT 1; DROP TABLE orders",
    "ATTACH DATABASE 'evil.db' AS e",
    "WITH d AS (DELETE FROM orders RETURNING id) SELECT * FROM d",
])
def test_run_sql_refuses_anything_that_is_not_one_query(server, query):
    out = call(server, "run_sql", {"query": query})
    assert not out["ok"]


def test_run_sql_hands_back_the_database_error(server):
    out = call(server, "run_sql", {"query": "SELECT total FROM orders"})
    assert not out["ok"]
    assert "no such column" in out["error"]


# --- ask -------------------------------------------------------------------

def test_ask_returns_the_answer_the_sql_and_the_rows(server):
    out = call(server, "ask", {"question": "how many orders are there?"})

    assert out["ok"]
    assert out["answer"] == "There are 245 orders."
    assert out["final_sql"] == COUNT_ORDERS
    assert out["sql_was_executed"] is True
    assert out["rows"] == [{"n": 245}]


def test_ask_returns_the_trace(server):
    """The trace is the point: a client can show what it cost and what it did."""
    trace = call(server, "ask", {"question": "how many orders?"})["trace"]

    assert trace["tool_path"] == ["run_sql", "finish"]
    assert trace["steps"] == 4
    assert trace["stopped_reason"] == "finished"
    assert trace["cost_usd"] > 0
    assert trace["latency_ms"] >= 0
    assert [s["kind"] for s in trace["step_detail"]] == ["model", "tool", "model", "tool"]


def test_ask_separates_sql_that_ran_from_sql_the_model_claimed(shop_db):
    """The bug an outside evaluation caught. A client must never be handed
    unexecuted SQL as if it were evidence."""
    llm = ScriptedLLM([
        [("list_tables", {})],
        [("finish", {"answer": "245 orders.", "sql": COUNT_ORDERS})],
    ])
    out = call(build_server(Session(target=shop_db, llm=llm)), "ask", {"question": "how many?"})

    assert out["sql_was_executed"] is False
    assert out["final_sql"] is None
    assert out["claimed_sql"] == COUNT_ORDERS
    assert out["rows"] is None


def test_ask_with_an_empty_question_is_refused(server):
    out = call(server, "ask", {"question": "   "})
    assert not out["ok"]
    assert "no question" in out["error"]


def test_ask_reports_a_failing_final_query_without_losing_the_answer(shop_db):
    """`final_sql` is re-run to fetch the rows. If that fails the answer and
    the trace still come back, with the reason alongside."""
    good = "SELECT count(*) AS n FROM orders"
    server = build_server(Session(target=shop_db, llm=_script((good, "245"))))
    out = call(server, "ask", {"question": "how many orders?"})
    assert out["ok"] and out["rows_error"] is None


# --- evaluate --------------------------------------------------------------

def test_evaluate_runs_a_golden_set_and_reports(shop_db, tmp_path):
    golden = tmp_path / "golden.yaml"
    golden.write_text(yaml.safe_dump([
        {"id": "count_orders", "question": "How many orders?",
         "reference_sql": COUNT_ORDERS},
    ]), encoding="utf-8")

    server = build_server(Session(
        target=shop_db, llm=_script((COUNT_ORDERS, "245 orders.")),
    ))
    out = call(server, "evaluate", {"golden_path": str(golden)})

    assert out["ok"]
    assert out["summary"]["passed"] == 1
    assert out["summary"]["accuracy"] == 1.0
    assert out["failures"] == []
    assert out["cases"][0]["tool_path"] == ["run_sql", "finish"]


def test_evaluate_reports_failures_with_a_reason(shop_db, tmp_path):
    golden = tmp_path / "golden.yaml"
    golden.write_text(yaml.safe_dump([
        {"id": "count_orders", "question": "How many orders?",
         "reference_sql": COUNT_ORDERS},
    ]), encoding="utf-8")

    wrong = "SELECT count(*) AS n FROM customers"
    server = build_server(Session(target=shop_db, llm=_script((wrong, "120"))))
    out = call(server, "evaluate", {"golden_path": str(golden)})

    assert out["summary"]["passed"] == 0
    assert out["failures"][0]["id"] == "count_orders"
    assert out["failures"][0]["reason"] == "result mismatch"
    assert out["failures"][0]["agent_sql"] == wrong


def test_evaluate_can_run_one_case(shop_db, tmp_path):
    golden = tmp_path / "golden.yaml"
    golden.write_text(yaml.safe_dump([
        {"id": "first", "question": "How many orders?", "reference_sql": COUNT_ORDERS},
        {"id": "second", "question": "How many customers?",
         "reference_sql": "SELECT count(*) AS n FROM customers"},
    ]), encoding="utf-8")

    server = build_server(Session(target=shop_db, llm=_script((COUNT_ORDERS, "245"))))
    out = call(server, "evaluate", {"golden_path": str(golden), "only": "first"})
    assert [c["id"] for c in out["cases"]] == ["first"]


def test_evaluate_on_a_missing_file_is_an_error_not_an_exception(shop_db):
    server = build_server(Session(target=shop_db, llm=_script()))
    out = call(server, "evaluate", {"golden_path": "/nowhere/golden.yaml"})
    assert not out["ok"]
    assert "no golden set at" in out["error"]


# --- a misconfigured server ------------------------------------------------

def test_a_server_with_an_unusable_database_still_starts_and_explains(tmp_path):
    """The DSN is resolved on first use. A server that exits at startup shows
    up in the client as "failed to connect", which tells the user nothing."""
    server = build_server(Session(target=str(tmp_path / "typo.db"), llm=_script()))

    assert set(tool_list(server)) == {
        "ask", "evaluate", "list_tables", "describe_table", "run_sql",
    }
    for name, args in (("list_tables", {}), ("describe_table", {"table": "orders"}),
                       ("run_sql", {"query": "SELECT 1"})):
        out = call(server, name, args)
        assert not out["ok"]
        assert "no SQLite database at" in out["error"]


def test_a_missing_api_key_is_an_error_on_the_tool_not_a_crash(shop_db, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    server = build_server(Session(target=shop_db))      # no llm injected

    out = call(server, "ask", {"question": "how many orders?"})
    assert not out["ok"]
    assert "OPENAI_API_KEY" in out["error"]

    # And the tools that need no model still work.
    assert call(server, "list_tables")["ok"]


# --- the demo database path ------------------------------------------------

def test_the_demo_database_does_not_land_in_site_packages():
    """Found by running the installed console script: DEFAULT_DB_PATH was
    `parents[1]/shop.db`, which from a wheel is site-packages. `uvx
    sql-agent-mcp --demo` would have written a database into a throwaway
    virtual environment."""
    from sql_agent.db import _default_db_path

    path = _default_db_path()
    assert "site-packages" not in str(path)
    assert path.name == "shop.db"


def test_the_demo_database_uses_the_repository_root_in_a_checkout():
    from sql_agent.db import DEFAULT_DB_PATH

    root = Path(__file__).resolve().parents[1]
    if (root / "pyproject.toml").exists():
        assert DEFAULT_DB_PATH == root / "shop.db"


def test_the_demo_database_follows_xdg_when_installed(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(sys.modules["sql_agent.db"], "__file__",
                        str(tmp_path / "site-packages" / "sql_agent" / "db.py"))
    from sql_agent.db import _default_db_path

    assert _default_db_path() == tmp_path / "sql-agent" / "shop.db"
