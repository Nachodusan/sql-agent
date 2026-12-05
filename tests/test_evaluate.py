"""Tests for the suite runner.

The model is scripted, so these run offline and for free. What is asserted is
the bookkeeping: that a wrong result set fails, that a right one passes even
when the agent's SQL looks nothing like the reference, that a broken golden
file is caught before anything runs, and that an ambiguous case is counted
apart from the headline accuracy.
"""

from __future__ import annotations

import pytest
import yaml

from sql_agent.adapters import ConfigError
from sql_agent.evaluate import load_cases, run_suite
from tests.conftest import ScriptedLLM

COUNT_ORDERS = "SELECT count(*) AS n FROM orders"


def _golden(tmp_path, cases, name: str = "golden.yaml") -> str:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(cases, allow_unicode=True), encoding="utf-8")
    return str(path)


def _script(*queries_and_answers):
    turns = []
    for query, answer in queries_and_answers:
        turns.append([("run_sql", {"query": query})])
        turns.append([("finish", {"answer": answer, "sql": query})])
    return ScriptedLLM(turns)


# --- grading end to end ----------------------------------------------------

def test_a_matching_result_set_passes(shop_db, tmp_path):
    golden = _golden(tmp_path, [
        {"id": "count_orders", "question": "How many orders?",
         "reference_sql": COUNT_ORDERS},
    ])
    report = run_suite(golden, target=shop_db, llm=_script((COUNT_ORDERS, "245")))

    assert report["summary"]["passed"] == 1
    assert report["summary"]["accuracy"] == 1.0
    assert report["failures"] == []


def test_different_sql_with_the_same_rows_still_passes(shop_db, tmp_path):
    """The whole reason grading executes instead of comparing strings."""
    golden = _golden(tmp_path, [
        {"id": "count_orders", "question": "How many orders?",
         "reference_sql": COUNT_ORDERS},
    ])
    other_sql = "SELECT COUNT(id) AS total FROM orders WHERE 1 = 1"
    report = run_suite(golden, target=shop_db, llm=_script((other_sql, "245")))

    assert report["summary"]["passed"] == 1
    assert report["cases"][0]["agent_sql"] == other_sql


def test_a_wrong_result_set_fails_with_a_reason(shop_db, tmp_path):
    golden = _golden(tmp_path, [
        {"id": "count_orders", "question": "How many orders?",
         "reference_sql": COUNT_ORDERS},
    ])
    wrong = "SELECT count(*) AS n FROM customers"
    report = run_suite(golden, target=shop_db, llm=_script((wrong, "120")))

    assert report["summary"]["passed"] == 0
    assert report["failures"][0]["reason"] == "result mismatch"
    assert report["failures"][0]["agent_sql"] == wrong


def test_an_agent_that_never_ran_sql_fails_even_if_it_answered(shop_db, tmp_path):
    """The bug an outside evaluation found: a right number read off
    `list_tables`, with a SELECT typed into `finish` that never ran."""
    golden = _golden(tmp_path, [
        {"id": "count_orders", "question": "How many orders?",
         "reference_sql": COUNT_ORDERS},
    ])
    llm = ScriptedLLM([
        [("list_tables", {})],
        [("finish", {"answer": "245 orders.", "sql": COUNT_ORDERS})],
    ])
    report = run_suite(golden, target=shop_db, llm=llm)

    case = report["cases"][0]
    assert not case["passed"]
    assert case["sql_was_executed"] is False
    assert case["claimed_sql"] == COUNT_ORDERS
    assert "no SQL" in case["reason"]


def test_row_order_is_graded_only_when_the_case_asks_for_it(shop_db, tmp_path):
    reference = (
        "SELECT channel, count(*) AS n FROM orders GROUP BY channel ORDER BY n DESC"
    )
    reversed_order = (
        "SELECT channel, count(*) AS n FROM orders GROUP BY channel ORDER BY n ASC"
    )
    unordered = _golden(tmp_path, [
        {"id": "channels", "question": "orders per channel", "reference_sql": reference},
    ], name="unordered.yaml")
    ordered = _golden(tmp_path, [
        {"id": "channels", "question": "orders per channel, ranked",
         "ordered": True, "reference_sql": reference},
    ], name="ordered.yaml")

    loose = run_suite(unordered, target=shop_db, llm=_script((reversed_order, "x")))
    strict = run_suite(ordered, target=shop_db, llm=_script((reversed_order, "x")))

    assert loose["summary"]["passed"] == 1
    assert strict["summary"]["passed"] == 0


# --- ambiguous cases -------------------------------------------------------

