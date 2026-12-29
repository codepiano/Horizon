"""Protocol tests for the managed server, with no live credentials, feeds or ports."""

import json
import os
from pathlib import Path
import shutil

import pytest
from starlette.testclient import TestClient

from src.ai.chatgpt_auth import ChatGPTAuth
from src.mcp.http_server import create_app
from src.orchestrator import HorizonOrchestrator
from src.scrapers.collector import FetchReport, SourceFetchOutcome


TOKEN = "http-test-only-" * 3
HEADERS = {"Authorization": "Bearer " + TOKEN, "Accept": "application/json, text/event-stream"}
BASE = "http://127.0.0.1:34991"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def client(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    shutil.copy(ROOT / "tooling/service-config.example.json", tmp_path / "data/config.json")
    shutil.copytree(ROOT / "profiles", tmp_path / "profiles")
    monkeypatch.setenv("HORIZON_CHATGPT_AUTH_DIR", str(tmp_path / "test-auth"))
    monkeypatch.delenv("HORIZON_MCP_SECRETS_PATH", raising=False)
    monkeypatch.setenv("HORIZON_PATH", str(tmp_path / "other-workspace"))
    app = create_app(tmp_path, 34991, TOKEN)
    with TestClient(app, base_url=BASE, client=("127.0.0.1", 51234)) as http:
        yield http


def rpc(client, method, **params):
    response = client.post("/mcp", headers=HEADERS, json={
        "id": 1, "jsonrpc": "2.0", "method": method, "params": params,
    })
    assert response.status_code == 200
    return response.json()["result"]


def call(client, name, **args):
    result = rpc(client, "tools/call", name=name, arguments=args)
    assert not result.get("isError"), result
    data = result["structuredContent"]
    assert data["ok"] and data["tool"] == name
    return data["data"]


def test_local_probe_is_independent_of_mcp_auth(client):
    for route in ("/healthz", "/control-panel/metrics"):
        status = client.get(route)
        assert status.status_code == 200
        assert status.json()["pid"] == os.getpid()
        assert status.json()["service"] == "horizon"
        assert TOKEN not in status.text
        assert "auth" not in status.text
        assert client.get(route, headers={"Host": "wrong.example"}).status_code == 403
    assert client.post("/mcp").status_code == 401
    assert client.post("/mcp", headers={"Authorization": "Bearer invalid"}).status_code == 401
    for header in ({"Origin": "null"}, {"Origin": BASE}, {"Host": "localhost:34991"}):
        assert client.post("/mcp", headers={**HEADERS, **header}).status_code == 403


def test_reject_empty_token(tmp_path):
    with pytest.raises(ValueError):
        create_app(tmp_path, 34991, "")


def test_fixed_workspace_catalog_and_auth_privacy(client, monkeypatch, tmp_path):
    tools = rpc(client, "tools/list")["tools"]
    assert len(tools) == 12
    assert {t["name"] for t in tools if (t.get("annotations") or {}).get("readOnlyHint")} == {
        "hz_validate_config", "hz_list_runs", "hz_get_run_stage", "hz_get_run_meta",
        "hz_get_run_summary", "hz_get_metrics",
    }
    assert all(t["inputSchema"]["additionalProperties"] is False for t in tools)
    assert not any(key in json.dumps(tools) for key in ("hz_send_webhook", "horizon_path", "config_path"))
    assert rpc(client, "resources/list")["resources"] == []
    monkeypatch.setattr(ChatGPTAuth, "status", lambda *_: {
        "issuer": "hidden-id", "email": "private@example.org", "client_id": "hidden-id", "connected": True, "plan_usage": True,
    })
    config = call(client, "hz_validate_config")
    assert config["ai"]["auth"] == {"connected": True, "plan_usage": True}
    assert config["enabled_sources"] == [
        "github", "hackernews", "rss", "reddit", "telegram", "openbb", "gdelt", "google_news",
    ]
    assert not any(value in json.dumps(config) for value in ("hidden-id", "private@", str(tmp_path)))
    assert call(client, "hz_get_metrics")["tool_calls_total"] > 0


def test_auth_file_errors_are_private(client, monkeypatch):
    def unavailable(*_):
        raise OSError("private-auth-path")

    monkeypatch.setattr(ChatGPTAuth, "status", unavailable)
    config = call(client, "hz_validate_config")
    assert config["ai"]["auth"] == {"connected": False, "plan_usage": False}
    assert "private-auth-path" not in json.dumps(config)
    assert any("horizon-chatgpt login" in message for message in config["warnings"])


def test_x_only_exposes_safe_metadata(client, tmp_path, monkeypatch):
    path = tmp_path / "data/config.json"
    payload = json.loads(path.read_text())
    payload["sources"]["twitter"] = {"mode": "octoscope", "users": ["example"]}
    path.write_text(json.dumps(payload))

    async def revoked(request):
        assert request == {"action": "status"}
        raise RuntimeError("VAULT_GRANT_REQUIRED")

    monkeypatch.setattr("src.scrapers.octoscope.query_reader", revoked)
    config = call(client, "hz_validate_config", sources=["twitter"])
    assert config["octoscope_x"] == {"authorized": False, "code": "VAULT_GRANT_REQUIRED"}
    assert "OctoScope: VAULT_GRANT_REQUIRED" in config["warnings"]
    assert "octoscope_x" not in call(client, "hz_validate_config", sources=["rss"])


@pytest.mark.parametrize("args", [
    {"horizon_path": "/some/path"}, {"config_path": "my-config"}, {"sources": ["unknown"]},
    {"hours": 0}, {"hours": 721}, {"run_id": "../no"}, {"run_id": "a/b"},
])
def test_invalid_fetch_rejected_before_creating_a_run(client, args):
    result = rpc(client, "tools/call", name="hz_fetch_items", arguments=args)
    assert result["isError"]
    assert call(client, "hz_list_runs")["count"] == 0


def test_stages_persist_and_failures_do_not_leak(client, tmp_path, monkeypatch):
    async def fetch(self, since):
        return FetchReport([SourceFetchOutcome("rss", "failure", error="sensitive-url")]), []

    monkeypatch.setattr(HorizonOrchestrator, "collect_for_digest", fetch)
    run = call(client, "hz_fetch_items", sources=["rss"], run_id="example")
    assert run["fetch_status"] == "failure"
    assert call(client, "hz_get_run_stage", stage="raw", run_id="example")["items"] == []
    assert call(client, "hz_get_run_meta", run_id="example")["meta"]["raw_count"] == 0
    assert (tmp_path / "data/mcp-runs/example/raw_items.json").exists()
    listing = call(client, "hz_list_runs")
    assert listing["count"] == 1
    assert "sensitive-url" not in json.dumps([run, listing])
    assert str(tmp_path) not in json.dumps([run, listing])
    failed = rpc(client, "tools/call", name="hz_fetch_items", arguments={"run_id": "example"})
    assert failed["isError"] and "HZ_RUN_ID_EXISTS" in str(failed)
    (tmp_path / "data/config.json").write_text('{"secret": "should-not-leak"}')
    error = rpc(client, "tools/call", name="hz_validate_config", arguments={})
    assert error["isError"] and "HZ_CONFIG_INVALID" in str(error)
    assert "should-not-leak" not in str(error)


@pytest.mark.parametrize("tool", ["hz_fetch_items", "hz_run_pipeline"])
def test_collection_outlives_reply_and_keeps_single_writer(client, monkeypatch, tmp_path, tool):
    import asyncio
    from threading import Event

    end = Event()
    calls = []

    async def fetch(self, since):
        calls.append(since)
        await asyncio.to_thread(end.wait, 4)
        return FetchReport([SourceFetchOutcome("rss", "empty")]), []

    monkeypatch.setattr("src.mcp.collection_jobs.REPLY_SECONDS", .02)
    monkeypatch.setattr(HorizonOrchestrator, "collect_for_digest", fetch)
    accepted = call(client, tool, sources=["rss"])
    try:
        assert accepted["status"] == "running" and accepted["next"] == "hz_get_run_meta"
        run_id = accepted["run_id"]
        assert call(client, "hz_get_run_meta", run_id=run_id)["status"] == "running"
        assert call(client, "hz_list_runs")["active"]["run_id"] == run_id
        blocked = rpc(client, "tools/call", name=tool, arguments={"sources": ["rss"]})
        assert blocked["isError"] and "HZ_BUSY" in str(blocked)
        assert client.get("/healthz").json()["busy"]
    finally:
        end.set()
    for _ in range(100):
        if not client.get("/healthz").json()["busy"]:
            break
    meta = call(client, "hz_get_run_meta", run_id=run_id)
    assert meta["status"] == "complete" and meta["meta"]["fetch_status"] == "success"
    assert len(calls) == 1 and "active" not in call(client, "hz_list_runs")
    assert (tmp_path / "data/mcp-runs" / run_id / "raw_items.json").exists()


def test_failed_collection_records_only_public_code_and_preserves_existing_run(client, tmp_path, monkeypatch):
    async def fetch(self, since):
        raise RuntimeError("private-raw-error")

    monkeypatch.setattr(HorizonOrchestrator, "collect_for_digest", fetch)
    error = rpc(client, "tools/call", name="hz_fetch_items", arguments={"run_id": "safe", "sources": ["rss"]})
    assert error["isError"] and "private-raw-error" not in str(error)
    meta = call(client, "hz_get_run_meta", run_id="safe")
    assert meta["status"] == "failed" and meta["code"] == "HZ_INTERNAL_ERROR"
    path = tmp_path / "data/mcp-runs/safe/meta.json"
    before = path.read_bytes()
    assert b"private-raw-error" not in before
    assert rpc(client, "tools/call", name="hz_fetch_items", arguments={"run_id": "safe"})["isError"]
    assert path.read_bytes() == before


def test_disconnected_caller_does_not_cancel_an_admitted_run(tmp_path):
    import asyncio
    from src.mcp.collection_jobs import CollectionCalls
    from src.mcp.service import HorizonPipelineService

    async def scenario():
        lock = asyncio.Lock()
        pipeline = HorizonPipelineService(runs_root=tmp_path / "runs")
        calls = CollectionCalls(lock, pipeline)
        started = asyncio.Event()
        release = asyncio.Event()

        async def runner():
            pipeline.run_store.create_run("independent")
            started.set()
            await release.wait()
            return {"run_id": "independent"}

        client = asyncio.create_task(calls.submit("hz_fetch_items", "independent", runner))
        await started.wait()
        client.cancel()
        with pytest.raises(asyncio.CancelledError):
            await client
        assert lock.locked() and calls.active["status"] == "running"
        release.set()
        result = await calls.task
        assert result["ok"] and not lock.locked() and calls.active is None
        assert pipeline.get_run_meta("independent")["meta"]["mcp_job"]["status"] == "complete"

    asyncio.run(asyncio.wait_for(scenario(), timeout=3))
