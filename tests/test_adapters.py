"""Tests for the adapter layer.

Everything here runs offline. Resolution, DSN parsing and the refusal to
invent a database need no server, and the SQLite adapter is exercised against
the sample database the rest of the suite already builds.

The PostgreSQL adapter cannot be tested without PostgreSQL, so those tests are
skipped unless `SQL_AGENT_TEST_PG_DSN` points at a throwaway database. They are
opt-in on purpose: a suite that needs a service is a suite that fails for the
wrong reasons.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from sql_agent import db
from sql_agent.adapters import (
    ConfigError,
    PostgresAdapter,
    QueryError,
    SQLiteAdapter,
    resolve,
)

PG_DSN = os.getenv("SQL_AGENT_TEST_PG_DSN")
needs_pg = pytest.mark.skipif(
    not PG_DSN, reason="set SQL_AGENT_TEST_PG_DSN to a throwaway database to run these"
)


# --- resolution ------------------------------------------------------------

def test_a_bare_path_is_read_as_sqlite(shop_db):
    adapter = resolve(shop_db)
    assert isinstance(adapter, SQLiteAdapter)
    assert adapter.dialect == "sqlite"


def test_a_path_object_resolves(shop_db):
    assert isinstance(resolve(Path(shop_db)), SQLiteAdapter)


@pytest.mark.parametrize("dsn", [
    "sqlite:///relative/shop.db",
    "sqlite:////absolute/shop.db",
    "sqlite3:///shop.db",
    "file:///shop.db",
])
def test_sqlite_dsn_forms(dsn):
    assert isinstance(resolve(dsn), SQLiteAdapter)


def test_sqlite_dsn_path_resolution():
    assert SQLiteAdapter("sqlite:///rel/shop.db").path == Path("rel/shop.db")
    assert SQLiteAdapter("sqlite:////var/data/shop.db").path == Path("/var/data/shop.db")
    assert SQLiteAdapter("./shop.db").path == Path("./shop.db")


def test_a_host_in_a_sqlite_dsn_is_a_mistake_worth_naming():
    with pytest.raises(ConfigError, match="no host"):
        SQLiteAdapter("sqlite://somehost/shop.db")


@pytest.mark.parametrize("dsn", [
    "postgresql://u:p@host:5432/db",
    "postgres://u:p@host/db",
    "postgresql+psycopg://u@host/db",
])
def test_postgres_dsn_forms(dsn):
    adapter = resolve(dsn)
    assert isinstance(adapter, PostgresAdapter)
    assert adapter.dialect == "postgres"


def test_the_postgres_label_never_leaks_the_password():
    label = resolve("postgresql://alice:s3cret@db.internal:5432/shop").label
    assert "s3cret" not in label
    assert "db.internal" in label and "shop" in label


def test_an_engine_we_do_not_speak_yet_says_so():
    with pytest.raises(ConfigError, match="MySQL is not supported yet"):
        resolve("mysql://u@h/db")


def test_an_engine_we_do_not_recognise_lists_the_ones_we_do():
    with pytest.raises(ConfigError, match="unsupported connection string"):
        resolve("oracle://u@h/db")


def test_resolve_reads_the_environment():
    adapter = resolve(None, env={"SQL_AGENT_DSN": "postgresql://u@h/db"})
    assert isinstance(adapter, PostgresAdapter)


def test_resolve_refuses_to_guess():
    """No DSN and no --demo is an error, not a default."""
    with pytest.raises(ConfigError, match="no database configured"):
        resolve(None, env={})


def test_an_explicit_target_wins_over_the_environment(shop_db):
    adapter = resolve(shop_db, env={"SQL_AGENT_DSN": "postgresql://u@h/db"})
    assert isinstance(adapter, SQLiteAdapter)


# --- the bug: a missing database used to be built silently -----------------

def test_a_missing_sqlite_file_is_an_error_and_stays_missing(tmp_path):
    """The fix. `db.connect()` used to build the sample database whenever the
    path did not exist, so a typo produced a working agent confidently
    answering questions about data the user had never seen."""
    missing = tmp_path / "typo.db"
    adapter = SQLiteAdapter(str(missing))

    with pytest.raises(ConfigError) as caught:
        adapter.check()

    assert "no SQLite database at" in str(caught.value)
    assert "--demo" in str(caught.value)       # says how to get the sample one
    assert not missing.exists()                # and did not create it


def test_db_connect_no_longer_builds(tmp_path):
    missing = tmp_path / "typo.db"
    with pytest.raises(ConfigError):
        db.connect(missing)
    assert not missing.exists()


def test_a_directory_is_not_a_database(tmp_path):
    with pytest.raises(ConfigError, match="directory"):
        SQLiteAdapter(str(tmp_path)).check()


def test_ensure_demo_is_the_only_thing_that_builds(tmp_path):
    target = tmp_path / "demo.db"
    assert not target.exists()
    built = db.ensure_demo(target)
    assert built.exists()
    # Idempotent: a second call does not rebuild.
    before = built.stat().st_mtime_ns
    assert db.ensure_demo(target).stat().st_mtime_ns == before


def test_the_demo_environment_variable_opts_in(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DEFAULT_DB_PATH", tmp_path / "demo.db")
    adapter = resolve(None, env={"SQL_AGENT_DEMO": "1"})
    assert isinstance(adapter, SQLiteAdapter)
    assert adapter.path.exists()


# --- the SQLite adapter ----------------------------------------------------

def test_sqlite_tables_and_counts(shop_db):
    tables = {t["table"]: t["rows"] for t in resolve(shop_db).tables()}
    assert set(tables) == {
        "customers", "products", "orders", "order_items", "refunds", "support_tickets",
    }
    assert all(n > 0 for n in tables.values())


def test_sqlite_describe_carries_sample_rows_and_keys(shop_db):
    described = resolve(shop_db).describe("order_items")
    assert described is not None
    assert len(described["sample_rows"]) == 3
    assert {"order_id", "product_id", "quantity", "unit_price_cents"} <= {
        c["name"] for c in described["columns"]
    }
    assert any(c["pk"] for c in described["columns"])
    assert described["foreign_keys"]


def test_sqlite_describe_returns_none_for_an_unknown_table(shop_db):
    assert resolve(shop_db).describe("ordrs") is None


def test_sqlite_select_passes_the_database_error_through(shop_db):
    with pytest.raises(QueryError, match="no such column: total"):
        resolve(shop_db).select("SELECT total FROM orders", 10)


def test_sqlite_select_honours_the_limit(shop_db):
    assert len(resolve(shop_db).select("SELECT * FROM order_items", 7)) == 7


# --- PostgreSQL (opt-in) ---------------------------------------------------

@pytest.fixture
def pg(tmp_path_factory):
    """A throwaway schema in the test database, dropped afterwards.

    The adapter's own connection is read-only, so this fixture opens its own
    writable one to set the fixture up. That the two cannot be the same
    connection is the point of the test.
    """
    psycopg = pytest.importorskip("psycopg")
    schema = f"sql_agent_test_{os.getpid()}"
    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        conn.execute(f'CREATE SCHEMA "{schema}"')
        conn.execute(f'CREATE TABLE "{schema}".parent (id int PRIMARY KEY, name text NOT NULL)')
        conn.execute(
            f'CREATE TABLE "{schema}".child ('
            f'  id int PRIMARY KEY,'
            f'  parent_id int NOT NULL REFERENCES "{schema}".parent(id),'
            f'  amount_cents bigint NOT NULL,'
            f'  ratio numeric(6,2),'
            f'  happened_on date NOT NULL)'
        )
        conn.execute(f"INSERT INTO \"{schema}\".parent VALUES (1,'a'), (2,'b')")
        conn.execute(
            f"INSERT INTO \"{schema}\".child VALUES "
            f"(1,1,18900,1.50,'2026-01-01'), (2,1,7500,NULL,'2026-02-01'), "
            f"(3,2,4200,0.25,'2026-03-01')"
        )
        conn.execute(f'ANALYZE "{schema}".parent')
        conn.execute(f'ANALYZE "{schema}".child')
    adapter = PostgresAdapter(PG_DSN, timeout_s=5)
    try:
        yield adapter, schema
    finally:
        with psycopg.connect(PG_DSN, autocommit=True) as conn:
            conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


@needs_pg
def test_postgres_lists_tables_from_the_catalogue(pg):
    adapter, schema = pg
    names = {t["table"] for t in adapter.tables()}
    assert f"{schema}.parent" in names
    assert f"{schema}.child" in names
    # Counts are the planner's estimate, and the result says so.
    assert all(t["rows_estimated"] for t in adapter.tables())


@needs_pg
def test_postgres_describes_through_information_schema(pg):
    adapter, schema = pg
    described = adapter.describe(f"{schema}.child")
    assert described is not None
    columns = {c["name"]: c for c in described["columns"]}
    assert columns["id"]["pk"] is True
    assert columns["amount_cents"]["notnull"] is True
    assert columns["ratio"]["notnull"] is False
    assert described["foreign_keys"] == [
        {"column": "parent_id", "references": f"{schema}.parent.id"}
    ]
    # Three real rows, same as SQLite.
    assert len(described["sample_rows"]) == 3


@needs_pg
def test_postgres_values_survive_json(pg):
    adapter, schema = pg
    rows = adapter.select(f'SELECT ratio, happened_on FROM "{schema}".child ORDER BY id', 10)
    assert rows[0]["ratio"] == 1.5                     # Decimal → float
    assert rows[0]["happened_on"] == "2026-01-01"       # date → ISO string
    assert rows[1]["ratio"] is None


@needs_pg
def test_postgres_describe_returns_none_for_an_unknown_table(pg):
    adapter, _ = pg
    assert adapter.describe("no_such_table_anywhere") is None


@needs_pg
def test_postgres_refuses_writes_at_the_connection(pg):
    """With the statement guard deliberately bypassed, the transaction is
    still READ ONLY. The guard is the second barrier, not the first."""
    adapter, schema = pg
    for sql in (
        f'DELETE FROM "{schema}".child',
        f'INSERT INTO "{schema}".parent VALUES (99, \'x\')',
        f'CREATE TABLE "{schema}".sneaky (a int)',
        f'DROP TABLE "{schema}".child',
    ):
        with pytest.raises(QueryError, match="read-only transaction"):
            adapter.select(sql, 1)


@needs_pg
def test_postgres_statement_timeout_applies(pg):
    adapter, _ = pg
    quick = PostgresAdapter(PG_DSN, timeout_s=0.5)
    with pytest.raises(QueryError, match="timeout"):
        quick.select("SELECT pg_sleep(5)", 1)


@needs_pg
def test_postgres_passes_the_database_error_through(pg):
    adapter, schema = pg
    with pytest.raises(QueryError, match="total"):
        adapter.select(f'SELECT total FROM "{schema}".child', 1)


def test_an_unreachable_server_is_a_config_error():
    """No server needed: port 1 is never listening."""
    adapter = PostgresAdapter("postgresql://nobody@127.0.0.1:1/none", timeout_s=3)
    with pytest.raises(ConfigError, match="could not connect"):
        adapter.check()
