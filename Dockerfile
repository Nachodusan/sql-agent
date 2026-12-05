# For container hosts (Glama, a cloud runtime, your own machine). A local MCP client
# does not need this: it runs `sql-agent-mcp` over stdio.
FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY sql_agent ./sql_agent
COPY evals ./evals

RUN pip install --no-cache-dir ".[postgres]"

# The database and the model credentials come from the environment, never from
# the image. SQL_AGENT_DSN is what the host has to supply.
ENV PORT=8000
EXPOSE 8000

# Streamable HTTP, because a container cannot be spoken to over stdio.
CMD ["sh", "-c", "sql-agent-mcp --transport streamable-http --host 0.0.0.0 --port ${PORT}"]
