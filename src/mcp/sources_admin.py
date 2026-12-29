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
from ..scrapers.collector import SourceCollector
from ..scrapers.octoscope import ERROR_CODES, reader_status
from .horizon_adapter import apply_source_filter
from .reading import item_view
from .source_settings import FIELDS, InvalidSettings, source_list, update_source

STATIC = Path(__file__).parent / "static"
ASSETS = {"/": ("index.html", "text/html"), "/sources.js": ("sources.js", "text/javascript"),
          "/results": ("reading.html", "text/html"), "/digests": ("reading.html", "text/html"),
          "/reading.js": ("reading.js", "text/javascript"), "/reading.css": ("reading.css", "text/css"),
          "/sources.css": ("sources.css", "text/css")}
READ_ENDPOINTS = {"/api/sources", "/api/library", "/api/results", "/api/item", "/api/digest", "/api/jobs"}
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
PREVIEW_SECONDS = 165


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


async def read_input(request: Request) -> dict:
    body = await read_body(request)
    if (not isinstance(body.get("kind"), str)
            or body["kind"] not in FIELDS or not isinstance(body.get("version"), str)):
        raise InvalidSettings("请选择有效的信息源。")
    return body


async def preview(payload: dict, kind: str, hours: int) -> dict:
    """Call just the scraper. Do not construct an orchestrator, save runs or invoke an LLM."""
    config, _, _ = apply_source_filter(Config.model_validate(payload), [kind])
    if kind not in config.sources.enabled_target_counts():
        raise InvalidSettings("请先启用此来源并保存订阅。")
    if kind == "rss":
        for feed in config.sources.rss:
            feed.public_only = True
    # The X scraper enforces this deadline separately on its two branches
    # so an interrupted search cannot discard completed queries or timelines.
    local_x = kind == "twitter" and config.sources.twitter.mode == "octoscope"
    deadline = asyncio.get_running_loop().time() + PREVIEW_SECONDS
    collector = SourceCollector(config, Console(file=io.StringIO()), {"fetch": "", "detail": "", "warning": ""},
                                x_preview_deadline=deadline if local_x else None)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    try:
        report = await asyncio.wait_for(collector.fetch(cutoff), timeout=None if local_x else PREVIEW_SECONDS)
    except asyncio.TimeoutError:
        return {"status": "failure", "count": 0, "code": "TIMEOUT"}
    outcome, = report.outcomes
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
            if "X_PREVIEW_TIMEOUT" in error:
                result["unfinished"] = len(config.sources.twitter.keywords) - i
                result["failed"] = sum("X_PREVIEW_TIMEOUT" not in reason for reason in outcome.failures.values())
            if result.get("unfinished"):
                entry = {"query": query, "count": None, "failed": False, "unfinished": True}
            else:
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


def register_admin(mcp, root: Path, writing: asyncio.Lock) -> None:
    config_path = root / "data/config.json"
    revision_key = secrets.token_bytes(32)

    def revision(raw):
        return hmac.digest(revision_key, raw, "sha256").hex()

    async def snapshot(raw):
        payload = json.loads(raw)
        groups = source_list(payload)
        return respond({"version": revision(raw), "groups": groups,
                        "window": Config.model_validate(payload).collection.time_window_hours,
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
    @mcp.custom_route("/api/preview", methods=["POST"])
    async def sources(request: Request):
        try:
            if config_path.is_symlink():
                raise InvalidSettings("配置文件不是普通文件。")
            if request.method == "GET":
                return await snapshot(config_path.read_bytes())
            body = await read_input(request)
            if writing.locked():
                return respond({"error": "Horizon 正在处理任务，请稍后再试。"}, 409)
            async with writing:
                raw = config_path.read_bytes()
                if body["version"] != revision(raw):
                    return respond({"error": "配置已在其他位置更新，请重新载入后再编辑。", "stale": True}, 409)
                payload = json.loads(raw)
                kind = body["kind"]
                if request.url.path == "/api/preview":
                    if (body.keys() != {"version", "kind", "hours"} or type(body["hours"]) is not int
                            or not 1 <= body["hours"] <= 720):
                        raise InvalidSettings("试采时间应为 1 到 720 小时。")
                    group = next(g for g in source_list(payload) if g["kind"] == kind)
                    if group.get("locked"):
                        raise InvalidSettings("高级配置只允许通过命令行试采。")
                    return respond(await preview(payload, kind, body["hours"]))
                if body.keys() != {"version", "kind", "settings"}:
                    raise InvalidSettings("请求字段无效。")
                candidate = update_source(payload, kind, body["settings"])
                encoded = (json.dumps(candidate, ensure_ascii=False, indent=2) + "\n").encode()
                if config_path.read_bytes() != raw:
                    return respond({"error": "配置已变化，请重新载入。", "stale": True}, 409)
                replace_private(root / ".runtime/sources-previous.json", raw)
                replace_private(config_path, encoded)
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
