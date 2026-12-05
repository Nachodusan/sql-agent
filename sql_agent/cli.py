"""Command line entry point."""

from __future__ import annotations

import argparse
import os
import sys

from dotenv import load_dotenv

from sql_agent import db
from sql_agent.adapters import ConfigError


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(
        prog="sql-agent",
        description="Ask a question in plain language; the agent queries the database and shows its work.",
    )
    parser.add_argument("question", nargs="*", help="The question to answer.")
    parser.add_argument(
        "--dsn",
        default=None,
        help="Connection string, e.g. postgresql://user:pw@host/db or "
             "sqlite:///./shop.db. Defaults to $SQL_AGENT_DSN.",
    )
    parser.add_argument(
        "--db",
        dest="db_path",
        default=None,
        help="Path to a SQLite file. Shorthand for --dsn sqlite:///<path>.",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Use the bundled sample database, building it if it is not there yet.",
    )
    parser.add_argument("--model", default=None, help="Override SQL_AGENT_MODEL.")
    parser.add_argument("--max-steps", type=int, default=None, help="Hard cap on steps.")
    parser.add_argument("--json", action="store_true", help="Print the trace as JSON.")
    parser.add_argument("--save", action="store_true", help="Write the trace to traces/.")
    parser.add_argument("--build-db", action="store_true", help="Rebuild the sample database and exit.")
    args = parser.parse_args(argv)

    if args.build_db:
        path = db.build(args.db_path or db.DEFAULT_DB_PATH)
        print(f"built {path}")
        return 0

    question = " ".join(args.question).strip()
    if not question:
        parser.error("give me a question, or use --build-db")

    try:
        target = _target(args)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    from sql_agent.agent import ask  # imported late so --build-db needs no API key

    try:
        trace = ask(
            question,
            dsn=target,
            model=args.model,
            max_steps=args.max_steps,
        )
    except (RuntimeError, ConfigError) as exc:
        # Missing configuration is a user error, not a crash. No traceback.
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        import json
        print(json.dumps(trace.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(trace.render())
        print()
        print(trace.answer or "(no answer)")
        if trace.final_sql:
            print()
            print(trace.final_sql)

    if args.save:
        print(f"\ntrace → {trace.save()}")

    return 0 if trace.stopped_reason in ("finished", "answered_without_finish") else 1


def _target(args: argparse.Namespace) -> str | None:
    """Work out which database the user meant, and refuse to guess.

    `--demo` is the only thing that may create a database, which is the whole
    fix: a mistyped path used to silently build a fictional one and answer
    questions about it.
    """
    given = [name for name, value in
             (("--dsn", args.dsn), ("--db", args.db_path), ("--demo", args.demo))
             if value]
    if len(given) > 1:
        raise ConfigError(f"pick one of {', '.join(given)}, not several")

    if args.demo:
        return str(db.ensure_demo())
    if args.dsn:
        return args.dsn
    if args.db_path:
        return args.db_path
    if os.getenv("SQL_AGENT_DSN"):
        return None            # adapters.resolve reads it
    if (os.getenv("SQL_AGENT_DEMO") or "").strip().lower() in ("1", "true", "yes", "on"):
        return str(db.ensure_demo())
    raise ConfigError(
        "no database configured. Pass --dsn, --db, or --demo for the bundled "
        "sample database; or set SQL_AGENT_DSN."
    )


if __name__ == "__main__":
    sys.exit(main())
