<!-- mcp-name: io.github.nachodusan/sql-agent -->

# sql-agent

[![tests](https://github.com/Nachodusan/sql-agent/actions/workflows/tests.yml/badge.svg)](https://github.com/Nachodusan/sql-agent/actions/workflows/tests.yml)

**What it is.** An MCP server that answers questions about your SQL database in
plain language — SQLite or PostgreSQL — and hands back the SQL it actually ran,
the rows, and a trace of every step with its latency and cost.

**Install it.** `pip install sql-agent`, then point your MCP client at
`sql-agent-mcp` with a `SQL_AGENT_DSN` ([config below](#install-as-an-mcp-server)).

**Why this one.** Every database MCP server will write you a query. This one
has an `evaluate` tool that runs a golden set of *your* questions against
*your* database and tells you how many answers were actually right — because
the failure mode of these things is not an error, it is a confident wrong
number.

---

## Install as an MCP server

```bash
pip install sql-agent                 # SQLite only
pip install "sql-agent[postgres]"     # with PostgreSQL
```

**Claude Desktop** (`claude_desktop_config.json`) and **Cursor**
(`.cursor/mcp.json`) take the same shape:

```json
{
  "mcpServers": {
    "sql-agent": {
      "command": "sql-agent-mcp",
      "env": {
        "SQL_AGENT_DSN": "postgresql://readonly:password@localhost:5432/shop",
        "OPENAI_API_KEY": "sk-…",
        "OPENAI_BASE_URL": "https://api.deepinfra.com/v1/openai",
        "SQL_AGENT_MODEL": "deepseek-ai/DeepSeek-V3"
      }
    }
  }
}
```

**Claude Code**:

```bash
claude mcp add sql-agent \
  --env SQL_AGENT_DSN=postgresql://readonly:password@localhost:5432/shop \
  --env OPENAI_API_KEY=sk-… \
  -- sql-agent-mcp
```

To try it without a database of your own, drop the DSN and use the bundled
sample one — the schema is deliberately awkward, and
[the traps are listed below](#the-database):

```bash
claude mcp add sql-agent -- sql-agent-mcp --demo
```

`OPENAI_API_KEY` is only needed by `ask` and `evaluate`, the two tools that
call a model. `list_tables`, `describe_table` and `run_sql` work without one.

### The tools

| Tool | What it does |
|---|---|
| `ask` | Runs the whole agent loop. Returns the answer, **the SQL that actually executed**, the rows, and the trace. |
| `evaluate` | Runs a golden set against this database. Returns accuracy, every failure with its reason, the tool path and the cost. |
| `list_tables` | Every table with its row count. |
| `describe_table` | Columns, types, foreign keys **and three real rows**. |
| `run_sql` | One read-only `SELECT`, up to 50 rows, or the database's own error text. |

`ask` reports `final_sql` and `claimed_sql` separately, and
`sql_was_executed` tells them apart. That distinction exists because of a real
bug: asked how many orders there were, the agent read the count off
`list_tables` and typed a `SELECT COUNT(*)` into its answer that it had never
run. A client must never quote unexecuted SQL to a user as evidence.

---

## What this project actually found

I built it expecting to demonstrate error recovery: the database is seeded with
traps, `run_sql` hands SQLite's error text back to the model, and there is a
test proving a failed call is followed by a successful one.

**The recovery path never fired.** Across eight questions and two models, the
measured recovery rate is **0%**. Both DeepSeek-V3 and Llama-3.1-8B call
`describe_table` before writing SQL, so neither ever hits `no such column:
total`. The machinery works — the unit tests exercise it — but on this schema,
with these models, it is not what goes wrong.

What goes wrong is worse. The agent writes **valid SQL that returns a plausible
wrong answer**, and then describes it fluently.

### The failure that makes the case

Asked for the top 5 customers by net spend, DeepSeek-V3 produced this:

```sql
JOIN order_items oi ON o.id = oi.order_id
LEFT JOIN refunds r ON o.id = r.order_id
```

Hanging both `order_items` and `refunds` off `orders` fans out the join: each
refund is counted once per line item in its order. `SUM(r.amount_cents)`
over-counts, and net spend is deflated for exactly the customers who bought the
most items.

|  | reference | agent |
|---|---|---|
| 1 | Joaquín Figueroa — 11,104.00 | Joaquín Figueroa — 11,104.00 |
| 2 | Isabella Lagos — 10,584.00 | Isabella Lagos — 10,584.00 |
| 3 | **Paz Cabrera — 8,552.50** | Thiago Rojas — 8,012.00 |
| 4 | **Dante Figueroa — 8,082.00** | Sofía Muñoz — 7,094.00 |
| 5 | Thiago Rojas — 8,012.00 | **Paz Cabrera — 6,841.00** |

The top two are right. The prose was confident. No error, no NULL, no
suspicious zero — just a number that is wrong by $1,711.50 and a customer who
silently drops two places.

Nothing short of running the query and comparing rows catches this.

Llama-3.1-8B failed the same question differently: it filtered
`status = 'completed'` (dropping shipped orders, which nobody asked to exclude),
returned customer IDs instead of names, and used `SUM(r.amount_cents)` without
`COALESCE`, so every customer with no refunds evaluated to NULL and fell out of
the ranking entirely. Same loop, same prompt, a different wrong answer.

The golden set now has a labelled case for each of those three shapes —
`join_fanout`, `missing_group_by`, `nulls_without_coalesce` — because a failure
you have seen once and not written down is a failure you will ship again.

## A real run

```
question: Who are the top 5 customers by how much they actually spent? …

  [1] think             3747 ms  856+18 tok   $0.0002
  [2] list_tables          6 ms  ok   6 tables
  [3] think             5203 ms  1005+88 tok  $0.0003
  [4] describe_table       0 ms  ok   customers: 5 columns
  [5] describe_table       0 ms  ok   orders: 5 columns
  [6] describe_table       0 ms  ok   order_items: 5 columns
  [7] describe_table       0 ms  ok   refunds: 5 columns
  [8] think            45766 ms  2428+523 tok $0.0011
  [9] run_sql              4 ms  ok   5 rows
  [10] think            30060 ms  3105+329 tok $0.0011
  [11] finish               0 ms  ok   answered
```

```
  11 steps · 7 tool calls · 0 recoveries · 84.8s · $0.0027
```

That is the run from the table above — the one with the wrong answer. Eleven
steps, no errors, under three tenths of a cent, and incorrect. This is why the
trace alone is not enough and the grader has to execute.

## The database

The bundled sample database is shaped like a real operational schema rather
than a tutorial one, so that guessing is punished:

| Trap | What a guessing agent does | What it has to do |
|---|---|---|
| `orders` has **no total column** | `SELECT total FROM orders` → `no such column` | join `order_items`, sum `quantity * unit_price_cents` |
| Money is **INTEGER cents** | reports `78900` as a dollar figure | divide by `100.0` |
| `unit_price_cents` ≠ `products.list_price_cents` | joins to today's catalogue price | use the price actually paid |
| `status` includes `cancelled` | counts cancelled orders as revenue | filter them out |
| `refunds` is its own table | reports gross as net | subtract, **without fanning out the join** |
| `support_tickets` | joins it for no reason | ignore it |

A test asserts `orders` never grows a `total` column, because the day it does,
the trap becomes theatre. Seeding is deterministic, so the golden answers hold
across machines.

It is built only when you ask for it — `--demo`, `SQL_AGENT_DEMO=1` or
`--build-db`. That used to be automatic whenever the path did not exist, which
meant a typo in a path produced a working agent confidently answering questions
about data the user had never seen.

## Your own database

One connection string, in `SQL_AGENT_DSN` or `--dsn`:

```bash
SQL_AGENT_DSN=sqlite:///./shop.db
SQL_AGENT_DSN=postgresql://readonly:password@localhost:5432/shop
```

A path with no scheme is read as SQLite. MySQL says so rather than failing
obscurely: engines live in [`sql_agent/adapters.py`](sql_agent/adapters.py)
behind one small interface — connect, list, describe, select — so adding one is
a subclass and a line in `_ADAPTERS`, with no change to the tools the agent
calls.

**On PostgreSQL, give it a role that only has `SELECT`.** The server already
opens every connection with `default_transaction_read_only=on`, runs each
statement in a `READ ONLY` transaction and sets a `statement_timeout`:

```sql
CREATE ROLE sql_agent LOGIN PASSWORD '…';
GRANT CONNECT ON DATABASE shop TO sql_agent;
GRANT USAGE ON SCHEMA public TO sql_agent;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO sql_agent;
```

Those three rails stop a mistake. The role is what stops everything else, and
it does not depend on this code being correct.

One difference worth knowing: on PostgreSQL `list_tables` reports the planner's
row estimate, marked `rows_estimated`, instead of `count(*)` per table.
`list_tables` is meant to be the cheapest way to orient, and counting every row
of every table would blow the statement timeout on the agent's first call.
`describe_table` still returns three real rows on both engines.

## How it works

```
START → think → (tool calls?) → act → think → … → END
```

A LangGraph state machine with two nodes. `think` asks the model what to do
next; `act` runs it and writes the result back as an observation.

**Tools never raise.** A failing tool returns `{"ok": false, "error": ...}`. An
exception ends the run; a returned error is something the agent can act on.

**`describe_table` returns sample rows, not just types.** `INTEGER` does not
tell you a column holds cents. `18900` does.

**The loop is bounded** by `SQL_AGENT_MAX_STEPS`, enforced in the graph rather
than requested in the prompt. The failure mode of an unbounded agent is not a
wrong answer, it is a bill.

### Two barriers, not one

The connection is read-only — `mode=ro` on SQLite, a `READ ONLY` transaction
with a timeout on PostgreSQL. That is the first barrier, and the one that holds
if everything above it is wrong.

The second is [`sql_agent/sqlguard.py`](sql_agent/sqlguard.py), which parses
the statement with sqlglot in the dialect it is headed for and accepts exactly
one query: a `SELECT`, a set operation, or a parenthesised one, with no write,
`ATTACH`, `PRAGMA`, `SET`, `COPY` or row lock anywhere in the tree.

It used to be a regular expression over a list of forbidden words, which was
wrong in both directions. It rejected valid work:

```sql
SELECT replace(name, 'a', 'b') FROM products   -- the word REPLACE
SELECT * FROM logs WHERE body LIKE '%create%'  -- the word CREATE
SELECT created_at FROM orders                  -- \b did not save it either
```

and a word-list cannot tell where in a statement a word sits, so it had no
answer for a second statement after a semicolon, or for a write hidden in a
CTE — `WITH d AS (DELETE FROM orders RETURNING id) SELECT * FROM d` is a delete
that begins with the letters W-I-T-H, and PostgreSQL really runs it. Parsing
catches both. [Its tests](tests/test_sqlguard.py) are half false positives and
half those.

*A parser is not a security boundary either.* `pg_read_file`, a hostile
function in a user's own schema, and anything else a `SELECT` can legally reach
are the role's problem, not the parser's.

## Evaluation

```bash
python evals/run_eval.py --demo --json report.json
python evals/run_eval.py --dsn postgresql://… --golden my_questions.yaml
```

Thirty-four cases in [`evals/golden.yaml`](evals/golden.yaml), each with a
reference query written by hand, **executed to verify it**, and labelled with
the traps it tests — twenty-six distinct ones, including join fan-out, a
missing `GROUP BY`, `SUM` over a `LEFT JOIN` with no `COALESCE`, and date
filters where the boundary is the whole question.

**Grading compares result sets, not text.** Not the prose, and not the SQL
string either — two correct queries rarely look alike, so grading the text
mostly measures style. The agent's final query and the reference both run
against the same database.

Three rules, each of which cost a round of false failures to learn:

- **Row order is compared only when the question asked for one.** Cases carry
  `ordered: true` when the ranking is the answer.
- **Extra columns are allowed.** Asking for `name, spend` and getting back
  `id, name, gross, refunds, spend` is cosmetic.
- **A case with tied values at the cut is never graded on order**, however much
  the question reads like a ranking. Two equally correct queries break a tie
  differently, and failing one of them measures the grader's `ORDER BY`. Every
  ordered case was checked for ties by running it.

The first version of this harness had none of them and reported **3/8**. Two of
those failures were correct answers returned in a different row order, on
questions that never specified one, and a third was an ambiguous question —
*"what share"* got `0.1553` against a reference of `15.53`, and both readings
are defensible. The real number was 6/8. A grader that can be wrong about the
agent needs [its own tests](tests/test_eval_matching.py).

That ambiguous question is now a case in its own right. Four cases are marked
`ambiguous: true`, each carrying the reading its reference encodes, and they
are reported apart from the headline accuracy: a question with two defensible
answers measures the question at least as much as the agent, and averaging it
in hides both.

Reported per run, alongside accuracy: recovery rate, average steps, cost per
question, and the **tool path** — which tools in what order. An agent that
reaches the right number in nine confused steps and one that does it in three
are not the same agent, and only one of them is affordable.

Point `--golden` at your own file to grade the agent on your own questions
against your own database. The `evaluate` MCP tool takes the same path.

### Current numbers — 8-case set

DeepSeek-V3 via DeepInfra, on the **original eight cases**:

| | |
|---|---|
| accuracy | **6/8** |
| recovery rate | **0%** |
| avg steps | 8.8 |
| total cost | $0.0136 |
| failures | 1 join fan-out, 1 missing `GROUP BY` |

The `price_drift` failure is the other silent one: the agent omitted the
`GROUP BY` and returned the same product once per order line until it hit the
50-row cap.

> These numbers are from the 8-case set, and the system prompt has changed
> since (it no longer asserts that money is in cents, because that was a fact
> about *this* sample database being told to an agent pointed at somebody
> else's). **The 34-case set has not been run against a paid model yet.** It
> will be measured, not estimated, and this table will say which set it came
> from.

## Evaluated from the outside

[agent-evals](https://github.com/Nachodusan/agent-evals) runs this agent's own
golden set three times per case and checks the trajectory, not just the answer.
It found two bugs this harness could not:

- **The agent reported SQL it never executed.** Asked how many orders there
  were, it read the count off `list_tables` and typed a `SELECT COUNT(*)` into
  its final answer. The outcome grader scored it correct, on fabricated
  evidence. `final_sql` now only ever holds SQL that actually ran; what the
  model claimed is kept separately as `claimed_sql`.
- **Malformed tool arguments crashed the run.** Llama-3.1-8B sends `arguments`
  as a JSON array where the schema asks for an object; the parsed list reached
  `.get()` and the whole attempt died. Six of its twenty-four attempts were
  crashes scored as model failures. They now come back as a tool error the
  model can correct.

That evaluation also disagrees with the number above: three runs per case put
this agent at **4/8 strict**, not 6/8. One of the passing cases was a coin
flip.

## From the command line

Python ≥ 3.11 and any OpenAI-compatible endpoint.

```bash
git clone https://github.com/Nachodusan/sql-agent
cd sql-agent
uv venv && uv pip install ".[dev,postgres]"    # or: pip install ".[dev,postgres]"

cp .env.example .env                           # add your key and your DSN
python -m sql_agent.cli --build-db             # generate the sample database

python -m sql_agent.cli --demo "how many orders came through each channel in Q1?"
python -m sql_agent.cli --dsn postgresql://… "top 5 customers by spend" --save
```

`--save` writes the full trace to `traces/<run-id>.json`. There is no default
database: pass `--dsn`, `--db` or `--demo`, or set `SQL_AGENT_DSN`. Picking the
wrong database is a mistake worth catching before the first token is spent.

> Editable installs (`pip install -e`) rely on `.pth` files, which Python 3.15
> no longer processes. The flat layout does not need one — running from the
> repository root works.

### Tests

```bash
pytest
```

All offline, no network, no API keys, no services. The agent tests drive the
loop with a **scripted model** replaying fixed turns, and `conftest.py` strips
the model credentials out of the environment for every test, so a test that
forgets to inject a scripted model fails loudly instead of quietly billing
whoever ran it. (That guard exists because a smoke test picked up a real key
from a local `.env` and asked DeepSeek-V3 a question nobody meant to pay for.)

Testing against a live model tests the model; these test the loop, the
statement guard, the adapters, the grader and the MCP server's tool contract.

The PostgreSQL adapter tests need PostgreSQL, so they are skipped unless you
opt in with a throwaway database:

```bash
SQL_AGENT_TEST_PG_DSN=postgresql:///sql_agent_test pytest
```

They create and drop a schema of their own. A suite that needs a service is a
suite that fails for the wrong reasons, which is why it is not the default.

## Publishing

[`server.json`](server.json) is the official MCP registry manifest, validated
against the published `2025-12-11` schema. [`smithery.yaml`](smithery.yaml) and
[`Dockerfile`](Dockerfile) are for container hosts, which cannot speak stdio —
`sql-agent-mcp --transport streamable-http` serves on `$PORT`.

The Smithery file carries a caveat in its own comments: their documentation was
unreachable when it was written, so its shape follows Python servers currently
published there and two details want checking first. `server.json` is the one
that was verified.

## What this is not

- **Not a text-to-SQL benchmark entry.** It is a working loop with honest
  instrumentation and a golden set that executes.
- **Not a substitute for a read-only database role.** A read-only connection
  and a parser are two barriers against a mistake, not against an attacker.
- **Not a recovery demo, as it turns out.** The recovery path is implemented
  and tested, and measured at 0% on this schema with these models. Reporting
  that is more useful than engineering a run that trips it.

## Licence

[MIT](LICENSE).
