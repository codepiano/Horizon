"""Offline protocol and configuration tests for the local source editor."""

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import socket
from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.testclient import TestClient

from src.mcp.http_server import create_app
from src.mcp.source_settings import InvalidSettings, source_list, update_source
from src.scrapers.collector import FetchReport, SourceFetchOutcome
from src.scrapers.public_feed import public_feed_url, verify_public_request

BASE = "http://127.0.0.1:34992"
TOKEN = "private-http-test-" * 3
HEADERS = {"Origin": BASE, "X-Horizon-Request": "1"}
TEMPLATE = Path(__file__).resolve().parents[1] / "tooling/service-config.example.json"


@pytest.fixture
def data():
    value = json.loads(TEMPLATE.read_text())
    value["collection"]["start_interval_ms"] = 0
    value["ai"]["chatgpt_account"] = "private-account"
    value["sources"]["rss"][0]["category"] = "archive"
    return value


@pytest.fixture
def file(tmp_path, data):
    path = tmp_path / "data/config.json"
    path.parent.mkdir()
    path.write_text(json.dumps(data))
    return path


@pytest.fixture
def client(tmp_path, file, monkeypatch):
    monkeypatch.setattr("src.mcp.sources_admin.reader_status",
                        AsyncMock(return_value={"authorized": True, "permanent": True}))
    app = create_app(tmp_path, 34992, TOKEN)
    with TestClient(app, base_url=BASE, client=("127.0.0.1", 55500)) as http:
        yield http


def snapshot(client):
    resp = client.get("/api/sources", headers=HEADERS)
    assert resp.status_code == 200 and "private-account" not in resp.text and TOKEN not in resp.text
    return resp.json()


def form(client, kind):
    view = snapshot(client)
    group = next(g for g in view["groups"] if g["kind"] == kind)
    return {"kind": kind, "version": view["version"], "settings": group["settings"]}


def test_static_and_api_guard_do_not_weaken_mcp(client):
    for asset in ("/", "/sources.js", "/sources.css"):
        page = client.get(asset)
        assert page.status_code == 200
        assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
        assert page.headers["cache-control"] == "no-store"
        assert TOKEN not in page.text and "private-account" not in page.text
        assert client.get(asset, headers={"Origin": "null"}).status_code == 403
    assert client.get("/api/sources").status_code == 403
    assert client.get("/mcp", headers={**HEADERS, "Authorization": "Bearer " + TOKEN}).status_code == 403
    assert client.get("/data/config.json").status_code == 401
    assert client.options("/api/sources", headers=HEADERS).status_code == 403
    assert client.get("/api/sources", headers={"X-Horizon-Request": "1"}).status_code == 200
    for extra in ({"Host": "elsewhere"}, {"Origin": "http://127.0.0.1:4310"},
                  {"Sec-Fetch-Site": "cross-site"}, {"X-Horizon-Request": "0"}):
        assert client.get("/api/sources", headers={**HEADERS, **extra}).status_code == 403
    for headers in ({"X-Horizon-Request": "1"}, {"Origin": BASE}, {**HEADERS, "Content-Type": "text/plain"}):
        assert client.post("/api/sources", headers=headers, json={}).status_code == 403


@pytest.mark.parametrize("kind", ["hackernews", "rss", "github", "telegram", "reddit",
                                   "twitter", "google_news", "gdelt", "openbb"])
def test_every_source_round_trips_and_keeps_original_config(client, file, kind):
    before = json.loads(file.read_text())
    edit = form(client, kind)
    assert client.post("/api/sources", headers=HEADERS, json=edit).status_code == 200
    assert form(client, kind)["settings"] == edit["settings"]
    after = json.loads(file.read_text())
    assert before["ai"] == after["ai"]
    assert before["processing"] == after["processing"]
    for other, value in before["sources"].items():
        if other != kind:
            assert after["sources"][other] == value


def test_save_atomic_backup_and_stale_draft_rejected(client, file, tmp_path):
    raw = file.read_bytes()
    draft = form(client, "rss")
    draft["settings"]["entries"] = [draft["settings"]["entries"][0]]
    draft["settings"]["entries"][0]["name"] = "新的名称"
    fresh = {**draft["settings"]["entries"][0], "id": None, "url": "https://example.net/rss", "name": "新增"}
    draft["settings"]["entries"].append(fresh)
    result = client.post("/api/sources", headers=HEADERS, json=draft)
    assert result.status_code == 200 and result.json()["version"] != draft["version"]
    backup = tmp_path / ".runtime/sources-previous.json"
    assert backup.read_bytes() == raw
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in (file, backup))
    saved = json.loads(file.read_text())["sources"]["rss"]
    assert saved[0]["name"] == "新的名称" and saved[0]["category"] == "archive"
    assert saved[1]["public_only"] and "category" not in saved[1]
    assert not list(file.parent.glob(".sources-*"))
    stale = client.post("/api/sources", headers=HEADERS, json=draft)
    assert stale.status_code == 409 and stale.json()["stale"]


