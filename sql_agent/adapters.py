"""Database adapters behind one connection string.

Everything engine-specific lives here: how to connect read-only, how to list
tables, how to describe one, and which sqlglot dialect the statement guard
should parse with. `tools.py` knows none of it, so adding MySQL means adding a
class and one line in `_ADAPTERS` — not touching the tools the agent calls.

The connection string comes from `SQL_AGENT_DSN`:

    sqlite:///./shop.db                  relative path
    sqlite:////var/data/shop.db          absolute path
    ./shop.db                            a bare path is read as SQLite
    postgresql://user:pw@host:5432/db    libpq URL, also postgres://

Every adapter opens the database read-only. On PostgreSQL that means a READ
ONLY transaction and a `statement_timeout`, which is a property of the
connection rather than of the SQL we send — the statement guard in
`sqlguard.py` is the second barrier, not the first.

Connections are opened per call and closed again. An MCP server is long-lived
and a cached connection would eventually be a stale one; reconnecting costs a
few milliseconds and removes a whole class of bug.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import os
import sqlite3
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

__all__ = [
    "Adapter",
    "ConfigError",
    "QueryError",
    "SQLiteAdapter",
    "PostgresAdapter",
    "resolve",
    "describe_dsn",
]


class ConfigError(RuntimeError):
    """The connection string, or what it points at, is unusable.

    Always a user-fixable mistake: a typo in the DSN, a database file that is
    not there, an engine we do not speak yet. Reported as an error, never
    papered over by creating something.
    """


class QueryError(RuntimeError):
    """The database refused the query. Carries the database's own wording.

    The agent reads this string. `no such column: total` is the single most
    useful thing a database can say to an agent, so it is passed through
    untouched rather than wrapped in our own prose.
    """


# --------------------------------------------------------------------------
# value coercion


def _jsonable(value: Any) -> Any:
    """Make one cell safe to put in a tool result.

    SQLite hands back str/int/float/bytes/None. A real PostgreSQL database
    hands back `Decimal`, `date`, `datetime`, `UUID`, `timedelta` and more, and
    those have to survive both JSON serialisation and the eval grader's
    comparison. Decimals become floats on purpose: the grader rounds floats to
    two places, so money compares the way a person would compare it.
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, _dt.timedelta):
        return value.total_seconds()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(value))} bytes>"
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    return str(value)


# --------------------------------------------------------------------------
# base


class Adapter:
    """What the tools are allowed to assume about a database.

    A subclass owns its own connection, its own catalogue queries and its own
    read-only enforcement. It must raise `QueryError` for anything the database
    itself rejected, and `ConfigError` for anything the user has to fix.
    """

    name: str = ""           # "sqlite" | "postgresql"
    dialect: str = ""        # sqlglot dialect name
    read_only_note: str = "" # one line, for the describe output

    def __init__(self, dsn: str, *, timeout_s: float = 5.0):
        self.dsn = dsn
        self.timeout_s = timeout_s

    # -- identity --------------------------------------------------------
    @property
    def label(self) -> str:
        """Safe to show a user: never contains a password."""
        raise NotImplementedError

    # -- catalogue -------------------------------------------------------
    def table_names(self) -> list[str]:
        raise NotImplementedError

    def tables(self) -> list[dict[str, Any]]:
        """`[{"table": name, "rows": n}]`, one entry per base table."""
        raise NotImplementedError

    def describe(self, table: str) -> dict[str, Any] | None:
        """Columns, foreign keys and three real rows. `None` if no such table.

        The sample rows are the point. `INTEGER` does not tell you a column
        holds cents; `18900` does.
        """
        raise NotImplementedError

    # -- queries ---------------------------------------------------------
    def select(self, sql: str, limit: int) -> list[dict[str, Any]]:
        """Run one already-validated read-only statement.

        Returns at most `limit` rows. Raises `QueryError` with the database's
        own message if the database rejected it.
        """
        raise NotImplementedError

    def check(self) -> None:
        """Raise `ConfigError` if the database cannot be reached at all."""
        raise NotImplementedError


