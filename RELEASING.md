# Releasing

How a version of `sql-agent-mcp` gets from this repository to PyPI and to the
official MCP registry, and what to do afterwards.

Pushing a tag does the publishing. Everything before the tag is setup you do
once, and everything in [After publishing](#after-publishing) is a checklist.

**Two steps here cannot be undone.** A version number on PyPI can be used
exactly once, even if the release is deleted afterwards. And version metadata
in the MCP registry is immutable once published. If a release turns out to be
wrong, the fix is the next version number, not a second attempt at this one.

## Before the first release

### 1. Record the demo (optional, costs about a quarter of a cent)

```bash
brew install vhs
PATH="$PWD/.venv/bin:$PATH" vhs demo/demo.tape
```

Then uncomment the image line near the top of `README.md` and commit it with
`demo/demo.gif`. Skip this and the README simply has no GIF; the line stays
commented out, so nothing renders broken on GitHub or PyPI.

### 2. Add a pending Trusted Publisher on PyPI

The project does not exist on PyPI yet, so the publisher is a *pending* one. It
creates the project the first time it is used.

On [pypi.org](https://pypi.org), signed in: **Your account → Publishing → Add a
new pending publisher**, GitHub tab:

| Field | Value |
|---|---|
| PyPI Project Name | `sql-agent-mcp` |
| Owner | `Nachodusan` |
| Repository name | `sql-agent` |
| Workflow name | `publish.yml` |
| Environment name | `pypi` |

A pending publisher does **not** reserve the name. If someone else registers
`sql-agent-mcp` before the first publish, the pending publisher is invalidated,
so do not leave a long gap between this step and the tag. The name was free on
2026-12-04.

There is no token to create or store. PyPI and the registry both trust the
short-lived OIDC token GitHub issues to the workflow run.

### 3. Create the `pypi` environment on GitHub (recommended)

**Repository → Settings → Environments → New environment**, named `pypi`.
Under *Deployment branches and tags*, restrict it to tags matching `v*`.

If you skip this, GitHub creates the environment on the first run with no
protection rules, and the release still works. Creating it yourself is what
makes "only a version tag can publish" a rule rather than a habit.

## Releasing a version

### 4. Set the versions and the date

For 0.2.0 the versions are already in place. For any later release, change all
three to the same value:

- `version` in `pyproject.toml`
- `version` in `server.json`
- `packages[0].version` in `server.json`

Then put the release date on the entry in `CHANGELOG.md` (it says
`Unreleased`). `pytest` checks that the three versions agree and that the
changelog has an entry; the publish workflow checks that they match the tag
before it uploads anything.

### 5. Merge

Merge the pull request into `main` with CI green.

### 6. Tag

```bash
git checkout main
```

```bash
git pull
```

```bash
git tag v0.2.0
```

```bash
git push origin v0.2.0
```

That push starts `.github/workflows/publish.yml`, which runs three jobs in
order: test and build, publish to PyPI, publish to the MCP registry.

### 7. Watch it

```bash
gh run watch
```

## Verifying

### 8. PyPI

```bash
curl -s https://pypi.org/pypi/sql-agent-mcp/0.2.0/json | python3 -c "import json,sys; print(json.load(sys.stdin)['info']['version'])"
```

Open <https://pypi.org/project/sql-agent-mcp/> and check that the README
renders and its links work. Then run the published package the way a user
would, with no key in the environment, so nothing can reach a model:

```bash
OPENAI_API_KEY= uvx sql-agent-mcp --help
```

### 9. The MCP registry

```bash
curl -s "https://registry.modelcontextprotocol.io/v0.1/servers?search=io.github.Nachodusan/sql-agent"
```

The response should contain the server with version `0.2.0` and the PyPI
package `sql-agent-mcp`.

## If something goes wrong

| What you see | What to do |
|---|---|
| "Tag v… does not match" in the build job | Nothing was uploaded. Delete the tag (`git push origin :v0.2.0`), fix the versions, tag again. |
| PyPI job: `invalid-publisher` | The pending publisher's fields do not match. Compare them with the table in step 2, including the environment name, then re-run the failed job. |
| PyPI published, registry job failed | **Do not re-tag.** The PyPI release exists and is fine. Fix the cause and use *Re-run failed jobs* on the workflow run. |
| Registry: "Package validation failed" | The registry could not find `mcp-name: io.github.Nachodusan/sql-agent` on the PyPI page. It comes from the first line of `README.md`; check it survived on <https://pypi.org/project/sql-agent-mcp/>. |
| Registry: "invalid audience" | `mcp-publisher` is too old for the deployed registry. Raise `MCP_PUBLISHER_VERSION` in `publish.yml` to the current release. |
| Registry: permission denied for the name | The namespace is case-sensitive. `name` in `server.json` must begin `io.github.Nachodusan/`, spelled as GitHub spells the account. |
| The release itself is wrong | Publish the next patch version. A PyPI version cannot be reused and registry metadata cannot be edited. |

## After publishing

- [ ] **GitHub release.** `gh release create v0.2.0 --notes-from-tag`, or paste
      the 0.2.0 section of `CHANGELOG.md`. Glama counts a release towards a
      server's score.
- [ ] **PyPI badge** in the README, now that it resolves:
      `[![PyPI](https://img.shields.io/pypi/v/sql-agent-mcp)](https://pypi.org/project/sql-agent-mcp/)`

### Glama

Glama indexes servers from GitHub and from the official registry on its own, so
the listing should appear without a submission, at
`https://glama.ai/mcp/servers/Nachodusan/sql-agent`. If it has not appeared
after a day or two, submit the repository from
<https://glama.ai/mcp/faq#faq-submit-mcp-server>.

- [ ] **Claim it.** Open `https://glama.ai/mcp/servers/Nachodusan/sql-agent/admin`
      signed in with the GitHub account that owns the repository. Because the
      repository is under a personal account, signing in is enough;
      `glama.json` in the repository root names the maintainer as well and
      counts towards the score.
- [ ] **Read the score page**, `…/admin/score`. It lists every ranking factor
      the listing does not yet meet and how to fix it. The factors are: a
      release, tool definition quality, maintenance, licence, README,
      `glama.json` and usage.
- [ ] **Read the tool ratings**, `…/admin/tdqs`. Each of the five tools is rated
      on its name, description and parameter schema. The descriptions live in
      `sql_agent/mcp_server.py`.
- [ ] **Check that Glama could start the server.** It builds and runs the server
      to inspect it. This one starts without a database or an API key and
      answers `list_tools`, so the inspection should pass; if the listing shows
      no tools, the admin page has the build log.
- [ ] **Add the Glama badge to the README.** The awesome-mcp-servers list
      requires a backlink to the Glama listing before it merges a pull request:
      `[![sql-agent MCP server](https://glama.ai/mcp/servers/Nachodusan/sql-agent/badges/score.svg)](https://glama.ai/mcp/servers/Nachodusan/sql-agent)`

### awesome-mcp-servers

[punkpeye/awesome-mcp-servers](https://github.com/punkpeye/awesome-mcp-servers)
takes pull requests. Its rules: one server per line, in the matching section,
and the pull request description must mention the Glama backlink from the step
above — it is checked before merging.

- [ ] Fork it, and add this line under **Databases** (`### 🗄️ Databases`):

```markdown
- [Nachodusan/sql-agent](https://github.com/Nachodusan/sql-agent) [![Nachodusan/sql-agent MCP server](https://glama.ai/mcp/servers/Nachodusan/sql-agent/badges/score.svg)](https://glama.ai/mcp/servers/Nachodusan/sql-agent) 🐍 🏠 🍎 🐧 - Natural-language SQL over SQLite and PostgreSQL with an `evaluate` tool that grades the agent against your own golden set by executing its SQL and comparing result sets, and reports the SQL that actually ran separately from the SQL the model claims it ran.
```

  The legend: 🐍 Python, 🏠 runs locally, 🍎 macOS, 🐧 Linux. Windows is left
  out because it has not been tested there.

- [ ] [wong2/awesome-mcp-servers](https://github.com/wong2/awesome-mcp-servers)
      does not accept pull requests. Submit at <https://mcpservers.org/submit>
      instead.

### Smithery

Nothing to do, and nothing to deploy. Smithery shut down its hosting, its
accounts, its CLI and its SDKs on 2026-10-31 and is now a read-only directory
run by Arcade, listing a curated set of servers. There is no submission flow
and no build to configure. See <https://smithery.ai/future>.