def test_locked_private_feed_never_sent_to_browser_or_rewritten(client, data, file):
    edit = form(client, "rss")
    data["sources"]["rss"][0]["url"] = "https://feeds.example.org/rss?token=private-url"
    file.write_text(json.dumps(data))
    view = snapshot(client)
    assert "private-url" not in json.dumps(view)
    rss = next(g for g in view["groups"] if g["kind"] == "rss")
    assert rss["locked"] and "settings" not in rss
    edit["version"] = view["version"]
    assert client.post("/api/sources", headers=HEADERS, json=edit).status_code == 422
    other = form(client, "gdelt")
    other["settings"]["enabled"] = False
    assert client.post("/api/sources", headers=HEADERS, json=other).status_code == 200
    assert json.loads(file.read_text())["sources"]["rss"] == data["sources"]["rss"]


@pytest.mark.parametrize("field,value", [("enabled", 1), ("fetch_limit", 31), ("fetch_limit", True),
                                         ("profile", "../"), ("mode", "apify"), ("cookie_dir", "/tmp"),
                                         ("entries", [{"id": None, "user": "account"}]),
                                         ("entries", [{"id": -1, "user": "valid"}]),
                                         ("entries", [{"id": None, "user": "a"}, {"id": None, "user": "@A"}])])
def test_strict_server_side_checks_are_nonmutating(client, file, field, value):
    before = file.read_bytes()
    edit = form(client, "twitter")
    edit["settings"][field] = value
    response = client.post("/api/sources", headers=HEADERS, json=edit)
    assert response.status_code == 422
    assert file.read_bytes() == before


def test_bad_json_or_unexpected_properties_rejected(client):
    assert client.post("/api/sources", headers=HEADERS, json=[]).status_code == 422
    body = {**form(client, "twitter"), "ai": {"provider": "private-setting"}}
    assert client.post("/api/sources", headers=HEADERS, json=body).status_code == 422
    assert client.post("/api/sources", headers=HEADERS, json={"body": " " * 100000}).status_code == 422


def test_preview_uses_saved_source_only_and_never_records_or_leaks_failure(client, file, tmp_path, monkeypatch):
    async def fake(collector, since):
        assert collector.config.sources.enabled_target_counts() == {"rss": 2}
        return FetchReport([SourceFetchOutcome("RSS", "failure", error="429 private-upstream")])

    monkeypatch.setattr("src.scrapers.collector.SourceCollector.fetch", fake)
    before = file.read_bytes()
    payload = {"kind": "rss", "version": snapshot(client)["version"], "hours": 72}
    response = client.post("/api/preview", headers=HEADERS, json=payload)
    assert response.status_code == 200 and "private-upstream" not in response.text
    assert response.json()["code"] == "RATE_LIMITED"
    assert file.read_bytes() == before and not (tmp_path / "data/mcp-runs").exists()
    for invalid in ({"hours": 0}, {"hours": True}, {"version": "old"}, {"extra": True}, {"kind": "twitter"}):
        response = client.post("/api/preview", headers=HEADERS, json={**payload, **invalid})
        assert response.status_code in (409, 422)


def test_github_modes_and_environment_injection(data):
    view = next(g for g in source_list(data) if g["kind"] == "github")["settings"]
    row = view["entries"][0]
    view["entries"].extend([{**row, "id": None, "type": "trending", "target": "Python", "since": "weekly"},
                            {**row, "id": None, "type": "user_events", "target": "@alice"}])
    changed = update_source(data, "github", view)["sources"]["github"]
    assert changed[2]["language"] == "Python" and changed[2]["since"] == "weekly"
    assert changed[3]["username"] == "alice" and "owner" not in changed[3]
    bad = deepcopy(view)
    bad["entries"][0]["target"] = "$" + "{PRIVATE_KEY}"
    with pytest.raises(InvalidSettings):
        update_source(data, "github", bad)


@pytest.mark.parametrize("url", ["file:///private/test", "http://127.0.0.1", "http://localhost/",
                                  "https://user:pass@example.org", "https://example.org/?token=secret",
                                  "http://test.local", "http://[::1]/", "http://127.1", "http://2130706433",
                                  "https://example.org/%24%7BENV%7D", "https://example.org:4321/feed"])
def test_public_feed_url_rejects_credentials_and_non_public_addresses(url):
    with pytest.raises(ValueError):
        public_feed_url(url)


