"""Offline reader, job and isolated pipeline tests. Never contact a provider."""

import asyncio
from datetime import date, datetime, timezone
import json
from pathlib import Path
import shutil
from unittest.mock import AsyncMock

import pytest
from starlette.testclient import TestClient

from src.mcp.http_server import create_app
from src.mcp.reader_api import ReaderJobs
from src.mcp.reading import ReadingRoom, digest_nodes, item_view
from src.mcp.run_store import RunStore
from src.mcp.service import HorizonPipelineService
from src.mcp.source_settings import InvalidSettings
from src.models import ContentItem
from src.scrapers.collector import FetchReport, SourceFetchOutcome

BASE = "http://127.0.0.1:34995"
HEADERS = {"Origin": BASE, "X-Horizon-Request": "1"}
ROOT = Path(__file__).resolve().parents[1]
PRIVATE = "private-example-account"
STORY = {
    "id": "rss:blog:1", "source_type": "rss", "title": "First post", "url": "https://example.org/post",
    "content": "An interesting article", "author": "Lin", "published_at": "2026-04-03T10:30:00Z",
    "metadata": {"feed_name": "技术", "internal": PRIVATE, "discussion_url": "javascript:alert(1)"},
    "comments": [{"author": "Reader", "text": "Excellent"}],
}


@pytest.fixture
def store(tmp_path):
    (tmp_path / "data").mkdir()
    template = json.loads((ROOT / "tooling/service-config.example.json").read_text())
    template["ai"]["chatgpt_account"] = PRIVATE
    (tmp_path / "data/config.json").write_text(json.dumps(template))
    return RunStore(tmp_path / "data/mcp-runs")


@pytest.fixture
def client(tmp_path, store):
    app = create_app(tmp_path, 34995, "http-secret-test-" * 3)
    with TestClient(app, base_url=BASE, client=("127.0.0.1", 51234)) as http:
        yield http


def seed(store, name="batch"):
    store.create_run(name)
    items = [{**STORY, "title": "Example " + str(i)} for i in range(30)]
    items.append({**STORY, "title": "短消息", "source_type": "twitter", "author": "alice",
                  "metadata": {"truncated": True, "original_url": "https://x.com/bob/status/123"}})
    store.save_items(name, "raw", items)
    store.update_meta(name, {
        "hours": 24, "raw_count": len(items), "chatgpt_account": PRIVATE, "horizon_path": str(store.root),
        "fetch_report": {"sources": [
            {"source": "RSS Feeds", "status": "success", "item_count": 30},
            {"source": "Twitter", "status": "partial_failure", "item_count": 1, "error": PRIVATE},
            {"source": PRIVATE, "status": "failure", "item_count": 0},
        ]},
    })


def test_three_pages_client_guard_and_no_secrets(client, store):
    seed(store)
    for path in ("/", "/results", "/digests", "/reading.js", "/reading.css"):
        response = client.get(path)
        assert response.status_code == 200 and PRIVATE not in response.text
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        if "." not in path:
            assert response.text.count('aria-current="page"') == 1
            assert "{{" not in response.text
            assert all(f'href="{link}"' in response.text for link in ("/", "/results", "/digests"))
    for path in ("/api/library", "/api/results", "/api/item", "/api/jobs", "/api/digest"):
        assert client.get(path).status_code == 403
        assert client.get(path, headers={**HEADERS, "Origin": "https://external.example"}).status_code == 403
        assert client.get(path, headers={**HEADERS, "sec-fetch-site": "cross-site"}).status_code == 403
        assert client.get(path, headers={**HEADERS, "Host": "test.example"}).status_code == 403
        assert client.options(path, headers=HEADERS).status_code == 403
    response = client.get("/api/library", headers=HEADERS)
    assert response.headers["cache-control"] == "no-store"
    assert PRIVATE not in response.text and str(store.root) not in response.text
    run, = response.json()["runs"]
    assert run["stages"] == {"raw": 31}
    assert run["outcomes"][-1] == {"name": "Twitter", "count": 1, "status": "partial_failure"}
    assert len(run["outcomes"]) == 2


