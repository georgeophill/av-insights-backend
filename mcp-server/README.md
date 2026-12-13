# AV Insights MCP server

A small read-only Python MCP server that lets Claude Code query the AV Insights
article data in Supabase Postgres. It connects as the `mcp_readonly` role
(SELECT on `articles` and `sources` only).

Status: scaffold with a `health_check` tool. The three real tools come next.

## Setup (run from the `mcp-server/` folder)

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # then edit .env with your real connection string
```

`.env` is gitignored. Never commit it or share it.

## Run it directly (smoke test)

Use the virtual environment's Python explicitly (some shells alias `python`
to the system Python, which bypasses the venv):

```bash
.venv/bin/python -c "import server; print(server.health_check())"
```

Expected: `connected_as: mcp_readonly`, `read_only: True`, and an article count.
If it reports `connected_as: postgres` or an "Unsafe connection" error, the
username in `.env` is wrong (it must be `mcp_readonly.<project-ref>`).

Running `.venv/bin/python server.py` directly sits and waits silently. That is
normal: it is waiting for Claude Code. Press Ctrl+C to stop.