# --------------------------------------------------------------------------
# SQLite


class SQLiteAdapter(Adapter):
    name = "sqlite"
    dialect = "sqlite"
    read_only_note = "opened with mode=ro; the connection itself cannot write"

    def __init__(self, dsn: str, *, timeout_s: float = 5.0):
        super().__init__(dsn, timeout_s=timeout_s)
        self.path = _sqlite_path(dsn)

    @property
    def label(self) -> str:
        return f"sqlite:{self.path}"

    # -- connection ------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        if not self.path.exists():
            raise ConfigError(
                f"no SQLite database at {self.path}. "
                "Point SQL_AGENT_DSN at an existing file, or pass --demo "
                "(or set SQL_AGENT_DEMO=1) to build the bundled sample database."
            )
        if self.path.is_dir():
            raise ConfigError(f"{self.path} is a directory, not a SQLite database")
        try:
            conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True,
                                   timeout=self.timeout_s)
        except sqlite3.Error as exc:
            raise ConfigError(f"could not open {self.path}: {exc}") from exc
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {int(self.timeout_s * 1000)}")
        return conn

    def check(self) -> None:
        self._connect().close()

    # -- catalogue -------------------------------------------------------
    _TABLES = (
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )

    def table_names(self) -> list[str]:
        conn = self._connect()
        try:
            return [r[0] for r in conn.execute(self._TABLES)]
        finally:
            conn.close()

    def tables(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            names = [r[0] for r in conn.execute(self._TABLES)]
            return [
                {
                    "table": n,
                    # Identifier comes from sqlite_master, not from the model.
                    "rows": conn.execute(f'SELECT count(*) FROM "{n}"').fetchone()[0],
                }
                for n in names
            ]
        finally:
            conn.close()

    def describe(self, table: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            exists = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (table,),
            ).fetchone()
            if not exists:
                return None
            real = exists[0]
            columns = [
                {
                    "name": r["name"],
                    "type": r["type"],
                    "notnull": bool(r["notnull"]),
                    "pk": bool(r["pk"]),
                }
                for r in conn.execute(f'PRAGMA table_info("{real}")')
            ]
            foreign_keys = [
                {"column": r["from"], "references": f"{r['table']}.{r['to']}"}
                for r in conn.execute(f'PRAGMA foreign_key_list("{real}")')
            ]
            sample = [
                {k: _jsonable(v) for k, v in dict(r).items()}
                for r in conn.execute(f'SELECT * FROM "{real}" LIMIT 3')
            ]
            return {
                "table": real,
                "columns": columns,
                "foreign_keys": foreign_keys,
                "sample_rows": sample,
            }
        finally:
            conn.close()

    # -- queries ---------------------------------------------------------
    def select(self, sql: str, limit: int) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            cur = conn.execute(sql)
            return [
                {k: _jsonable(v) for k, v in dict(r).items()}
                for r in cur.fetchmany(limit)
            ]
        except sqlite3.Error as exc:
            # Keep SQLite's own wording; the agent is expected to read it.
            raise QueryError(str(exc)) from exc
        finally:
            conn.close()


def _sqlite_path(dsn: str) -> Path:
    """Turn a SQLite DSN or a bare filesystem path into a Path."""
    if "://" not in dsn:
        return Path(dsn).expanduser()
    parsed = urlparse(dsn)
    # sqlite:///rel/path  → netloc "", path "/rel/path"
    # sqlite:////abs/path → netloc "", path "//abs/path"
    raw = unquote(parsed.path)
    if parsed.netloc and parsed.netloc not in ("", "localhost"):
        raise ConfigError(
            f"SQLite DSNs have no host; got {parsed.netloc!r}. "
            "Write sqlite:///relative/path.db or sqlite:////absolute/path.db"
        )
    if raw.startswith("//"):
        return Path(raw[1:])
    if raw.startswith("/"):
        return Path(raw[1:]).expanduser()
    if not raw:
        raise ConfigError(
            "SQLite DSN has no path. Write sqlite:///relative/path.db "
            "or sqlite:////absolute/path.db"
        )
    return Path(raw).expanduser()


# --------------------------------------------------------------------------
# PostgreSQL


class PostgresAdapter(Adapter):
    name = "postgresql"
    dialect = "postgres"
    read_only_note = (
        "every statement runs in a READ ONLY transaction with a statement_timeout; "
        "use a database role that only has SELECT"
    )

    # Schemas that belong to the server, not to the user's data.
    _SYSTEM_SCHEMAS = ("pg_catalog", "information_schema", "pg_toast")

    def __init__(self, dsn: str, *, timeout_s: float = 5.0):
        super().__init__(dsn, timeout_s=timeout_s)
        self._psycopg = _import_psycopg()

    @property
    def label(self) -> str:
        parsed = urlparse(self.dsn)
        host = parsed.hostname or "localhost"
        port = f":{parsed.port}" if parsed.port else ""
        database = (parsed.path or "/").lstrip("/") or "?"
        return f"postgresql://{host}{port}/{database}"

    # -- connection ------------------------------------------------------
    def _connect(self):
        """Open a connection that cannot write and cannot run forever.

        Three separate things say read-only here, and that is deliberate:

        * `default_transaction_read_only=on` is set on the connection, so it
          holds even for a transaction psycopg did not open.
        * `read_only = True` makes psycopg emit `BEGIN ... READ ONLY`.
        * `statement_timeout` bounds any single statement.

        None of it replaces giving the agent a database role that only has
        SELECT. It is what stops a mistake, not what stops an attacker.
        """
        psycopg = self._psycopg
        timeout_ms = max(int(self.timeout_s * 1000), 1)
        options = (
            f"-c default_transaction_read_only=on "
            f"-c statement_timeout={timeout_ms} "
            f"-c idle_in_transaction_session_timeout={timeout_ms * 4}"
        )
        try:
            conn = psycopg.connect(
                self.dsn,
                options=options,
                connect_timeout=max(int(self.timeout_s), 3),
                row_factory=psycopg.rows.dict_row,
            )
        except psycopg.OperationalError as exc:
            raise ConfigError(
                f"could not connect to {self.label}: {str(exc).strip()}"
            ) from exc
        conn.read_only = True
        return conn

    def check(self) -> None:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
        finally:
            conn.close()

    def _query(self, sql: str, params: tuple = (), *, limit: int | None = None):
        psycopg = self._psycopg
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                rows = cur.fetchmany(limit) if limit else cur.fetchall()
            return [{k: _jsonable(v) for k, v in row.items()} for row in rows]
        except psycopg.Error as exc:
            raise QueryError(_pg_message(exc)) from exc
        finally:
            conn.close()

    # -- catalogue -------------------------------------------------------
    def _split(self, table: str) -> tuple[str | None, str]:
        """`schema.table` → (schema, table); a bare name → (None, name)."""
        if "." in table:
            schema, _, name = table.partition(".")
            return schema.strip('"'), name.strip('"')
        return None, table.strip('"')

    def table_names(self) -> list[str]:
        return [t["table"] for t in self.tables()]

    def tables(self) -> list[dict[str, Any]]:
        """Base tables and views, with the planner's row estimate.

        An exact `count(*)` per table is the wrong default here. `list_tables`
        is the cheapest way to orient, and on a real warehouse counting every
        row would blow the statement timeout on the agent's very first call.
        `reltuples` is what the planner itself uses; the result says so.
        """
        rows = self._query(
            """
            SELECT n.nspname AS schema,
                   c.relname AS name,
                   c.relkind AS kind,
                   CASE WHEN c.reltuples < 0 THEN NULL
                        ELSE c.reltuples::bigint END AS approx_rows
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
              AND n.nspname <> ALL(%s)
            ORDER BY n.nspname, c.relname
            """,
            (list(self._SYSTEM_SCHEMAS),),
        )
        out = []
        for row in rows:
            schema = row["schema"]
            name = row["name"] if schema == "public" else f"{schema}.{row['name']}"
            out.append({
                "table": name,
                "rows": row["approx_rows"],
                "rows_estimated": True,
                "kind": {"r": "table", "p": "partitioned table", "v": "view",
                         "m": "materialized view", "f": "foreign table"}[row["kind"]],
            })
        return out

    def describe(self, table: str) -> dict[str, Any] | None:
        psycopg = self._psycopg
        schema, name = self._split(table)

        found = self._query(
            """
            SELECT n.nspname AS schema, c.relname AS name
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
              AND c.relname = %s
              AND (%s::text IS NULL OR n.nspname = %s)
              AND n.nspname <> ALL(%s)
            ORDER BY (n.nspname = 'public') DESC, n.nspname
            LIMIT 1
            """,
            (name, schema, schema, list(self._SYSTEM_SCHEMAS)),
        )
        if not found:
            return None
        schema, name = found[0]["schema"], found[0]["name"]

        columns = self._query(
            """
            SELECT c.column_name AS name,
                   c.data_type   AS type,
                   c.is_nullable AS is_nullable,
                   EXISTS (
                     SELECT 1
                     FROM information_schema.table_constraints tc
                     JOIN information_schema.key_column_usage k
                       ON k.constraint_name = tc.constraint_name
                      AND k.constraint_schema = tc.constraint_schema
                     WHERE tc.constraint_type = 'PRIMARY KEY'
                       AND tc.table_schema = c.table_schema
                       AND tc.table_name = c.table_name
                       AND k.column_name = c.column_name
                   ) AS is_pk
            FROM information_schema.columns c
            WHERE c.table_schema = %s AND c.table_name = %s
            ORDER BY c.ordinal_position
            """,
            (schema, name),
        )
        foreign_keys = self._query(
            """
            SELECT k.column_name AS column,
                   ccu.table_schema AS ref_schema,
                   ccu.table_name   AS ref_table,
                   ccu.column_name  AS ref_column
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage k
              ON k.constraint_name = tc.constraint_name
             AND k.constraint_schema = tc.constraint_schema
            JOIN information_schema.constraint_column_usage ccu
              ON ccu.constraint_name = tc.constraint_name
             AND ccu.constraint_schema = tc.constraint_schema
            WHERE tc.constraint_type = 'FOREIGN KEY'
              AND tc.table_schema = %s AND tc.table_name = %s
            ORDER BY k.ordinal_position
            """,
            (schema, name),
        )

        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    psycopg.sql.SQL("SELECT * FROM {} LIMIT 3").format(
                        psycopg.sql.Identifier(schema, name)
                    )
                )
                sample = [
                    {k: _jsonable(v) for k, v in row.items()} for row in cur.fetchall()
                ]
        except psycopg.Error as exc:
            raise QueryError(_pg_message(exc)) from exc
        finally:
            conn.close()

        display = name if schema == "public" else f"{schema}.{name}"
        return {
            "table": display,
            "columns": [
                {
                    "name": c["name"],
                    "type": c["type"],
                    "notnull": c["is_nullable"] == "NO",
                    "pk": bool(c["is_pk"]),
                }
                for c in columns
            ],
            "foreign_keys": [
                {
                    "column": fk["column"],
                    "references": (
                        f"{fk['ref_table']}.{fk['ref_column']}"
                        if fk["ref_schema"] == "public"
                        else f"{fk['ref_schema']}.{fk['ref_table']}.{fk['ref_column']}"
                    ),
                }
                for fk in foreign_keys
            ],
            "sample_rows": sample,
        }

    # -- queries ---------------------------------------------------------
    def select(self, sql: str, limit: int) -> list[dict[str, Any]]:
        return self._query(sql, limit=limit)


