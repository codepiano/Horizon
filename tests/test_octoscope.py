"""The X source talks to a fixed, local JSON reader, never to a cookie API."""

import asyncio
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.models import TwitterConfig
from src.scrapers import octoscope

SINCE = datetime(2026, 12, 20, tzinfo=timezone.utc)


def fetch(users, **kwargs):
    source = TwitterConfig(mode="octoscope", users=users, **kwargs)
    return asyncio.run(octoscope.OctoScopeScraper(source, None).fetch(SINCE))


def test_reader_rechecks_author_date_limit_and_post_identity(monkeypatch):
    calls = []

    async def query(payload):
        calls.append(payload["users"])
        assert payload == {"action": "posts", "users": [("example", "other")[len(calls)-1]],
                           "since": int(SINCE.timestamp() * 1000), "limit": 1}
        row = {"user": "example", "id": "1", "text": "body", "truncated": True,
               "publishedAt": "2026-12-21T12:00:00+00:00"}
        return {"posts": [
            dict(row, user="unexpected"), dict(row, publishedAt="2025-12-21T12:00:00+00:00"),
            dict(row, publishedAt="invalid"), dict(row, id="../other"), row, row, dict(row, id="2"),
            dict(row, id="3", user="other", originalUser="alice", originalId="42"),
        ]}

    monkeypatch.setattr(octoscope, "query_reader", query)
    result = fetch(["@Example", "example", "Other"], fetch_limit=1)
    assert calls == [["example"], ["other"]]
    assert result.status == "success"
    assert result.successful == 2
    assert [item.id for item in result.items] == ["twitter:tweet:1", "twitter:tweet:3"]
    assert str(result.items[0].url) == "https://x.com/example/status/1"
    assert result.items[0].metadata["truncated"] is True
    assert result.items[1].metadata["original_url"] == "https://x.com/alice/status/42"


def test_reader_never_includes_private_exceptions(monkeypatch):
    async def unavailable(payload):
        raise RuntimeError("private-auth")

    monkeypatch.setattr(octoscope, "query_reader", unavailable)
    result = fetch(["example"])
    assert result.status == "failure"
    assert "private-auth" not in str(result.failures)
    assert asyncio.run(octoscope.reader_status()) == {"authorized": False, "code": "READER_UNAVAILABLE"}


@pytest.mark.parametrize("code", ["X_LOGIN_REQUIRED", "X_VERIFICATION_REQUIRED", "X_RATE_LIMITED",
                                  "VAULT_SCOPE_CHANGED"])
def test_reader_stops_without_marking_remaining_profiles_successful(monkeypatch, code):
    async def rejected(payload):
        assert payload["users"] == ["one"]
        return {"failures": [{"user": "one", "code": code}], "posts": []}

    monkeypatch.setattr(octoscope, "query_reader", rejected)
    result = fetch(["one", "two"])
    assert result.status == "failure"
    assert code in result.failures["one"]


def test_reader_subprocess_is_local_and_gets_no_credentials(monkeypatch, tmp_path):
    script = tmp_path / "reader.mjs"
    script.touch()
    monkeypatch.setenv("APIFY_TOKEN", "private")
    monkeypatch.setenv("GATEWAY_TOKEN", "private")
    monkeypatch.setattr(octoscope, "reader_path", lambda: script)

    class Reader:
        returncode = 0

        async def communicate(self, payload):
            assert json.loads(payload) == {"action": "status"}
            return b'{"version":1,"ok":true,"authorized":true,"permanent":true,"token":"private"}', b""

    async def create(*args, **kwargs):
        assert args == ("node", str(script))
        assert not {"APIFY_TOKEN", "GATEWAY_TOKEN"} & kwargs["env"].keys()
        return Reader()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    assert asyncio.run(octoscope.reader_status()) == {"authorized": True, "permanent": True}


def test_invalid_handle_cannot_be_passed_to_reader(monkeypatch):
    async def query(payload):
        pytest.fail("must not invoke the reader")

    monkeypatch.setattr(octoscope, "query_reader", query)
    assert fetch(["https://x.com/user"]).status == "failure"


