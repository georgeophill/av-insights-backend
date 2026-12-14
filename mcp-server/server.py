"""AV Insights MCP server (read-only).

Tools: health_check, search_articles, get_company_momentum,
get_trending_themes. See README.md for details and limits.

Important: this server talks to Claude Code over stdout, so never use
print() here. Anything printed to stdout would corrupt the conversation.
"""

import os
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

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


# ---------------------------------------------------------------------------
# Tool: search_articles
# ---------------------------------------------------------------------------

ALLOWED_CATEGORIES = {
    "safety", "regulation", "hardware", "software", "partnerships",
    "incidents", "business", "stocks", "markets", "other",
}
DEFAULT_LIMIT = 10
MAX_LIMIT = 50  # protects Claude's context from huge answers
MAX_KEYWORDS = 8  # stops a pasted paragraph becoming a giant query


def _like(term: str) -> str:
    """Turn user text into a safe 'contains' pattern for ILIKE.
    Escapes % and _ so they are treated as plain characters."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _whole_number(value, name: str) -> int:
    """Convert to int, or raise a clear message if it is not a whole number."""
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a whole number, got '{value}'.")


def _parse_date(value: str, name: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{name} must be in YYYY-MM-DD format, got '{value}'.")


def build_search_query(keyword, company, category, start_date, end_date, limit):
    """Validate inputs and return (sql, params, filters_used).
    No database access happens here, so it is easy to test."""
    where = ["a.ai_status = 'done'", "a.ai_av_relevance"]
    params: list = []

    # Every word must appear in the title, the summary or the company list.
    words = (keyword or "").split()
    if len(words) > MAX_KEYWORDS:
        raise ValueError(
            f"Too many keywords ({len(words)}). Use at most {MAX_KEYWORDS}."
        )
    for word in words:
        where.append(
            "(a.title ilike %s or a.ai_summary::text ilike %s "
            "or a.ai_companies::text ilike %s)"
        )
        params += [_like(word)] * 3

    if company and company.strip():
        where.append(
            "exists (select 1 from jsonb_array_elements_text(a.ai_companies) "
            "as c(name) where c.name ilike %s)"
        )
        params.append(_like(company.strip()))

    if category:
        category = category.strip().lower()
        if category not in ALLOWED_CATEGORIES:
            raise ValueError(
                f"Unknown category '{category}'. "
                f"Allowed: {', '.join(sorted(ALLOWED_CATEGORIES))}."
            )
        where.append("a.ai_category = %s")
        params.append(category)

    start = _parse_date(start_date, "start_date") if start_date else None
    end = _parse_date(end_date, "end_date") if end_date else None
    if start and end and start > end:
        raise ValueError("start_date must not be after end_date.")
    if start:
        where.append("a.published_at >= %s")
        params.append(start)
    if end:  # end_date is inclusive, so go up to the start of the next day
        where.append("a.published_at < %s")
        params.append(end + timedelta(days=1))

    limit = max(1, min(_whole_number(limit, "limit"), MAX_LIMIT))
    params.append(limit)

    sql = f"""
        select a.title, a.url, s.name, a.published_at, a.ai_category,
               a.ai_sentiment, a.ai_impact, a.ai_companies, a.ai_summary,
               count(*) over () as total_matches
        from public.articles a
        left join public.sources s on s.id = a.source_id
        where {' and '.join(where)}
        order by a.published_at desc nulls last
        limit %s
    """
    filters = {
        "keyword": keyword, "company": company, "category": category,
        "start_date": start_date, "end_date": end_date, "limit": limit,
    }
    return sql, params, filters


@mcp.tool()
def search_articles(
    keyword: Optional[str] = None,
    company: Optional[str] = None,
    category: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int = DEFAULT_LIMIT,
) -> dict:
    """Search relevant AV news articles, newest first.

    keyword: words that must ALL appear in title, summary or company list.
    company: company name (partial match, case-insensitive), e.g. 'Waymo'.
    category: one of safety, regulation, hardware, software, partnerships,
        incidents, business, stocks, markets, other.
    start_date / end_date: YYYY-MM-DD, both inclusive. Articles with no
        publish date are excluded when a date filter is used.
    limit: number of articles to return (default 10, maximum 50).
    Returns total_matches (all matches) and the articles (up to limit).
    """
    try:
        sql, params, filters = build_search_query(
            keyword, company, category, start_date, end_date, limit
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    try:
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    articles = [
        {
            "title": r[0],
            "url": r[1],
            "source": r[2],
            "published_at": r[3].isoformat() if r[3] else None,
            "category": r[4],
            "sentiment": r[5],
            "impact": r[6],
            "companies": r[7] or [],
            "summary": r[8] or [],
        }
        for r in rows
    ]
    result = {
        "ok": True,
        "filters": filters,
        "total_matches": rows[0][9] if rows else 0,
        "returned": len(articles),
        "articles": articles,
    }
    # The library silently drops unknown argument names (e.g. 'query'), which
    # would look like an unfiltered search. Flag that case so it gets noticed.
    if not any([
        keyword and keyword.strip(), company and company.strip(),
        category, start_date, end_date,
    ]):
        result["warning"] = (
            "No filters were applied, so these are simply the newest articles. "
            "If you meant to search, use the argument names: keyword, company, "
            "category, start_date, end_date."
        )
    return result


# ---------------------------------------------------------------------------
# Tool: get_company_momentum
# ---------------------------------------------------------------------------

DEFAULT_DAYS = 7
MAX_DAYS = 365
HEADLINE_COUNT = 5

# "Exact" match: the company must be one of the tags in ai_companies
# (case-insensitive). 'Tesla' does NOT match 'Tesla Inc'.
_COMPANY_TAGGED = (
    "exists (select 1 from jsonb_array_elements_text(a.ai_companies) "
    "as c(name) where lower(c.name) = lower(%(company)s))"
)

# Counts and averages are calculated inside the database.
# Sentiment: positive=+1, neutral=0, negative=-1. Impact: low=1, medium=2, high=3.
_MOMENTUM_SQL = f"""
    with scored as (
        select a.published_at >= now() - make_interval(days => %(days)s) as is_recent,
               case a.ai_sentiment when 'positive' then 1 when 'neutral' then 0
                                   when 'negative' then -1 end as sentiment,
               case a.ai_impact when 'low' then 1 when 'medium' then 2
                                when 'high' then 3 end as impact
        from public.articles a
        where a.ai_status = 'done' and a.ai_av_relevance
          and a.published_at >= now() - make_interval(days => %(double_days)s)
          and {_COMPANY_TAGGED}
    )
    select count(*) filter (where is_recent),
           count(*) filter (where not is_recent),
           avg(sentiment) filter (where is_recent),
           avg(impact) filter (where is_recent)
    from scored