def test_lookup_and_filters_keep_original_positions(client, store):
    seed(store)
    def get(path):
        result = client.get("/api/" + path, headers=HEADERS)
        assert result.status_code == 200
        assert PRIVATE not in result.text and "javascript:" not in result.text
        return result.json()
    page = get("results?run=batch&page=2")
    assert page["total"] == 31 and len(page["items"]) == 6 and page["pageSize"] == 25
    assert page["sources"] == {"rss": 30, "twitter": 1}
    assert get("results?run=batch&q=技&source=rss")["total"] == 30
    assert get("results?run=batch&q=ARTICLE")["total"] == 31
    assert not get("results?run=batch&source=rss&q=短消息")["items"]
    post, = get("results?run=batch&q=Alice")["items"]
    assert post["truncated"] and post["index"] == 30 and post["author"] == "@alice"
    assert "content" not in post and "comments" not in post
    item = get("item?run=batch&stage=raw&index=30")
    assert item["original"] == "https://x.com/bob/status/123" and item["comments"][0]["author"] == "Reader"
    assert get("item?run=batch&stage=raw&index=0")["discussion"] is None
    store.save_items("batch", "scored", [{**STORY, "processing": {
        "analysis": {"score": 8.7, "reason": "Test reason", "summary": "很有趣", "tags": ["程序"]},
        "artifacts": {"zh": {"title": "本地化", "blocks": [{"title": "背景", "content": "简述"}],
                             "sources": [{"title": "文章", "url": "https://example.org/"}]}},
    }}])
    assert get("results?run=batch&stage=scored&q=很有趣")["total"] == 1
    story = get("item?run=batch&stage=scored&index=0")
    assert story["score"] == 8.7 and story["localized"] == "本地化" and story["content"] == STORY["content"]
    assert story["blocks"][0]["body"] == "简述" and story["references"][0]["title"] == "文章"


def test_public_social_feeds_are_named_and_filterable(client, store):
    store.create_run("social")
    store.save_items("social", "raw", [
        {**STORY, "source_type": "bluesky", "metadata": {"query": "open source LLM", "handle": "bsky.app"}},
        {**STORY, "source_type": "mastodon", "metadata": {"hashtag": "科学", "instance": "mastodon.social"}},
    ])
    names = ["Bluesky", "Mastodon"]
    store.update_meta("social", {"raw_count": 2, "fetch_report": {"sources": [
        {"source": name, "status": "success", "item_count": 1} for name in names
    ]}})
    outcomes = client.get("/api/library", headers=HEADERS).json()["runs"][0]["outcomes"]
    assert [item["name"] for item in outcomes] == names
    for kind, label in [("bluesky", "搜索 · open source LLM"), ("mastodon", "#科学 · mastodon.social")]:
        result = client.get("/api/results", params={"run": "social", "source": kind}, headers=HEADERS).json()
        assert result["total"] == 1 and result["items"][0]["label"] == label
    assert item_view({"source_type": "bluesky", "metadata": {"handle": "bsky.app"}})["label"] == "@bsky.app"
    assert item_view({"source_type": "mastodon", "metadata": {
        "acct": "alice@other.org", "instance": "example.org"}})["label"] == "@alice@other.org"


def test_provider_provenance_and_links():
    assert item_view({**STORY, "metadata": {"via": "google_news_index"}})["indexOnly"]
    fallback = item_view({**STORY, "source_type": "google_news",
                          "metadata": {"provider": "google_news_index", "watchlist": "MSFT"}})
    assert fallback["source"] == "openbb" and fallback["fallback"]
    for url in ("file:///etc/passwd", "https://user:pw@example.net", "http://host/?api_key=private",
                "https://host/?token=x", "data:plain,foo", "//external.net/post", "ftp://host"):
        assert not item_view({**STORY, "url": url})["url"]


def test_multiple_editions_archive_and_markup(client, store):
    for name in ("one", "two"):
        seed(store, name)
        store.save_summary(name, "zh", "# 正文 " + name)
        store.update_meta(name, {"summary_language": "zh", "summary_date": "2026-04-04",
                                 "summary_generated_at": "2026-04-03T21:00:00Z"})
    archive = store.root.parent / "summaries"
    archive.mkdir()
    (archive / "horizon-2026-04-04-zh.md").write_text("## 本机归档")
    (archive / "something-else.md").write_text(PRIVATE)
    catalog = client.get("/api/library", headers=HEADERS).json()
    assert len(catalog["digests"]) == 3
    assert {d["date"] for d in catalog["digests"]} == {"2026-04-04"}
    for query, snippet in (("run=one", "正文 one"), ("run=two", "正文 two"), ("archive=2026-04-04", "本机归档")):
        assert snippet in client.get("/api/digest?language=zh&" + query, headers=HEADERS).text
    nodes = digest_nodes(
        '**科技新闻**\n1. [目录](#item-tech-news-1)\n\n<a id="item-tech-news-1"></a>\n### [新闻](https://example.org/)\n\n'
        '<script>private()</script><img src="x" onerror="private()"><a href="javascript:private()">Link</a>\n\n'
        '<details><summary>引用</summary><a onclick="private()" href="https://example.org/ref">原文</a></details>'
    )
    payload = json.dumps(nodes)
    assert "private" not in payload and "javascript" not in payload and "onclick" not in payload
    for fragment in ('"tag": "ol"', '"tag": "details"', '"anchor": "item-tech-news-1"',
                     '"href": "#item-tech-news-1"', 'https://example.org/ref'):
        assert fragment in payload


