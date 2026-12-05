"""Tests that the release metadata agrees with itself.

Three files have to say the same thing for a release to go through: the
version in `pyproject.toml`, both version fields in `server.json`, and the
`mcp-name` line in the README, which the MCP registry reads off the PyPI page
to decide whether this package is allowed to claim the server name. Each of
those is a string someone edits by hand, and a mismatch is not caught until the
publish job has already uploaded to PyPI — the one step that cannot be undone.

So they are checked here, offline, on every push.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
SERVER = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
README = (ROOT / "README.md").read_text(encoding="utf-8")


def test_the_three_versions_agree():
    version = PYPROJECT["project"]["version"]
    assert SERVER["version"] == version
    assert [p["version"] for p in SERVER["packages"]] == [version]


def test_the_registry_points_at_the_distribution_we_publish():
    package = SERVER["packages"][0]
    assert package["registryType"] == "pypi"
    assert package["identifier"] == PYPROJECT["project"]["name"] == "sql-agent-mcp"
    assert package["transport"] == {"type": "stdio"}
    assert package["runtimeHint"] == "uvx"


def test_uvx_runs_the_mcp_server():
    """`uvx <distribution>` runs the script named after the distribution, so
    that script has to be the server, and the import package keeps its name."""
    scripts = PYPROJECT["project"]["scripts"]
    assert scripts["sql-agent-mcp"] == "sql_agent.mcp_server:main"
    assert scripts["sql-agent"] == "sql_agent.cli:main"


def test_the_readme_carries_the_exact_server_name():
    """The registry's ownership check, reproduced.

    It looks for `mcp-name: <name>` in the README and compares it with `name`
    in server.json. The comparison is case-sensitive, and so is the namespace
    check behind it: GitHub OIDC grants `io.github.<owner>/*` with the owner's
    login exactly as GitHub spells it, and the registry matches that prefix
    byte for byte. `io.github.nachodusan/…` would be refused for an account
    called Nachodusan.
    """
    found = re.findall(r"mcp-name:\s*(\S+)", README)
    assert found == [SERVER["name"]]
    assert SERVER["name"] == "io.github.Nachodusan/sql-agent"


def test_the_mcp_name_line_stands_alone():
    """The token must end at whitespace or `-->`; on its own line it does."""
    line = next(l for l in README.splitlines() if "mcp-name:" in l)
    assert line.strip() == f"<!-- mcp-name: {SERVER['name']} -->"


def test_the_server_name_matches_the_repository_owner():
    owner = SERVER["repository"]["url"].rstrip("/").split("/")[-2]
    assert SERVER["name"].startswith(f"io.github.{owner}/")


def test_the_registry_description_fits():
    """The registry rejects descriptions over 100 characters."""
    assert 0 < len(SERVER["description"]) <= 100


def test_secrets_are_marked_as_secrets():
    variables = {v["name"]: v for v in SERVER["packages"][0]["environmentVariables"]}
    assert set(variables) == {
        "SQL_AGENT_DSN", "OPENAI_API_KEY", "OPENAI_BASE_URL", "SQL_AGENT_MODEL",
    }
    # A DSN carries a password; a model id and a base URL do not.
    assert variables["SQL_AGENT_DSN"]["isSecret"] is True
    assert variables["OPENAI_API_KEY"]["isSecret"] is True
    assert variables["OPENAI_BASE_URL"]["isSecret"] is False
    assert variables["SQL_AGENT_MODEL"]["isSecret"] is False
    assert all(v["description"] for v in variables.values())


def test_the_changelog_has_an_entry_for_this_version():
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{PYPROJECT['project']['version']}]" in changelog


def test_the_readme_has_no_relative_links():
    """PyPI renders the README as the project page, where a relative link
    resolves against pypi.org and 404s. Every link out of the README is
    absolute, or an anchor within it."""
    targets = re.findall(r"\]\(([^)\s]+)\)", README)
    relative = [t for t in targets if not t.startswith(("http://", "https://", "#"))]
    assert relative == []