def test_public_feed_checks_mixed_dns_and_redirects(monkeypatch):
    async def run():
        req = httpx.Request("GET", "https://example.org/feed")
        lookup = AsyncMock(return_value=[(socket.AF_INET, 1, 6, "", ("1.1.1.1", 443))])
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", lookup)
        await verify_public_request(req)
        lookup.return_value.append((socket.AF_INET, 1, 6, "", ("192.168.1.1", 443)))
        with pytest.raises(ValueError):
            await verify_public_request(req)
        with pytest.raises(ValueError):
            await verify_public_request(httpx.Request("GET", "http://localhost/private"))
    asyncio.run(run())


@pytest.mark.parametrize("queries", [["--help"], ["a\nb"], ["${SECRET}"], ["   "], ["x", "x"],
                                     ["😀" * 257], ["x", " x "], "query", [1]])
def test_x_queries_are_validated_before_writing(client, file, queries):
    before = file.read_bytes()
    edit = form(client, "twitter")
    edit["settings"]["keywords"] = queries
    assert client.post("/api/sources", headers=HEADERS, json=edit).status_code == 422
    assert file.read_bytes() == before


def test_x_search_save_and_preview_without_accounts(client, file, monkeypatch):
    edit = form(client, "twitter")
    edit["settings"].update(enabled=True, entries=[], keywords=["  AI lang:zh ", "AI from:example"])
    assert client.post("/api/sources", headers=HEADERS, json=edit).status_code == 200
    saved = json.loads(file.read_text())["sources"]["twitter"]
    assert saved["users"] == [] and saved["keywords"] == ["AI lang:zh", "AI from:example"]
    edit = form(client, "twitter")
    assert edit["settings"]["keywords"] == saved["keywords"]
    monkeypatch.setattr("src.scrapers.octoscope_search.search", AsyncMock(return_value=[
        {"id": "1234567890123", "author": "@example", "text": "AI", "publishedAt": datetime.now(timezone.utc).isoformat()}
    ]))
    response = client.post("/api/preview", headers=HEADERS, json={
        "kind": "twitter", "version": edit["version"], "hours": 24,
    }).json()
    assert response["count"] == 1 and not response["accounts"]
    assert response["keywords"] == [{"query": q, "count": 1, "failed": False} for q in saved["keywords"]]
    assert "AI lang:zh" in response["items"][0]["label"]
    edit["settings"]["keywords"] = []
    assert client.post("/api/sources", headers=HEADERS, json=edit).status_code == 422


def test_many_searches_round_trip_without_losing_accounts_or_late_matches(client, file, monkeypatch):
    keywords = [f"topic {i}" for i in range(64)]
    edit = form(client, "twitter")
    accounts = edit["settings"]["entries"]
    edit["settings"].update(enabled=True, keywords=keywords)
    assert client.post("/api/sources", headers=HEADERS, json=edit).status_code == 200
    saved = form(client, "twitter")
    assert saved["settings"]["keywords"] == keywords and saved["settings"]["entries"] == accounts
    assert json.loads(file.read_text())["sources"]["twitter"]["keywords"] == keywords
    monkeypatch.setattr("src.scrapers.octoscope.query_reader", AsyncMock(return_value={"posts": []}))
    search = AsyncMock(return_value=[{"id": "123456789012345", "author": "example", "text": "body",
                                     "publishedAt": datetime.now(timezone.utc).isoformat()}])
    monkeypatch.setattr("src.scrapers.octoscope_search.search", search)
    report = client.post("/api/preview", headers=HEADERS, json={
        "kind": "twitter", "version": saved["version"], "hours": 24,
    }).json()
    assert report["status"] == "success" and report["count"] == 1
    assert [call.args[0] for call in search.await_args_list] == keywords
    assert len(report["keywords"]) == 64
    assert report["items"][0]["label"].endswith(keywords[-1])