def test_bad_paths_queries_and_invalid_metadata(client, store):
    seed(store)
    store.create_run("unreadable")
    store.write_json("unreadable", "meta.json", [PRIVATE])
    store.create_run("broken")
    (store.root / "broken/meta.json").write_text("not json")
    (store.root / "link").symlink_to(store.root / "batch")
    (store.root / "batch/summary-en.md").symlink_to(store.root.parent / "config.json")
    (store.root / "batch/scored_items.json").symlink_to(store.root.parent / "config.json")
    catalog = client.get("/api/library", headers=HEADERS).json()
    assert catalog["skipped"] == 2 and len(catalog["runs"]) == 1 and not catalog["digests"]
    assert catalog["runs"][0]["stages"] == {"raw": 31}
    for path in ("results?run=batch&stage=scored", "results?run=../config", "results?run=link",
                 "results?run=batch&stage=meta", "results?run=batch&source=invalid", "results?run=batch&page=-1",
                 "results?run=batch&run=batch", "results?run=batch&q=" + "a" * 201, "library?root=other",
                 "item?run=batch&stage=raw&index=-1", "item?run=batch&stage=raw&index=999",
                 "digest?run=batch&language=en", "digest?language=zh&archive=2026-14-18",
                 "digest?run=batch&language=../../config", "digest?run=batch&language=zh&archive=2026-01-01"):
        resp = client.get("/api/" + path, headers=HEADERS)
        assert resp.status_code in (404, 422) and PRIVATE not in resp.text


def test_reject_jobs_without_consent_or_fixed_workspace(client, store):
    seed(store)
    valid = {"action": "digest", "run": "batch", "confirm": True}
    for headers in ({}, {"Origin": BASE}, {"X-Horizon-Request": "1"}, {**HEADERS, "Origin": "null"}):
        assert client.post("/api/jobs", headers=headers, json=valid).status_code == 403
    for body in ({"action": "collect", "hours": False}, {"action": "collect", "hours": 721},
                 {"action": "collect", "hours": 24, "source": "invalid"}, {"action": "digest", "run": "batch"},
                 {**valid, "confirm": 1}, {**valid, "run": ".."}, {**valid, "config_path": "../x"},
                 {**valid, "save_to_horizon_data": True}, {**valid, "language": "en"}):
        assert client.post("/api/jobs", headers=HEADERS, json=body).status_code == 422
    assert client.get("/api/jobs", headers=HEADERS).json() == {"busy": False, "job": None}
    assert set(p.name for p in store.root.iterdir()) == {"batch"}
    store.save_summary("batch", "en", "Existing")
    assert client.post("/api/jobs", headers=HEADERS, json=valid).status_code == 422
    assert store.load_summary("batch", "en") == "Existing"


def test_lock_release_outcomes_and_collect_only(tmp_path, store):
    async def scenario():
        pipeline = AsyncMock()
        pipeline.fetch_items.return_value = {"fetched": 7, "fetch_status": "partial_failure"}
        lock = asyncio.Lock()
        jobs = ReaderJobs(tmp_path, lock, pipeline)
        body = {"action": "collect", "source": "rss", "hours": 24}
        result = await jobs.start(body)
        assert result.status_code == 202 and lock.locked()
        assert (await jobs.start(body)).status_code == 409
        await jobs.task
        assert not lock.locked() and jobs.job["status"] == "complete" and jobs.job["partial"]
        pipeline.fetch_items.assert_awaited_once_with(
            sources=["rss"], run_id=jobs.job["run"], hours=24, horizon_path=str(tmp_path),
            config_path=str(tmp_path / "data/config.json"),
        )
        pipeline.score_items.assert_not_awaited()
        pipeline.fetch_items.return_value = {"fetched": 0, "fetch_status": "failure"}
        await jobs.start(body)
        await jobs.task
        assert jobs.job["status"] == "failed" and not jobs.status()["busy"]
        pipeline.fetch_items.side_effect = RuntimeError(PRIVATE)
        await jobs.start(body)
        await jobs.task
        assert jobs.job["status"] == "failed" and PRIVATE not in str(jobs.status())
        async with lock:
            assert (await jobs.start(body)).status_code == 409

    asyncio.run(scenario())


