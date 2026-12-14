# AV Insights MCP server

A small, read-only Python MCP server that lets Claude Code answer questions
about the AV Insights article data stored in Supabase Postgres.

It does not turn English into SQL. The SQL is fixed and lives in `server.py`.
Claude picks a tool and fills in its inputs, the server checks them, runs the
fixed query, and returns the result.

## Tools

| Tool | What it answers | Inputs |
|---|---|---|
| `health_check` | Is the database connection working, and is it locked down? | none |
| `search_articles` | Which relevant articles match? Newest first. | `keyword`, `company`, `category`, `start_date`, `end_date`, `limit` |
| `get_company_momentum` | Is coverage of one company rising or falling? | `company`, `days` |
| `get_trending_themes` | Which topics dominate the news? | `days`, `limit` |

Details and limits:

- **search_articles**: every keyword word must appear in the title, summary or
  company list (max 8 words). `company` is a partial, case-insensitive match
  on the company tags. `category` is one of safety, regulation, hardware,
  software, partnerships, incidents, business, stocks, markets, other. Dates
  are `YYYY-MM-DD`, UTC, both inclusive. Articles with no publish date are
  excluded when a date filter is used. Default 10 results, maximum 50. Returns
  `total_matches` (all matches) and a `warning` if no filters were applied.
- **get_company_momentum**: exact (case-insensitive) match on a company tag.
  Compares the last `days` (default 7, max 365) with the previous window of the
  same length. Returns counts, change, percent change, trend, average sentiment
  (-1 negative to +1 positive), average impact (1 low to 3 high) and the 5
  newest headlines.
- **get_trending_themes**: top themes over the last `days` (default 7, max
  365), `limit` default 10, max 30. Themes are merged ignoring capitalisation
  and spacing. Returns the number of articles per theme and average impact.

All tools only consider articles with `ai_status = 'done'` and
`ai_av_relevance = true`.

## How it stays read-only

1. The database role `mcp_readonly` has `SELECT` on `public.articles` and
   `public.sources` only, a 5 second statement timeout, and read-only
   transactions switched on.
2. The connection itself is opened in read-only mode.
3. `health_check` reports a failure if the server is ever connected as any
   other user, or not in read-only mode.
4. Every query is a fixed, parameterised statement. User input is never pasted
   into SQL text.

## Setup (run from the `mcp-server/` folder)

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # then edit .env with your real connection string
```

`.env` is gitignored. Never commit it, paste it into chat, or put it in this
README. It needs one value, `MCP_DATABASE_URL`: the Supabase **Session pooler**
connection string with the username changed to `mcp_readonly.<project-ref>` and
the `mcp_readonly` password (not the admin password).

## Check the connection

Use the virtual environment's Python explicitly (some shells alias `python`
to the system Python, which bypasses the venv):

```bash
.venv/bin/python -c "import server; print(server.health_check())"
```

Expected: `ok: True`, `connected_as: mcp_readonly`, `read_only: True`, and an
article count. If it reports `connected_as: postgres` or an "Unsafe connection"
error, the username or password in `.env` is wrong.

## Register with Claude Code

Run from the backend repo root, using full paths to the venv's Python and to
`server.py`:

```bash
claude mcp add av-insights -- "$(pwd)/mcp-server/.venv/bin/python" "$(pwd)/mcp-server/server.py"
```

Then start a new Claude Code session in that folder and type `/mcp`. You should
see `av-insights` connected with 4 tools. After pulling code changes, start a
fresh session so the new version is loaded.

## Troubleshooting

- **`ModuleNotFoundError: psycopg`**: you are not using the venv's Python. Use
  `.venv/bin/python`.
- **`MCP_DATABASE_URL is not set`**: create `mcp-server/.env` from the example.
- **Connection timeout**: wrong host, or the direct connection string on an
  IPv4-only network. Use the Session pooler string.
- **Authentication failed**: wrong username format or password for
  `mcp_readonly`.
- **Never use `print()` in `server.py`**: the server talks to Claude Code over
  stdout, and printing corrupts that conversation.

## Known limits

- Search results are newest first with no paging. Use dates, category or
  company filters to reach older articles.
- Theme names are free text written by the AI. Different wordings of the same
  idea stay separate.
- Company names are free text. Exact matching in `get_company_momentum` misses
  variants such as "Waymo LLC".
