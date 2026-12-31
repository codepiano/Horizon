"""Loopback source management. No gateway token or provider settings enter the page."""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone
import hmac
import io
import json
import os
from pathlib import Path
import secrets
import tempfile

from rich.console import Console
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..models import Config
from ..scrapers.collector import SourceCollector, SourceFetchOutcome
from ..scrapers.pool import report_progress
from ..scrapers.octoscope import ERROR_CODES, reader_status
from .horizon_adapter import apply_source_filter
from .reading import item_view
from .source_settings import FIELDS, POOL_FIELDS, InvalidSettings, source_list, update_source

STATIC = Path(__file__).parent / "static"
ASSETS = {"/": ("index.html", "text/html"), "/sources.js": ("sources.js", "text/javascript"),
          "/results": ("reading.html", "text/html"), "/digests": ("reading.html", "text/html"),
          "/reading.js": ("reading.js", "text/javascript"), "/reading.css": ("reading.css", "text/css"),
          "/sources.css": ("sources.css", "text/css")}
READ_ENDPOINTS = {"/api/preview", "/api/sources", "/api/library", "/api/results", "/api/item", "/api/digest", "/api/jobs"}
WRITE_ENDPOINTS = {"/api/sources", "/api/preview", "/api/jobs"}
ENDPOINTS = READ_ENDPOINTS | WRITE_ENDPOINTS
BROWSER_PATHS = ASSETS.keys() | ENDPOINTS
CACHE_HEADERS = {
    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer", "Cross-Origin-Resource-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                               "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
}
MAX_BODY = 96 * 1024


def browser_allowed(path: str, method: str, headers: Headers, host: str) -> bool:
    """Require a same-origin browser API client. Link navigation to / is allowed."""
    origin = ["http://" + host]
    if "origin" in headers and headers.getlist("origin") != origin:
        return False
    if path in ASSETS:
        return method in {"GET", "HEAD"}
    if (headers.getlist("x-horizon-request") != ["1"]
            or ("sec-fetch-site" in headers and headers.getlist("sec-fetch-site") != ["same-origin"])):
        return False
    if method == "GET":
        return path in READ_ENDPOINTS
    return (path in WRITE_ENDPOINTS and method == "POST" and headers.getlist("origin") == origin
            and len(headers.getlist("content-type")) == 1
            and headers["content-type"].split(";", 1)[0].strip().lower() == "application/json")


def respond(value: dict, status=200) -> JSONResponse:
    return JSONResponse(value, status_code=status, headers=CACHE_HEADERS)