def test_preview_uses_no_overall_deadline_and_continues_after_a_search_timeout(client, file, monkeypatch):
    keywords = [f"topic {i}" for i in range(9)]
    edit = form(client, "twitter")
    user = edit["settings"]["entries"][0]["user"]
    edit["settings"].update(enabled=True, keywords=keywords)
    assert client.post("/api/sources", headers=HEADERS, json=edit).status_code == 200
    saved = file.read_bytes()
    stamp = datetime.now(timezone.utc).isoformat()
    monkeypatch.setattr("src.scrapers.octoscope.query_reader", AsyncMock(return_value={"posts": [
        {"user": user, "id": "123456789012345", "text": "account", "publishedAt": stamp}
    ]}))
    calls = []

    async def search(query, limit):
        calls.append(query)
        if query == keywords[1]:
            raise TimeoutError("private message")
        if query == keywords[6]:
            await asyncio.sleep(0.02)
        return [{"id": "123456789012346", "author": "example", "text": "search", "publishedAt": stamp}]

    monkeypatch.setattr("src.scrapers.octoscope_search.search", search)
    report = client.post("/api/preview", headers=HEADERS, json={
        "kind": "twitter", "version": form(client, "twitter")["version"], "hours": 24,
    }).json()
    assert report["status"] == "partial_failure" and report["count"] == 2
    assert calls == keywords and report["accounts"][user] == 1
    assert report["failed"] == 1 and "unfinished" not in report
    assert report["keywords"][1]["timedOut"] and report["keywords"][5]["count"] == 1
    assert all(not k["failed"] and k["count"] == 1 for k in report["keywords"][6:])
    assert "private message" not in str(report)
    assert file.read_bytes() == saved


def test_pool_settings_round_trip_only_changes_collection(client, file, tmp_path):
    before = file.read_bytes()
    view = snapshot(client)
    assert view["pool"]["kind"] == "collection"
    body = {"kind": "collection", "settings": {"concurrency": 2, "start_interval_ms": 750},
            "version": view["version"]}
    reply = client.post("/api/sources", headers=HEADERS, json=body)
    assert reply.status_code == 200 and snapshot(client)["pool"]["settings"] == body["settings"]
    expected = json.loads(before)
    expected["collection"].update(body["settings"])
    assert json.loads(file.read_text()) == expected
    assert (tmp_path / ".runtime/sources-previous.json").read_bytes() == before
    assert client.post("/api/sources", headers=HEADERS, json=body).status_code == 409
    body["version"] = snapshot(client)["version"]
    for bad in [{"concurrency": 0}, {"concurrency": 33}, {"concurrency": True}, {"start_interval_ms": -1},
                {"start_interval_ms": 1.2}, {"time_window_hours": 10}, {"ai": "forbidden"}]:
        req = {**body, "settings": {**body["settings"], **bad}}
        assert client.post("/api/sources", headers=HEADERS, json=req).status_code == 422
    assert json.loads(file.read_text()) == expected


def test_stoppable_multi_preview_retains_completed_sources_and_releases_lock(client, file, tmp_path, monkeypatch):
    from src.scrapers.base import FetchResult
    from src.scrapers.pool import scheduled

    async def ready(self, since):
        await scheduled(asyncio.sleep, 0)
        return FetchResult(successful=1)

    async def pending(self, since):
        await scheduled(asyncio.Event().wait)

    monkeypatch.setattr("src.scrapers.hackernews.HackerNewsScraper.fetch", ready)
    monkeypatch.setattr("src.scrapers.rss.RSSScraper.fetch", pending)
    before = file.read_bytes()
    assert client.get("/api/preview").status_code == 403
    assert client.get("/api/preview", headers=HEADERS).status_code == 404
    body = {"version": snapshot(client)["version"], "hours": 72, "kinds": ["rss", "hackernews"]}
    for bad in [[], ["rss", "rss"], ["unknown"], ["twitter"], ["collection"], [1], "rss"]:
        assert client.post("/api/preview", headers=HEADERS, json={**body, "kinds": bad}).status_code == 422
    result = client.post("/api/preview", headers=HEADERS, json=body)
    assert result.status_code == 202
    job_id = result.json()["id"]
    assert snapshot(client)["previewId"] == job_id
    assert client.get("/healthz").json()["busy"]
    for _ in range(100):
        job = client.get("/api/preview", headers=HEADERS).json()
        if "hackernews" in job["results"]:
            break
    assert job["results"]["hackernews"]["status"] == "empty"
    assert job["status"] == "running" and job["pool"]["sources_done"] == 1
    assert client.post("/api/preview", headers=HEADERS, json=body).status_code == 409
    stop = {"action": "stop", "id": job_id}
    assert client.post("/api/preview", headers=HEADERS, json={**stop, "id": "old"}).status_code == 409
    stopped = client.post("/api/preview", headers=HEADERS, json=stop).json()
    assert stopped["status"] == "stopped" and set(stopped["results"]) == {"hackernews"}
    assert not stopped["pool"]["active"] and not stopped["pool"]["waiting"]
    assert not client.get("/healthz").json()["busy"]
    assert file.read_bytes() == before and not (tmp_path / "data/mcp-runs").exists()
    edit = form(client, "twitter")
    assert client.post("/api/sources", headers=HEADERS, json=edit).status_code == 200
    assert client.get("/api/preview", headers=HEADERS).status_code == 404
