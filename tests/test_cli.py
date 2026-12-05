"""Tests for how the CLI decides which database it is talking to.

None of these reach a model: picking the wrong database is a mistake you want
caught before the first token is spent.
"""

from __future__ import annotations

import pytest

from sql_agent import cli, db
from sql_agent.adapters import ConfigError


@pytest.fixture(autouse=True)
def no_ambient_database(monkeypatch):
    """A developer's own .env must not decide what these tests see."""
    monkeypatch.delenv("SQL_AGENT_DSN", raising=False)
    monkeypatch.delenv("SQL_AGENT_DEMO", raising=False)
    monkeypatch.setattr(cli, "load_dotenv", lambda *a, **k: None)


def _args(**kwargs):
    import argparse
    defaults = {"dsn": None, "db_path": None, "demo": False}
    return argparse.Namespace(**{**defaults, **kwargs})


def test_a_dsn_is_passed_through():
    assert cli._target(_args(dsn="postgresql://u@h/db")) == "postgresql://u@h/db"


def test_db_is_shorthand_for_a_sqlite_path(shop_db):
    assert cli._target(_args(db_path=shop_db)) == shop_db


def test_demo_builds_the_sample_database(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DEFAULT_DB_PATH", tmp_path / "demo.db")
    target = cli._target(_args(demo=True))
    assert (tmp_path / "demo.db").exists()
    assert str(tmp_path / "demo.db") == target


def test_the_environment_is_left_to_the_resolver(monkeypatch):
    monkeypatch.setenv("SQL_AGENT_DSN", "postgresql://u@h/db")
    assert cli._target(_args()) is None      # adapters.resolve reads it


def test_two_sources_at_once_is_refused(shop_db):
    with pytest.raises(ConfigError, match="pick one of"):
        cli._target(_args(dsn="postgresql://u@h/db", db_path=shop_db))


def test_no_database_is_an_error_not_a_default():
    with pytest.raises(ConfigError, match="no database configured"):
        cli._target(_args())


def test_main_reports_a_missing_database_without_a_traceback(capsys):
    """Exit 2 and one line on stderr — not a stack trace, and not a model call."""
    assert cli.main(["how many orders are there"]) == 2
    captured = capsys.readouterr()
    assert "error:" in captured.err
    assert "no database configured" in captured.err
    assert "Traceback" not in captured.err


def test_build_db_still_works(tmp_path, capsys):
    target = tmp_path / "built.db"
    assert cli.main(["--build-db", "--db", str(target)]) == 0
    assert target.exists()
    assert "built" in capsys.readouterr().out