"""

_HEADLINES_SQL = f"""
    select a.title, a.url, s.name, a.published_at, a.ai_sentiment, a.ai_impact
    from public.articles a
    left join public.sources s on s.id = a.source_id
    where a.ai_status = 'done' and a.ai_av_relevance
      and a.published_at >= now() - make_interval(days => %(days)s)
      and {_COMPANY_TAGGED}
    order by a.published_at desc
    limit {HEADLINE_COUNT}
"""


def build_momentum_params(company, days):
    """Validate inputs and return the named parameters for both queries."""
    if not company or not company.strip():
        raise ValueError("company is required, e.g. 'Tesla'.")
    days = max(1, min(_whole_number(days, "days"), MAX_DAYS))
    return {"company": company.strip(), "days": days, "double_days": days * 2}


@mcp.tool()
def get_company_momentum(company: str, days: int = DEFAULT_DAYS) -> dict:
    """How much news coverage is a company getting, and is it rising or falling?

    company: exact company tag, case-insensitive (e.g. 'Tesla', 'Waymo').
    days: window length in days (default 7, maximum 365). The previous window
        is the same length, immediately before it.
    Returns article counts for the recent and previous windows, the change,
    average sentiment (-1 negative to +1 positive), average impact (1 low to
    3 high) for the recent window, and the 5 newest headlines.
    """
    try:
        params = build_momentum_params(company, days)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    try:
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(_MOMENTUM_SQL, params)
            recent, previous, avg_sent, avg_impact = cur.fetchone()
            cur.execute(_HEADLINES_SQL, params)
            headline_rows = cur.fetchall()
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    window = params["days"]
    if recent == 0 and previous == 0:
        return {
            "ok": True,
            "company": params["company"],
            "days": window,
            "found": False,
            "message": (
                f"No relevant articles tag '{params['company']}' in the last "
                f"{window} days or the {window} days before that."
            ),
        }

    change = recent - previous
    return {
        "ok": True,
        "company": params["company"],
        "days": window,
        "found": True,
        "recent_count": recent,
        "previous_count": previous,
        "change": change,
        "percent_change": round(change / previous * 100, 1) if previous else None,
        "trend": "up" if change > 0 else "down" if change < 0 else "stable",
        "avg_sentiment": round(float(avg_sent), 2) if avg_sent is not None else None,
        "avg_impact": round(float(avg_impact), 2) if avg_impact is not None else None,
        "recent_headlines": [
            {
                "title": r[0],
                "url": r[1],
                "source": r[2],
                "published_at": r[3].isoformat() if r[3] else None,
                "sentiment": r[4],
                "impact": r[5],
            }
            for r in headline_rows
        ],
    }


# ---------------------------------------------------------------------------
# Tool: get_trending_themes
# ---------------------------------------------------------------------------

DEFAULT_THEME_LIMIT = 10
MAX_THEME_LIMIT = 30

# Themes are free text written by the AI. We split each article's theme list
# into single themes, merge spelling differences in capitalisation/spacing,
# and count each theme once per article. Impact: low=1, medium=2, high=3.
_THEMES_SQL = """
    with article_themes as (
        select distinct a.id,
               lower(trim(t.theme)) as theme,
               case a.ai_impact when 'low' then 1 when 'medium' then 2
                                when 'high' then 3 end as impact
        from public.articles a
        cross join lateral jsonb_array_elements_text(
            case when jsonb_typeof(a.ai_themes) = 'array'
                 then a.ai_themes else '[]'::jsonb end
        ) as t(theme)
        where a.ai_status = 'done' and a.ai_av_relevance
          and a.published_at >= now() - make_interval(days => %(days)s)
    )
    select theme, count(*) as article_count, avg(impact) as avg_impact
    from article_themes
    where theme <> ''
    group by theme
    order by article_count desc, theme
    limit %(limit)s
