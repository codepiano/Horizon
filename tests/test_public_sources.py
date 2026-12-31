"""Exercise the optional public feed routes entirely offline."""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from src.models import GDELTConfig, OpenBBConfig, RedditConfig, SourceType
from src.scrapers.gdelt import GDELTScraper
from src.scrapers.openbb import OpenBBScraper
from src.scrapers.reddit import RedditScraper

CUTOFF = datetime(2026, 6, 24, tzinfo=timezone.utc)


def feed():
    xml = "".join(f"""
    <item><title>Story {idx}</title><link>https://news.google.com/item-{idx}</link>
      <guid>story-{idx}</guid><pubDate>Sat, 27 Jun 2026 12:00:00 GMT</pubDate>
      <source url="https://{domain}">{domain}</source>
    </item>""" for idx, domain in enumerate(["reddit.com.example.net", "www.reddit.com", "example.org"]))
    request = httpx.Request("GET", "https://news.google.com/rss/search")
    response = httpx.Response(200, text=f'<rss version="2.0"><channel>{xml}</channel></rss>', request=request)
    return SimpleNamespace(get=AsyncMock(return_value=response))


def test_subreddit_index_does_not_assume_votes_comments_or_direct_post_urls():
    client = feed()
    scraper = RedditScraper(RedditConfig(mode="public_index", subreddits=[
        {"subreddit": "Example", "profile": "tech-news"},
    ]), client)
    result = asyncio.run(scraper.fetch(CUTOFF))
    client.get.assert_awaited_once()
    assert client.get.call_args.kwargs["params"]["q"].startswith("site:www.reddit.com/r/Example/ ")
    assert result.status == "success" and len(result.items) == 1
    item = result.items[0]
    assert item.id.startswith("reddit:index:")
    assert item.source_type == SourceType.REDDIT
    assert item.metadata["via"] == "google_news_index"
    assert "score" not in item.metadata and not item.comments
    assert item.profile == "tech-news" and item.metadata["subreddit"] == "Example"
    assert str(item.url) == "https://news.google.com/item-1"


@pytest.mark.parametrize("enabled,provider", [(False, "yfinance"), (True, "fmp"), (True, "yfinance")])
def test_openbb_fallback_is_opt_in_and_attributed(monkeypatch, enabled, provider):
    client = feed()
    config = OpenBBConfig(watchlists=[{"name": "Watch", "provider": provider, "symbols": ["MSFT", "NVDA"],
                                       "fetch_limit": 2, "profile": "finance-news"}], news_fallback=enabled)
    scraper = OpenBBScraper(config, client)
    empty = type("EmptyDataError", (RuntimeError,), {})()
    obb = Mock()
    obb.news.company.side_effect = empty
    monkeypatch.setattr(scraper, "_try_import_obb", lambda: obb)
    result = asyncio.run(scraper.fetch(CUTOFF))
    if enabled and provider == "yfinance":
        assert len(result.items) == 2 and result.status == "success"
        assert all(item.source_type == SourceType.GOOGLE_NEWS for item in result.items)
        assert result.items[0].metadata["provider"] == "google_news_index"
        assert result.items[0].metadata["watchlist"] == "Watch"
        assert result.items[0].profile == "finance-news"
        assert client.get.call_args.kwargs["params"]["q"].startswith("MSFT OR NVDA ")
    else:
        client.get.assert_not_called()
        assert result.status == "failure"


@pytest.mark.parametrize("status,delay,requests", [
    (429, "8", 2), (429, "60", 1), (429, "", 1),
    (502, "8", 2), (503, "8", 2), (503, "11", 1),
])
def test_gdelt_at_most_one_short_retry(scraper_sleep, status, delay, requests):
    get = AsyncMock(return_value=httpx.Response(
        status, headers={"Retry-After": delay}, request=httpx.Request("GET", "https://api.gdeltproject.org")
    ))
    source = GDELTScraper(GDELTConfig(enabled=True), SimpleNamespace(get=get))
    result = asyncio.run(source.fetch(CUTOFF))
    assert result.status == "failure" and get.await_count == requests
    if requests > 1:
        scraper_sleep.assert_awaited_once_with(8)
    else:
        scraper_sleep.assert_not_awaited()
