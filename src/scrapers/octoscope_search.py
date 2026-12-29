"""Read-only X keyword subscriptions through the local OctoScope MCP server."""

import asyncio
from datetime import datetime
from email.utils import parsedate_to_datetime
import re

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from ..models import ContentItem, SourceType, TwitterConfig
from .base import FetchResult

ENDPOINT = "http://127.0.0.1:3147/mcp"


def validate_queries(values: list[str]) -> list[str]:
    queries: dict[str, None] = {}
    for raw in values:
        if not isinstance(raw, str) or re.search(r"[\x00-\x1f\x7f]|\$\{", raw):
            raise ValueError("INVALID_QUERY")
        query = raw.strip()
        if (not query or query.startswith("-") or len(query.encode("utf-16-le")) > 1024
                or query in queries):
            raise ValueError("INVALID_QUERY")
        queries[query] = None
    return list(queries)


async def search(query: str, limit: int) -> list[dict]:
    # No gateway credentials, redirects, environment proxy or user-chosen URL.
    async with asyncio.timeout(29), httpx.AsyncClient(trust_env=False, timeout=27) as client:
        async with streamable_http_client(ENDPOINT, http_client=client) as (receive, send, _):
            async with ClientSession(receive, send) as session:
                await session.initialize()
                reply = await session.call_tool("twitter_search", {
                    "query": query, "limit": limit, "product": "live",
                })
    data = reply.structuredContent or {}
    if reply.isError and (data.get("error") or {}).get("code") == "SEARCH_ABORTED":
        raise TimeoutError("X_SEARCH_TIMEOUT")
    if (reply.isError or data.get("status") != "completed" or data.get("provider") != "opencli"
            or not isinstance(data.get("items"), list)):
        raise ValueError("X_SEARCH_FAILED")
    return data["items"][:limit]


def search_item(row: dict, since: datetime, settings: TwitterConfig) -> ContentItem | None:
    if not isinstance(row, dict):
        return None
    post_id, author, text = row.get("id"), row.get("author"), row.get("text")
    if (not isinstance(post_id, str) or not re.fullmatch(r"[0-9]{10,30}", post_id)
            or not isinstance(author, str) or not re.fullmatch(r"@?[A-Za-z0-9_]{1,15}", author)
            or not isinstance(text, str) or not text.strip()):
        return None
    stamp = row.get("publishedAt")
    if not isinstance(stamp, str):
        return None
    try:
        try:
            published = datetime.fromisoformat(stamp)
        except ValueError:
            published = parsedate_to_datetime(stamp)
    except (ValueError, TypeError, OverflowError):
        return None
    if not published.tzinfo or published < since:
        return None
    user = author.removeprefix("@")
    body = text.strip()[:24000]
    return ContentItem(
        id=f"twitter:tweet:{post_id}", source_type=SourceType.TWITTER, author=user,
        title=f"@{user}: {' '.join(body.split())[:90]}", content=body,
        url=f"https://x.com/{user}/status/{post_id}", published_at=published, profile=settings.profile,
        metadata={"tweet_id": post_id, "backend": "opencli", "category": settings.category,
                  "truncated": row.get("truncated") is True or len(text.strip()) > len(body)},
    )


async def fetch_searches(
    settings: TwitterConfig, since: datetime, limit: int, *, preview_deadline: float | None = None,
) -> FetchResult:
    result = FetchResult()
    try:
        queries = validate_queries(settings.keywords)
    except ValueError:
        result.fail("keywords", ValueError("INVALID_QUERY"))
        return result
    # The preview shares one clock across queries. A timeout on an individual
    # request is recoverable, while expiration of the preview stops new calls.
    try:
        async with asyncio.timeout_at(preview_deadline):
            for index, query in enumerate(queries):
                if preview_deadline is not None and asyncio.get_running_loop().time() >= preview_deadline:
                    raise TimeoutError
                try:
                    rows = await search(query, limit)
                except (TimeoutError, httpx.TimeoutException):
                    result.fail(f"search:{index}", TimeoutError("X_SEARCH_TIMEOUT"))
                    continue
                except Exception:
                    # Do not log queries, HTTP details or credentials.
                    result.fail(f"search:{index}", RuntimeError("X_SEARCH_FAILED"))
                    continue
                result.successful += 1
                for row in rows:
                    item = search_item(row, since, settings)
                    if item:
                        item.metadata["search_queries"] = [query]
                        result.items.append(item)
    except TimeoutError:
        result.fail(f"search:{index}", TimeoutError("X_PREVIEW_TIMEOUT"))
    return result
