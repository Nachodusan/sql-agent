"""Run a golden set and report, with no printing.

Scoring compares *result sets*, not text. The agent's final SQL and the
reference SQL both run against the same database; the case passes when they
return the same rows. Two correct queries almost never look alike, so grading
the SQL string would mostly measure style.

Alongside correctness it reports the things that decide whether an agent is
deployable: how many steps it took, how often it had to recover, how long it
took and what it cost.

This module is the engine. `evals/run_eval.py` is the command line around it
and `sql_agent.mcp_server` exposes it as an MCP tool, which is why nothing here
writes to stdout: an MCP server that prints on stdout corrupts its own
protocol.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import yaml

from sql_agent import sqlguard
from sql_agent.adapters import Adapter, ConfigError, QueryError, resolve
from sql_agent.tools import Tools

#: The grader runs queries itself, uncapped by the agent's 50-row view, but
#: not without a ceiling: a golden file is a file, and files have mistakes.
EVAL_MAX_ROWS = 10_000

def _default_golden() -> Path:
    """The bundled golden set, in a checkout or installed from a wheel.

    The file lives at evals/golden.yaml in the repository, and the wheel
    force-includes a copy at sql_agent/data/golden.yaml, so there is one
    source of truth and `evaluate` with no arguments works either way.
    """
    packaged = Path(__file__).with_name("data") / "golden.yaml"
    if packaged.exists():
        return packaged
    return Path(__file__).resolve().parents[1] / "evals" / "golden.yaml"


DEFAULT_GOLDEN = _default_golden()

__all__ = [
    "load_cases",
    "matches",
    "normalise",
    "run_suite",
    "DEFAULT_GOLDEN",
    "EVAL_MAX_ROWS",
]


# --------------------------------------------------------------------------
# grading


def normalise(rows: list[dict[str, Any]] | list[tuple]) -> list[tuple]:
    """Compare by value, tolerating column aliases and float noise."""
    out = []
    for row in rows:
        values = row.values() if isinstance(row, dict) else row
        out.append(tuple(
            round(v, 2) if isinstance(v, float) else v for v in values
        ))
    return out


def _contains_in_order(haystack: tuple, needle: tuple) -> bool:
    """Is `needle` a subsequence of `haystack`?

    The agent is free to select more columns than the reference does. Asking
    for `name, spend` and getting back `id, name, gross, refunds, spend` is a
    cosmetic difference, not a wrong answer.
    """
    it = iter(haystack)
    return all(any(value == h for h in it) for value in needle)


def matches(expected: list[tuple], actual: list[tuple], *, ordered: bool) -> bool:
    """Does the agent's result carry the reference's answer?

    Two rules that cost a round of false failures to learn:

    * **Row order is only compared when the question asked for an order.**
      "Revenue per category" has no canonical order, so grading on it measures
      nothing. "Top 5 customers" does, so there it is part of the answer.
    * **Extra columns are allowed.** Only the reference's values have to be
      present, in order, within each row.
    """
    if len(expected) != len(actual):
        return False
    if ordered:
        return all(_contains_in_order(a, e) for e, a in zip(expected, actual))
    remaining = list(actual)
    for row in expected:
        for i, candidate in enumerate(remaining):
            if _contains_in_order(candidate, row):
                remaining.pop(i)
                break
        else:
            return False
    return True


# --------------------------------------------------------------------------
# cases


def load_cases(path: Path | str | None = None) -> list[dict[str, Any]]:
    """Read a golden file and check its shape before anything runs.

    A broken golden file should fail here, with the case id in the message,
    rather than halfway through a paid evaluation.
    """
    path = Path(path) if path else DEFAULT_GOLDEN
    if not path.exists():
        raise ConfigError(f"no golden set at {path}")
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from exc

    if not isinstance(loaded, list) or not loaded:
        raise ConfigError(f"{path} should be a non-empty list of cases")

    seen: set[str] = set()
    for i, case in enumerate(loaded, start=1):
        if not isinstance(case, dict):
            raise ConfigError(f"{path}: case {i} is not a mapping")
        for key in ("id", "question", "reference_sql"):
            if not str(case.get(key) or "").strip():
                raise ConfigError(f"{path}: case {i} has no {key}")
        if case["id"] in seen:
            raise ConfigError(f"{path}: duplicate case id {case['id']!r}")
        seen.add(case["id"])
    return loaded


# --------------------------------------------------------------------------
# running


def _run_query(adapter: Adapter, query: str) -> tuple[list[tuple] | None, str | None]:
    """Run one query for grading. Returns (rows, error)."""
    refused = sqlguard.check(query, dialect=adapter.dialect)
    if refused:
        # Holds for the reference queries too. A golden file is input, and the
        # grader executes what it finds there, so it gets the same guard the
        # agent does.
        return None, refused
    try:
        return normalise(adapter.select(query, EVAL_MAX_ROWS)), None
    except (QueryError, ConfigError) as exc:
        return None, str(exc)
    except Exception as exc:  # pragma: no cover - defensive
        return None, f"{type(exc).__name__}: {exc}"


def run_suite(
    golden_path: Path | str | None = None,
    *,
    target: str | Path | None = None,
    only: str | None = None,
    timeout_s: float = 5.0,
    max_steps: int | None = None,
    model: str | None = None,
    llm: Any = None,
    on_case: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Run every case and return the report. Never prints.

    `on_case` is called with each case's result as it lands, which is how the
    command line shows progress without this module knowing about a terminal.
    """
    from sql_agent.agent import ask
    from sql_agent.llm import LLM

    cases = load_cases(golden_path)
    if only:
        cases = [c for c in cases if c["id"] == only]
        if not cases:
            raise ConfigError(f"no case with id {only!r}")

    adapter = resolve(target, timeout_s=timeout_s)
    adapter.check()
    tools = Tools(adapter=adapter, timeout_s=timeout_s)
    # One model client for the whole suite, built before any case runs: a
    # missing API key should stop the run now, not three cases in.
    llm = llm or LLM(model)

    results: list[dict[str, Any]] = []
    for case in cases:
        expected, ref_error = _run_query(adapter, case["reference_sql"])
        if ref_error is not None:
            result = {
                "id": case["id"],
                "question": case["question"],
                "traps": case.get("traps", []),
                "ambiguous": bool(case.get("ambiguous", False)),
                "passed": False,
                "reason": f"the reference query itself is broken — {ref_error}",
                "bad_reference": True,
            }
            results.append(result)
            if on_case:
                on_case(result)
            continue

        trace = ask(
            case["question"],
            tools=tools,
            model=model,
            max_steps=max_steps,
            llm=llm,
        )

        actual, agent_error = None, "the agent produced no SQL that ran"
        if trace.final_sql:
            actual, agent_error = _run_query(adapter, trace.final_sql)

        ordered = bool(case.get("ordered", False))
        passed = actual is not None and matches(expected, actual, ordered=ordered)

        # A run that spent its step budget without ever answering does not get
        # credit for the last query it happened to execute. It may well have
        # been the right one — three cases in the first 34-case run got that
        # far — but an agent that never commits to an answer has not answered,
        # and crediting the query would be the same mistake as crediting SQL
        # the model typed into `finish` without running it.
        if trace.stopped_reason == "max_steps" and not trace.answer:
            passed = False
            agent_error = (
                f"stopped on the step budget ({len(trace.steps)} steps) without "
                "answering"
            )

        result = {
            "id": case["id"],
            "question": case["question"],
            "traps": case.get("traps", []),
            "ambiguous": bool(case.get("ambiguous", False)),
            "passed": passed,
            "reason": None if passed else (agent_error or "result mismatch"),
            "steps": len(trace.steps),
            "tool_path": trace.tool_path,
            "recoveries": trace.recoveries,
            "latency_ms": trace.latency_ms,
            "cost_usd": trace.cost_usd,
            "stopped_reason": trace.stopped_reason,
            "agent_sql": trace.final_sql,
            "claimed_sql": trace.claimed_sql,
            "sql_was_executed": bool(trace.final_sql),
            "expected_rows": len(expected),
            "actual_rows": None if actual is None else len(actual),
        }
        results.append(result)
        if on_case:
            on_case(result)

    return {
        "summary": _summarise(results, adapter=adapter, golden_path=golden_path),
        "cases": results,
        "failures": [
            {
                "id": r["id"],
                "question": r["question"],
                "reason": r["reason"],
                "traps": r["traps"],
                "ambiguous": r["ambiguous"],
                "agent_sql": r.get("agent_sql"),
                "tool_path": r.get("tool_path"),
            }
            for r in results if not r["passed"]
        ],
    }


