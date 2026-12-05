"""Run the golden set and report.

The grading lives in `sql_agent.evaluate`, so the same code backs this command,
the `evaluate` MCP tool and the tests. This file is the terminal: argument
parsing, a line per case, and a summary.

    python evals/run_eval.py --demo                      # the sample database
    python evals/run_eval.py --dsn postgresql://…        # your own
    python evals/run_eval.py --demo --only top_customers_net
    python evals/run_eval.py --demo --json report.json

Running the whole set calls a model once per step of every case, so it costs
real money. There is no default database on purpose: --demo or --dsn, every
time.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sql_agent import db                                   # noqa: E402
from sql_agent.adapters import ConfigError                 # noqa: E402
from sql_agent.evaluate import (                           # noqa: E402,F401
    DEFAULT_GOLDEN,
    load_cases,
    matches,
    normalise,
    run_suite,
)

GOLDEN = DEFAULT_GOLDEN


def _print_case(case: dict) -> None:
    mark = "✓" if case["passed"] else "✗"
    flag = " ?" if case["ambiguous"] else "  "
    if case.get("bad_reference"):
        print(f"✗ {case['id']:<26}{flag} {case['reason']}")
        return
    print(
        f"{mark} {case['id']:<26}{flag} "
        f"{case['steps']:>2} steps  {case['recoveries']} rec  "
        f"{case['latency_ms'] / 1000:>5.1f}s  ${case['cost_usd']:.4f}"
        + ("" if case["passed"] else f"   → {case['reason']}")
    )


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(prog="run_eval")
    parser.add_argument("--dsn", default=None, help="Connection string to evaluate against.")
    parser.add_argument("--db", dest="db_path", default=None, help="Path to a SQLite file.")
    parser.add_argument("--demo", action="store_true", help="Use the bundled sample database.")
    parser.add_argument("--golden", default=None, help=f"Golden set to run. Default: {GOLDEN}")
    parser.add_argument("--only", default=None, help="Run a single case by id.")
    parser.add_argument("--model", default=None, help="Override SQL_AGENT_MODEL.")
    parser.add_argument("--json", dest="json_out", default=None, help="Write the report here.")
    args = parser.parse_args(argv)

    target = args.dsn or args.db_path
    if args.demo:
        target = str(db.ensure_demo())

    try:
        report = run_suite(
            args.golden,
            target=target,
            only=args.only,
            model=args.model,
            on_case=_print_case,
        )
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    summary = report["summary"]
    print()
    print(
        f"  {summary['passed']}/{summary['total']} correct · "
        f"{summary['recovery_rate'] * 100:.0f}% of runs needed a recovery · "
        f"{summary['avg_steps']} steps avg · ${summary['total_cost_usd']:.4f} total"
    )
    if summary["ambiguous_total"]:
        print(
            f"  {summary['ambiguous_passed']}/{summary['ambiguous_total']} of the "
            f"ambiguous cases matched the reference reading; "
            f"{summary['accuracy_unambiguous'] * 100:.0f}% on the "
            f"{summary['unambiguous_total']} that have one right answer"
        )
    print(f"  against {summary['database']} ({summary['engine']})")

    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        print(f"  report → {args.json_out}")

    return 0 if summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
