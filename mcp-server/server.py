"""AV Insights MCP server (read-only).

Step 2: scaffold plus a single health_check tool.
Real tools are added in later steps.

Important: this server talks to Claude Code over stdout, so never use
print() here. Anything printed to stdout would corrupt the conversation.
"""

import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

# Load MCP_DATABASE_URL from mcp-server/.env (gitignored).
load_dotenv(Path(__file__).parent / ".env")

mcp = FastMCP("av-insights")


def get_connection() -> psycopg.Connection:
    """Open a read-only connection to Postgres as the mcp_readonly role."""
    url = os.environ.get("MCP_DATABASE_URL")
    if not url:
        raise RuntimeError(
            "MCP_DATABASE_URL is not set. "
            "Copy mcp-server/.env.example to mcp-server/.env and fill it in."
        )
    conn = psycopg.connect(url, connect_timeout=5)
    # Second safety lock: the database role is already read-only, and every
    # query we run is also wrapped in a READ ONLY transaction.
    # (This only takes effect when autocommit is off, which is the default.)
    conn.read_only = True
    return conn


@mcp.tool()
def health_check() -> dict:
    """Check the database connection. Returns who we are connected as,
    whether the connection is read-only, and how many relevant articles exist."""
    try:
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                select current_user,
                       current_setting('transaction_read_only'),
                       count(*)
                from public.articles
                where ai_status = 'done' and ai_av_relevance
                """
            )
            user, read_only, article_count = cur.fetchone()
    except Exception as exc:  # report the problem instead of crashing
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    # Guard: refuse to report healthy if we are not the locked-down role.
    if user != "mcp_readonly" or read_only != "on":
        return {
            "ok": False,
            "error": (
                f"Unsafe connection: connected as '{user}' with read_only="
                f"{read_only}. Expected 'mcp_readonly' in read-only mode. "
                "Check the username and password in mcp-server/.env."
            ),
        }

    return {
        "ok": True,
        "connected_as": user,
        "read_only": read_only == "on",
        "relevant_articles": article_count,
    }


if __name__ == "__main__":
    mcp.run()  # talks to Claude Code over stdio
