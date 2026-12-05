# Changelog

Notable changes to this project. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the versions follow
[Semantic Versioning](https://semver.org/).

## [0.2.0] - 2026-12-04

The first release published to PyPI, as `sql-agent-mcp`, and to the MCP
registry, as `io.github.Nachodusan/sql-agent`.

### Added

- **MCP server.** `sql-agent-mcp` serves five tools over stdio, and over
  streamable HTTP for container hosts: `ask`, `evaluate`, `list_tables`,
  `describe_table` and `run_sql`.
- **`ask` reports the SQL that actually executed.** `final_sql` only ever holds
  a query that ran; whatever the model typed into its answer is kept apart as
  `claimed_sql`, and `sql_was_executed` tells the two cases apart.
- **`evaluate`** runs a golden set against the connected database and returns
  accuracy, every failure with its reason, the tool path and the cost. It grades
  by executing the agent's SQL and comparing result sets with a hand-written
  reference.
- **PostgreSQL**, alongside SQLite, behind one connection string in
  `SQL_AGENT_DSN` or `--dsn`. PostgreSQL connections are read-only three ways:
  `default_transaction_read_only`, a `READ ONLY` transaction and a
  `statement_timeout`. Install the driver with `sql-agent-mcp[postgres]`.
- **An adapter layer** (`sql_agent.adapters`), so another engine is a subclass
  and one registry entry rather than a change to the tools.
- **`--demo`** and `SQL_AGENT_DEMO=1`, to use the bundled sample database.
- **A golden set of 34 cases** over 26 labelled traps, up from 8. Every
  reference query was executed. Four cases are marked ambiguous and reported
  apart from the headline accuracy.
- `evaluate` and `run_eval.py` accept your own golden file and your own
  database.

### Changed

- **The statement guard parses instead of matching words.** The regular
  expression it replaces rejected valid queries — `SELECT replace(name, 'a',
  'b')`, any string containing `create` — and could not see a second statement
  after a semicolon or a write inside a CTE. `sql_agent.sqlguard` accepts
  exactly one read-only query, parsed with sqlglot in the target dialect.
- **The system prompt names the engine** it is pointed at and no longer asserts
  that money is stored in cents, which was a fact about the sample database.
  Results from before this change are not comparable with results after it.
- **There is no default database.** Pass `--dsn`, `--db` or `--demo`, or set
  `SQL_AGENT_DSN`.
- The distribution is named `sql-agent-mcp`. The import package is still
  `sql_agent` and the commands are still `sql-agent` and `sql-agent-mcp`.

### Fixed

- **The sample database is no longer built behind your back.** Connecting to a
  path that did not exist used to create the sample database there, so a typo
  produced an agent answering questions about fictional data. A path or DSN
  that does not resolve is now an error.
- **A run that hits the step budget keeps the SQL it ran.** The `max_steps`
  exit never recorded `final_sql`, so such a run was reported as having
  produced no SQL while its own step list showed a successful query. It is
  still graded as a failure, with the true reason.
- Installed from a wheel, `--demo` wrote the sample database into
  `site-packages`. It now goes to the user data directory.
- Installed from a wheel, `evaluate` with no arguments could not find the
  bundled golden set.

### Measured

DeepSeek-V3 on the 34-case set, sample database, one run per case: 18/34
overall and 17/30 on the unambiguous cases, for $0.0679. Eleven of the thirteen
unambiguous failures are valid SQL returning a plausible wrong number. A second
run with a 20-step budget scored 20/34; four cases changed result between the
two runs, and the larger budget rescued none of the three that had run out.

## [0.1.0]

Never published. The agent loop as a LangGraph state machine, four tools over a
single SQLite file, per-step tracing with latency and cost, and an 8-case
golden set graded on result sets.

[0.2.0]: https://github.com/Nachodusan/sql-agent/releases/tag/v0.2.0