def _pg_message(exc: Exception) -> str:
    """PostgreSQL's own wording, without psycopg's traceback furniture."""
    diag = getattr(exc, "diag", None)
    primary = getattr(diag, "message_primary", None) if diag else None
    detail = getattr(diag, "message_hint", None) if diag else None
    if primary:
        return f"{primary}" + (f" ({detail})" if detail else "")
    return str(exc).strip()


def _import_psycopg():
    try:
        import psycopg
        import psycopg.rows  # noqa: F401  (attribute access below)
        import psycopg.sql   # noqa: F401
    except ModuleNotFoundError as exc:  # pragma: no cover - depends on install
        raise ConfigError(
            "PostgreSQL support needs psycopg. Install it with "
            'pip install "sql-agent-mcp[postgres]" (or pip install "psycopg[binary]").'
        ) from exc
    return psycopg


# --------------------------------------------------------------------------
# resolution

#: scheme → adapter. Adding MySQL is a class and one line here; the tools the
#: agent calls do not change.
_ADAPTERS: dict[str, type[Adapter]] = {
    "sqlite": SQLiteAdapter,
    "sqlite3": SQLiteAdapter,
    "file": SQLiteAdapter,
    "postgres": PostgresAdapter,
    "postgresql": PostgresAdapter,
    "postgresql+psycopg": PostgresAdapter,
}