def _summarise(
    results: list[dict[str, Any]],
    *,
    adapter: Adapter,
    golden_path: Path | str | None,
) -> dict[str, Any]:
    total = len(results)
    passed = sum(1 for r in results if r["passed"])
    graded = [r for r in results if not r.get("bad_reference")]

    def mean(key: str) -> float:
        values = [r.get(key, 0) or 0 for r in graded]
        return round(sum(values) / len(values), 1) if values else 0.0

    # Ambiguous cases are reported apart from the headline number. A question
    # with two defensible readings says less about the agent than about the
    # question, and burying it in the accuracy hides both.
    ambiguous = [r for r in results if r["ambiguous"]]
    unambiguous = [r for r in results if not r["ambiguous"]]

    return {
        "engine": adapter.name,
        "database": adapter.label,
        "golden_path": str(golden_path or DEFAULT_GOLDEN),
        "passed": passed,
        "total": total,
        "accuracy": round(passed / total, 3) if total else 0.0,
        "accuracy_unambiguous": (
            round(sum(1 for r in unambiguous if r["passed"]) / len(unambiguous), 3)
            if unambiguous else 0.0
        ),
        "unambiguous_total": len(unambiguous),
        "ambiguous_total": len(ambiguous),
        "ambiguous_passed": sum(1 for r in ambiguous if r["passed"]),
        "recovery_rate": round(
            sum(1 for r in graded if r.get("recoveries", 0) > 0) / len(graded), 3
        ) if graded else 0.0,
        "avg_steps": mean("steps"),
        "total_cost_usd": round(sum(r.get("cost_usd", 0) or 0 for r in results), 4),
        "total_latency_ms": sum(r.get("latency_ms", 0) or 0 for r in results),
        "broken_references": sum(1 for r in results if r.get("bad_reference")),
    }