"""

_WINDOW_COUNT_SQL = """
    select count(*) from public.articles a
    where a.ai_status = 'done' and a.ai_av_relevance
      and a.published_at >= now() - make_interval(days => %(days)s)
"""


def build_theme_params(days, limit):
    """Clamp inputs to safe ranges and return the named query parameters."""
    return {
        "days": max(1, min(_whole_number(days, "days"), MAX_DAYS)),
        "limit": max(1, min(_whole_number(limit, "limit"), MAX_THEME_LIMIT)),
    }


@mcp.tool()
def get_trending_themes(
    days: int = DEFAULT_DAYS, limit: int = DEFAULT_THEME_LIMIT
) -> dict:
    """What topics are dominating AV news? Top themes over the last N days.

    days: window length in days (default 7, maximum 365).
    limit: number of themes to return (default 10, maximum 30).
    Themes are merged ignoring capitalisation. For each theme returns the
    number of articles mentioning it and the average impact (1 low to 3 high).
    Also returns how many relevant articles were in the window.
    """
    try:
        params = build_theme_params(days, limit)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    try:
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(_WINDOW_COUNT_SQL, params)
            window_articles = cur.fetchone()[0]
            cur.execute(_THEMES_SQL, params)
            rows = cur.fetchall()
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    return {
        "ok": True,
        "days": params["days"],
        "limit": params["limit"],
        "articles_in_window": window_articles,
        "themes": [
            {
                "theme": r[0],
                "article_count": r[1],
                "avg_impact": round(float(r[2]), 2) if r[2] is not None else None,
            }
            for r in rows
        ],
    }


if __name__ == "__main__":
    mcp.run()  # talks to Claude Code over stdio