#: Engines we recognise but do not speak yet, so the error can say so.
_PLANNED = {
    "mysql": "MySQL",
    "mariadb": "MariaDB",
    "mysql+pymysql": "MySQL",
    "duckdb": "DuckDB",
    "bigquery": "BigQuery",
    "snowflake": "Snowflake",
}


def describe_dsn(dsn: str) -> str:
    """The scheme of a DSN, for error messages."""
    scheme, sep, _ = dsn.partition("://")
    return scheme.lower() if sep else "sqlite"


def resolve(
    target: str | Path | None = None,
    *,
    timeout_s: float = 5.0,
    env: dict[str, str] | None = None,
) -> Adapter:
    """Pick an adapter for `target`, or for `SQL_AGENT_DSN`, or for the demo.

    Resolution order, first hit wins:

    1. `target`, if given — a DSN or a filesystem path.
    2. `SQL_AGENT_DSN`.
    3. The bundled sample database, but only when `SQL_AGENT_DEMO=1`.

    With none of those, raise `ConfigError` saying what to set. Guessing a
    database is how you end up querying the wrong one.
    """
    env = os.environ if env is None else env

    if isinstance(target, Path):
        target = str(target)
    dsn = (target or "").strip() or (env.get("SQL_AGENT_DSN") or "").strip()

    if not dsn:
        if _demo_requested(env):
            from sql_agent import db

            return SQLiteAdapter(str(db.ensure_demo()), timeout_s=timeout_s)
        raise ConfigError(
            "no database configured. Set SQL_AGENT_DSN (for example "
            "sqlite:///./shop.db or postgresql://user:pw@host/db), pass --dsn, "
            "or use --demo / SQL_AGENT_DEMO=1 for the bundled sample database."
        )

    scheme = describe_dsn(dsn)
    adapter = _ADAPTERS.get(scheme)
    if adapter is None:
        if scheme in _PLANNED:
            raise ConfigError(
                f"{_PLANNED[scheme]} is not supported yet. Supported schemes: "
                f"{', '.join(sorted(set(_ADAPTERS)))}. Adding one is a subclass "
                "of sql_agent.adapters.Adapter plus an entry in _ADAPTERS."
            )
        raise ConfigError(
            f"unsupported connection string {scheme!r}. Supported schemes: "
            f"{', '.join(sorted(set(_ADAPTERS)))}, or a plain path to a SQLite file."
        )
    return adapter(dsn, timeout_s=timeout_s)


def _demo_requested(env: dict[str, str]) -> bool:
    return (env.get("SQL_AGENT_DEMO") or "").strip().lower() in ("1", "true", "yes", "on")
