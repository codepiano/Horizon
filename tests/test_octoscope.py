"""The X source talks to a fixed, local JSON reader, never to a cookie API."""

import asyncio
from datetime import datetime, timezone
import json

import pytest

from src.models import TwitterConfig
from src.scrapers import octoscope

SINCE = datetime(2026, 12, 20, tzinfo=timezone.utc)


def fetch(users, **kwargs):
    source = TwitterConfig(mode="octoscope", users=users, **kwargs)
    return asyncio.run(octoscope.OctoScopeScraper(source, None).fetch(SINCE))


def test_reader_rechecks_author_date_limit_and_post_identity(monkeypatch):
    async def query(payload):
        assert payload == {"action": "posts", "users": ["example", "other"],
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