def test_digest_resume_and_reject_empty_or_unsafe_stages(tmp_path, store):
    async def scenario():
        seed(store)
        pipeline = AsyncMock()
        pipeline.filter_items.return_value = {"kept": 1}
        pipeline.enrich_items.side_effect = RuntimeError(PRIVATE)
        pipeline.generate_summary.return_value = {"items_used": 1}
        jobs = ReaderJobs(tmp_path, asyncio.Lock(), pipeline)
        body = {"action": "digest", "run": "batch", "confirm": True}
        await jobs.start(body)
        await jobs.task
        assert jobs.job["status"] == "failed" and PRIVATE not in str(jobs.status())
        pipeline.generate_summary.assert_not_called()
        store.save_items("batch", "filtered", [STORY])
        pipeline.enrich_items.side_effect = None
        pipeline.enrich_items.return_value = {"status": "success"}
        await jobs.start(body)
        await jobs.task
        assert jobs.job["status"] == "complete"
        pipeline.score_items.assert_awaited_once()
        pipeline.filter_items.assert_awaited_once()
        assert pipeline.enrich_items.await_count == 2
        args = pipeline.generate_summary.await_args.kwargs
        assert args["language"] == "zh" and args["save_to_horizon_data"] is False and args["report_day"] == date.today()
        (store.root / "batch/enriched_items.json").symlink_to(store.root.parent / "config.json")
        with pytest.raises(InvalidSettings):
            await jobs.start(body)
        assert not jobs.writing.locked()
        store.create_run("zero")
        store.save_items("zero", "raw", [])
        with pytest.raises(InvalidSettings):
            await jobs.start({**body, "run": "zero"})
        assert not jobs.writing.locked()

    asyncio.run(scenario())


def test_real_zh_render_from_saved_stage_is_local_and_survives_new_reader(tmp_path, store):
    async def scenario():
        shutil.copytree(ROOT / "profiles", tmp_path / "profiles")
        seed(store)
        store.save_items("batch", "filtered", [])
        store.update_meta("batch", {"filtered_count": 0, "raw_count_before_merge": 31})
        pipeline = HorizonPipelineService(runs_root=store.root)
        jobs = ReaderJobs(tmp_path, asyncio.Lock(), pipeline)
        await jobs.start({"action": "digest", "run": "batch", "confirm": True})
        await jobs.task
        assert jobs.job["status"] == "complete" and jobs.job["count"] == 0
        assert str(date.today()) in store.load_summary("batch", "zh")
        assert store.load_meta("batch")["summary_stage"] == "filtered"
        assert not (store.root.parent / "summaries").exists()
        new_reader = ReadingRoom(tmp_path)
        brief, = new_reader.catalog()["digests"]
        assert brief["date"] == str(date.today()) and brief["run"] == "batch"
        assert "每日速递" in str(new_reader.digest(language="zh", run="batch"))

    asyncio.run(scenario())


def test_preview_is_ephemeral(client, store, monkeypatch):
    record = ContentItem.model_validate({**STORY, "published_at": datetime.now(timezone.utc)})
    result = FetchReport([SourceFetchOutcome("RSS Feeds", "success", [record] * 32)])
    monkeypatch.setattr("src.scrapers.collector.SourceCollector.fetch", AsyncMock(return_value=result))
    version = client.get("/api/sources", headers=HEADERS).json()["version"]
    response = client.post("/api/preview", headers=HEADERS, json={"kind": "rss", "version": version, "hours": 24})
    assert response.status_code == 200 and PRIVATE not in response.text
    assert response.json()["count"] == 32 and len(response.json()["items"]) == 30
    assert response.json()["items"][0]["snippet"] == STORY["content"]
    assert not list(store.root.iterdir())