def replace_private(path: Path, content: bytes) -> None:
    """Use a same-directory 0600 file and atomic rename, even on linked data directories."""
    path.parent.mkdir(exist_ok=True, parents=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".sources-", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


async def read_body(request: Request) -> dict:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_BODY:
            raise InvalidSettings(f"本次配置请求超过 {MAX_BODY // 1024} KiB，请缩短内容。")
        data.extend(chunk)
    try:
        body = json.loads(data)
    except (ValueError, RecursionError):
        raise InvalidSettings("请求格式无效。") from None
    if not isinstance(body, dict):
        raise InvalidSettings("请求格式无效。")
    return body


def preview_result(config: Config, kind: str, hours: int, outcome: SourceFetchOutcome) -> dict:
    result = {"status": outcome.status, "count": len(outcome.items), "hours": hours,
              "failed": len(outcome.failures), "checkedAt": datetime.now(timezone.utc).isoformat()}
    result["items"] = [item_view(item.model_dump(mode="json")) for item in outcome.items[:30]]
    errors = outcome.error or ""
    if "429" in errors:
        result["code"] = "RATE_LIMITED"
    if any(item.metadata.get("provider") == "google_news_index" for item in outcome.items):
        result["fallback"] = True
    if kind == "twitter":
        counts = Counter(item.author for item in outcome.items if item.metadata.get("backend") == "octoscope")
        hits = Counter(q for item in outcome.items for q in item.metadata.get("search_queries", []))
        result["keywords"] = []
        for i, query in enumerate(config.sources.twitter.keywords):
            error = outcome.failures.get(f"search:{i}", "")
            entry = {"query": query, "count": hits[query.strip()], "failed": bool(error)}
            if "X_SEARCH_TIMEOUT" in error:
                entry["timedOut"] = True
            result["keywords"].append(entry)
        result["accounts"] = {u: counts[u.removeprefix("@").lower()] for u in config.sources.twitter.users}
        result["truncated"] = sum(bool(item.metadata.get("truncated")) for item in outcome.items)
        for code in sorted(ERROR_CODES):
            if code in errors:
                result["code"] = code
                break
    return result


def preview_config(payload: dict, kinds: list, hours: int) -> Config:
    if type(hours) is not int or not 1 <= hours <= 720:
        raise InvalidSettings("试采内容的时间范围须为 1 到 720 小时。")
    if (not isinstance(kinds, list) or not kinds or len(kinds) > len(FIELDS)
            or any(not isinstance(k, str) or k not in FIELDS for k in kinds) or len(set(kinds)) != len(kinds)):
        raise InvalidSettings("请选择有效的信息源。")
    for group in source_list(payload):
        if group["kind"] in kinds and group.get("locked"):
            raise InvalidSettings("高级配置只允许通过命令行试采。")
    config, _, _ = apply_source_filter(Config.model_validate(payload), kinds)
    if set(kinds) != set(config.sources.enabled_target_counts()):
        raise InvalidSettings("请先启用此来源并保存订阅。")
    for feed in config.sources.rss:
        feed.public_only = True
    config.sources.mastodon.public_only = True
    return config


async def preview(config: Config, hours: int, results: dict):
    """All chosen sources share one run. No persisted artifacts or AI calls."""
    def finished(kind, outcome):
        results[kind] = preview_result(config, kind, hours, outcome)

    collector = SourceCollector(config, Console(file=io.StringIO()), {"fetch": "", "detail": "", "warning": ""},
                                on_outcome=finished)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    report = await collector.fetch(cutoff)
    for kind, outcome in zip(config.sources.enabled_target_counts(), report.outcomes, strict=True):
        if kind not in results:
            finished(kind, outcome)


class PreviewJob:
    """Keep one in-memory preview; the browser can reattach after a reload."""

    def __init__(self, writing: asyncio.Lock):
        self.writing = writing
        self.state = None
        self.task = None

    async def start(self, config, body):
        await self.writing.acquire()
        self.state = {"id": secrets.token_hex(16), "status": "running", "version": body["version"],
                      "hours": body["hours"], "kinds": body["kinds"], "results": {}, "pool": {}}
        try:
            self.task = asyncio.create_task(self.run(config, self.state))
        except BaseException:
            self.writing.release()
            self.state = None
            raise
        self.task.add_done_callback(self.finished)
        return respond(self.state, 202)

    @staticmethod
    async def run(config, state):
        with report_progress(state["pool"]):
            await preview(config, state["hours"], state["results"])

    def finished(self, task):
        # This also runs if cancellation happened before the first coroutine step.
        self.state["status"] = "stopped" if task.cancelled() else "failed" if task.exception() else "complete"
        self.task = None
        self.writing.release()

    async def stop(self, identifier):
        if not self.state or self.state["id"] != identifier:
            return respond({"error": "试采任务已变更，请重新载入。"}, 409)
        if self.task and not self.task.done():
            if not self.task.cancelling():
                self.state["status"] = "stopping"
                self.task.cancel()
            # Cancellation of a blocking SDK call can take longer than a web
            # request. Keep polling while the application drains that call.
            await asyncio.wait({self.task}, timeout=0.25)
        return respond(self.state, 202 if self.task else 200)


def register_admin(mcp, root: Path, writing: asyncio.Lock) -> None:
    config_path = root / "data/config.json"
    revision_key = secrets.token_bytes(32)
    trial = PreviewJob(writing)

    def revision(raw):
        return hmac.digest(revision_key, raw, "sha256").hex()

    async def snapshot(raw):
        payload = json.loads(raw)
        groups = source_list(payload)
        collection = Config.model_validate(payload).collection
        settings = collection.model_dump(include=set(POOL_FIELDS))
        return respond({"version": revision(raw), "groups": groups, "window": collection.time_window_hours,
                        "pool": {"kind": "collection", "fields": POOL_FIELDS, "settings": settings},
                        "previewId": trial.state["id"] if trial.state and trial.state["version"] == revision(raw) else None,
                        "access": await reader_status(), "busy": writing.locked()})

    @mcp.custom_route("/", methods=["GET"])
    @mcp.custom_route("/results", methods=["GET"])
    @mcp.custom_route("/digests", methods=["GET"])
    @mcp.custom_route("/reading.js", methods=["GET"])
    @mcp.custom_route("/reading.css", methods=["GET"])
    @mcp.custom_route("/sources.js", methods=["GET"])
    @mcp.custom_route("/sources.css", methods=["GET"])
    async def asset(request: Request):
        name, media = ASSETS[request.url.path]
        if media == "text/html":
            view, title = {"/": ("sources", "信息源"), "/results": ("results", "采集结果"),
                           "/digests": ("digests", "日报")}[request.url.path]
            script = "sources" if view == "sources" else "reading"
            page = (STATIC / "layout.html").read_text(encoding="utf-8")
            page = page.replace("{{title}}", title).replace("{{script}}", script)
            page = page.replace(f"data-nav-{view}", 'aria-current="page"')
            page = page.replace("{{content}}", (STATIC / name).read_text(encoding="utf-8"))
            return Response(page, media_type=media, headers=CACHE_HEADERS)
        return Response((STATIC / name).read_bytes(), media_type=media, headers=CACHE_HEADERS)

    @mcp.custom_route("/api/sources", methods=["GET", "POST"])
    @mcp.custom_route("/api/preview", methods=["GET", "POST"])
    async def sources(request: Request):
        try:
            if config_path.is_symlink():
                raise InvalidSettings("配置文件不是普通文件。")
            is_preview = request.url.path == "/api/preview"
            if request.method == "GET":
                raw = config_path.read_bytes()
                if is_preview:
                    state = trial.state
                    if not state or state["version"] != revision(raw):
                        return respond({"error": "没有与当前配置匹配的试采任务。"}, 404)
                    return respond(state)
                return await snapshot(raw)
            body = await read_body(request)
            if is_preview and body.keys() == {"id", "action"} and body["action"] == "stop":
                return await trial.stop(body["id"])
            if not isinstance(body.get("version"), str):
                raise InvalidSettings("缺少配置版本。")
            if writing.locked():
                return respond({"error": "Horizon 正在处理任务，请稍后再试。"}, 409)
            raw = config_path.read_bytes()
            if body["version"] != revision(raw):
                return respond({"error": "配置已在其他位置更新，请重新载入后再编辑。", "stale": True}, 409)
            payload = json.loads(raw)
            if is_preview:
                if body.keys() == {"version", "kinds", "hours"}:
                    config = preview_config(payload, body["kinds"], body["hours"])
                    return await trial.start(config, body)
                if body.keys() != {"version", "kind", "hours"}:
                    raise InvalidSettings("请求字段无效。")
                config = preview_config(payload, [body["kind"]], body["hours"])
                async with writing:
                    results = {}
                    await preview(config, body["hours"], results)
                    return respond(results[body["kind"]])
            kind = body.get("kind")
            if not isinstance(kind, str) or (kind not in FIELDS and kind != "collection"):
                raise InvalidSettings("请选择有效的信息源。")
            async with writing:
                if body.keys() != {"version", "kind", "settings"}:
                    raise InvalidSettings("请求字段无效。")
                candidate = update_source(payload, kind, body["settings"])
                encoded = (json.dumps(candidate, ensure_ascii=False, indent=2) + "\n").encode()
                if config_path.read_bytes() != raw:
                    return respond({"error": "配置已变化，请重新载入。", "stale": True}, 409)
                replace_private(root / ".runtime/sources-previous.json", raw)
                replace_private(config_path, encoded)
                trial.state = trial.task = None
            return await snapshot(encoded)
        except InvalidSettings as exc:
            return respond({"error": str(exc)}, 422)
        except (ValueError, TypeError, KeyError, RecursionError):
            return respond({"error": "无法校验信息源配置，请检查字段格式。"}, 422)
        except OSError:
            return respond({"error": "无法读写本机文件，请检查配置文件和权限。"}, 500)
        except Exception:
            # Do not log upstream request URLs, config validation inputs or local paths.
            return respond({"error": "暂时无法完成操作，请稍后再试。"}, 500)