def test_keyword_search_merges_timelines_and_preserves_query_matches(monkeypatch):
    tweet_id = "1234567890123456789"
    stamp = "Mon Dec 21 12:00:00 +0000 2026"

    async def profiles(payload):
        return {"posts": [{"user": "example", "id": tweet_id, "publishedAt": "2026-12-21T12:00:00Z",
                           "text": "full post", "originalUser": "alice", "originalId": "42"}]}

    async def search(query, limit):
        assert limit == 5
        if query == "unavailable":
            raise RuntimeError("private details")
        row = {"id": tweet_id, "author": "@Example", "text": "preview", "truncated": True,
               "publishedAt": stamp, "url": "https://example.org"}
        return [row, row, dict(row, id="9876543210123456789", author="@other"),
                dict(row, id="1234567890", publishedAt="2020-01-01T00:00:00Z"),
                dict(row, id="1234567891", author="@bad/path")]

    monkeypatch.setattr(octoscope, "query_reader", profiles)
    monkeypatch.setattr("src.scrapers.octoscope_search.search", search)
    result = fetch(["example"], keywords=["人工智能 lang:zh", "unavailable", "AI"], fetch_limit=5)
    assert result.status == "partial_failure" and result.successful == 3
    assert result.failures == {"search:1": "RuntimeError: X_SEARCH_FAILED"}
    first, second = result.items
    assert first.content == "full post" and first.metadata["original_author"] == "alice"
    assert first.metadata["search_queries"] == second.metadata["search_queries"] == ["人工智能 lang:zh", "AI"]
    assert second.author == "other" and second.metadata["truncated"]
    assert str(second.url) == "https://x.com/other/status/9876543210123456789"


def test_keyword_only_skips_vault_and_does_not_lose_items_when_profiles_fail(monkeypatch):
    calls = []

    async def unavailable(payload):
        calls.append(payload)
        raise RuntimeError("VAULT_GRANT_REQUIRED")

    async def search(query, limit):
        return [{"id": "12345678901", "author": "@example", "text": "news", "publishedAt": "2026-12-21T00:00:00Z"}]

    monkeypatch.setattr(octoscope, "query_reader", unavailable)
    monkeypatch.setattr("src.scrapers.octoscope_search.search", search)
    assert fetch([], keywords=["AI"]).status == "success"
    assert not calls
    result = fetch(["someone"], keywords=["AI"])
    assert len(calls) == 1 and result.status == "partial_failure" and len(result.items) == 1
    assert result.items[0].metadata["backend"] == "opencli"


def test_octoscope_search_abort_is_a_single_timeout_not_a_preview_deadline(monkeypatch):
    session = AsyncMock()
    session.call_tool.side_effect = [
        SimpleNamespace(isError=True, structuredContent={"error": {"code": "SEARCH_ABORTED"}}),
        SimpleNamespace(isError=False, structuredContent={"status": "completed", "provider": "opencli", "items": []}),
    ]
    transport = MagicMock()
    transport.return_value.__aenter__.return_value = (None, None, None)
    client = MagicMock()
    client.return_value.__aenter__.return_value = session
    monkeypatch.setattr("src.scrapers.octoscope_search.streamable_http_client", transport)
    monkeypatch.setattr("src.scrapers.octoscope_search.ClientSession", client)
    result = fetch([], keywords=["first", "second"])
    assert result.failures == {"search:0": "TimeoutError: X_SEARCH_TIMEOUT"}
    assert result.successful == 1 and session.call_tool.await_count == 2


def test_many_keywords_continue_past_single_request_timeout(monkeypatch):
    keywords = [f"query {i}" for i in range(80)]
    calls = []

    async def search(query, limit):
        calls.append((query, limit))
        if query == keywords[5]:
            raise TimeoutError("private details")
        return [{"id": "123456789012345", "author": "writer", "text": "body",
                 "publishedAt": "2026-12-21T00:00:00Z"}]

    monkeypatch.setattr("src.scrapers.octoscope_search.search", search)
    result = fetch([], keywords=keywords, fetch_limit=1)
    assert calls == [(q, 1) for q in keywords]
    assert result.successful == 79 and result.status == "partial_failure"
    assert result.failures == {"search:5": "TimeoutError: X_SEARCH_TIMEOUT"}
    assert len(result.items) == 1
    assert result.items[0].metadata["search_queries"] == keywords[:5] + keywords[6:]


def test_cancelling_stops_the_current_search_without_starting_another_query(monkeypatch):
    async def run():
        calls = []
        entered = asyncio.Event()

        async def search(query, limit):
            calls.append(query)
            entered.set()
            await asyncio.Event().wait()

        monkeypatch.setattr("src.scrapers.octoscope_search.search", search)
        source = TwitterConfig(mode="octoscope", keywords=["first", "second"])
        task = asyncio.create_task(octoscope.OctoScopeScraper(source, None).fetch(SINCE))
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert calls == ["first"]

    asyncio.run(run())

def test_slow_profile_does_not_drop_completed_or_pending_accounts(monkeypatch):
    calls = []

    async def query(payload):
        name, = payload["users"]
        calls.append(name)
        if name == "two":
            raise TimeoutError("private")
        return {"posts": [{"user": name, "id": str(len(calls)), "text": "post",
                           "publishedAt": "2026-12-21T12:00:00Z"}]}

    monkeypatch.setattr(octoscope, "query_reader", query)
    result = fetch(["one", "two", "three"])
    assert calls == ["one", "two", "three"]
    assert result.failures == {"two": "RuntimeError: READER_TIMEOUT"}
    assert [item.author for item in result.items] == ["one", "three"]