def test_ambiguous_cases_are_counted_separately(shop_db, tmp_path):
    """A question with two defensible readings says more about the question
    than about the agent, so it does not quietly deflate the headline."""
    golden = _golden(tmp_path, [
        {"id": "clear", "question": "How many orders?", "reference_sql": COUNT_ORDERS},
        {"id": "murky", "question": "What share refunded?", "ambiguous": True,
         "reference_sql": "SELECT count(*) AS n FROM refunds"},
    ])
    llm = _script(
        (COUNT_ORDERS, "245"),
        ("SELECT count(*) AS n FROM customers", "120"),   # wrong, on the murky one
    )
    summary = run_suite(golden, target=shop_db, llm=llm)["summary"]

    assert summary["accuracy"] == 0.5
    assert summary["accuracy_unambiguous"] == 1.0
    assert summary["ambiguous_total"] == 1
    assert summary["ambiguous_passed"] == 0


# --- the golden file itself ------------------------------------------------

def test_the_bundled_golden_set_loads():
    cases = load_cases()
    assert len(cases) >= 25
    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids))


def test_every_bundled_case_names_the_traps_it_tests():
    for case in load_cases():
        assert "traps" in case, case["id"]
        assert isinstance(case["traps"], list)


@pytest.mark.parametrize("case, message", [
    ({"question": "q", "reference_sql": "SELECT 1"}, "has no id"),
    ({"id": "x", "reference_sql": "SELECT 1"}, "has no question"),
    ({"id": "x", "question": "q"}, "has no reference_sql"),
])
def test_a_malformed_case_is_caught_before_anything_runs(tmp_path, case, message):
    golden = _golden(tmp_path, [case])
    with pytest.raises(ConfigError, match=message):
        load_cases(golden)


def test_duplicate_ids_are_caught(tmp_path):
    golden = _golden(tmp_path, [
        {"id": "same", "question": "q", "reference_sql": "SELECT 1"},
        {"id": "same", "question": "q", "reference_sql": "SELECT 2"},
    ])
    with pytest.raises(ConfigError, match="duplicate case id"):
        load_cases(golden)


def test_a_missing_golden_file_says_so():
    with pytest.raises(ConfigError, match="no golden set at"):
        load_cases("/nowhere/golden.yaml")


def test_a_reference_query_that_writes_is_refused_not_run(shop_db, tmp_path):
    """A golden file is input. The grader executes what it finds there, so it
    goes through the same statement guard the agent does."""
    golden = _golden(tmp_path, [
        {"id": "hostile", "question": "q", "reference_sql": "DELETE FROM orders"},
    ])
    report = run_suite(golden, target=shop_db, llm=_script((COUNT_ORDERS, "245")))

    case = report["cases"][0]
    assert not case["passed"]
    assert case["bad_reference"] is True
    assert "read-only" in case["reason"]
    # And the data is still there.
    assert report["summary"]["broken_references"] == 1


def test_only_runs_one_case(shop_db, tmp_path):
    golden = _golden(tmp_path, [
        {"id": "first", "question": "How many orders?", "reference_sql": COUNT_ORDERS},
        {"id": "second", "question": "How many customers?",
         "reference_sql": "SELECT count(*) AS n FROM customers"},
    ])
    report = run_suite(golden, target=shop_db, only="second",
                       llm=_script(("SELECT count(*) AS n FROM customers", "120")))
    assert [c["id"] for c in report["cases"]] == ["second"]

    with pytest.raises(ConfigError, match="no case with id"):
        run_suite(golden, target=shop_db, only="third", llm=_script())


def test_the_report_names_the_database_it_graded_against(shop_db, tmp_path):
    golden = _golden(tmp_path, [
        {"id": "count_orders", "question": "How many orders?",
         "reference_sql": COUNT_ORDERS},
    ])
    summary = run_suite(golden, target=shop_db, llm=_script((COUNT_ORDERS, "245")))["summary"]
    assert summary["engine"] == "sqlite"
    assert shop_db.split("/")[-1] in summary["database"]


def test_a_run_that_never_answered_fails_even_with_the_right_sql(shop_db, tmp_path):
    """The other half of the same finding.

    The trace now keeps the SQL a budget-exhausted run executed, which means
    the grader could credit it. It must not: an agent that never commits to an
    answer has not answered, and crediting the query is the same mistake as
    crediting SQL typed into `finish` without running it.
    """
    golden = _golden(tmp_path, [
        {"id": "count_orders", "question": "How many orders?",
         "reference_sql": COUNT_ORDERS},
    ])
    # Runs exactly the reference query, then keeps going until the budget ends.
    llm = ScriptedLLM([
        [("run_sql", {"query": COUNT_ORDERS})],
        [("list_tables", {})],
        [("list_tables", {})],
        [("list_tables", {})],
    ])
    report = run_suite(golden, target=shop_db, llm=llm, max_steps=6)

    case = report["cases"][0]
    assert case["stopped_reason"] == "max_steps"
    assert case["agent_sql"] == COUNT_ORDERS      # recorded, for debugging
    assert case["passed"] is False                # but not credited
    assert "step budget" in case["reason"]
