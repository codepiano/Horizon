"""Loopback reading API and single-writer jobs using the existing MCP pipeline."""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
import logging
from pathlib import Path
from uuid import uuid4

from starlette.requests import Request

from ..ai.errors import AIProviderUnavailableError
from ..models import Config
from ..scrapers.pool import report_progress
from .errors import HorizonMcpError
from .reading import ReadingRoom
from .run_store import STAGES, RunStore
from .service import HorizonPipelineService
from .source_settings import InvalidSettings
from .sources_admin import read_body, respond


logger = logging.getLogger(__name__)


class ReaderJobs:
    """Runs and reports are persistent. Only the active job needs a live server."""

    def __init__(self, root: Path, writing: asyncio.Lock, pipeline: HorizonPipelineService, collections=None):
        self.room = ReadingRoom(root)
        self.config = root / "data/config.json"
        self.workspace = {"horizon_path": str(root), "config_path": str(self.config)}
        self.writing = writing
        self.pipeline = pipeline
        self.collections = collections
        self.job = None
        self.task = None

    def status(self):
        if self.collections and self.collections.active:
            return {"busy": True, "job": None, "pool": self.collections.active["pool"]}
        return {"busy": self.writing.locked(), "job": self.job}

    def settings(self):
        if self.config.is_symlink():
            raise InvalidSettings("请检查本机配置文件。")
        config = Config.model_validate(json.loads(self.config.read_bytes()))
        return {"enabled": list(config.sources.enabled_target_counts()), "window": config.collection.time_window_hours}

    def library(self):
        try:
            settings = self.settings()
        except (OSError, ValueError, RecursionError):
            settings = {"enabled": [], "window": None}
        return {**self.room.catalog(), **settings}

    def digest_input(self, run):
        info = self.room.run_info(run)
        folder = self.room.folder(run)
        if any(folder.glob("summary-*.md")):
            raise InvalidSettings("这个批次已有日报。请直接阅读或重新采集一个批次。")
        for stage, filename in STAGES.items():
            path = folder / filename
            if path.is_symlink() or (path.exists() and stage not in info["stages"]):
                raise InvalidSettings("这个批次有无法读取的文件。")
        if not self.room.stage(run, "raw"):
            raise InvalidSettings("这个批次没有可供生成日报的内容。")
        return info["stages"]

    async def start(self, body):
        if self.writing.locked():
            return respond({"error": "Horizon 正在处理其他任务，请稍后再试。"}, 409)
        await self.writing.acquire()
        try:
            if self.room.runs.is_symlink():
                raise InvalidSettings("请检查本机采集目录。")
            settings = self.settings()
            action = body.get("action")
            job = {"id": uuid4().hex, "action": action, "status": "running"}
            stages = {}
            if action == "collect" and set(body) <= {"action", "hours", "source"}:
                hours, source = body.get("hours"), body.get("source", "")
                if type(hours) is not int or not 1 <= hours <= 720:
                    raise InvalidSettings("采集窗口须为 1 到 720 个小时。")
                if not settings["enabled"] or (source != "" and source not in settings["enabled"]):
                    raise InvalidSettings("请选择已启用的信息源。")
                job.update(step="collect", hours=hours, source=source, run=RunStore._make_run_id())
            elif (action == "digest" and body.get("confirm") is True
                  and set(body) == {"action", "run", "confirm"}):
                stages = await asyncio.to_thread(self.digest_input, body["run"])
                job.update(step="score", run=body["run"])
            else:
                raise InvalidSettings("请求无效。生成日报前请确认使用模型。")
            self.task = asyncio.create_task(self.execute(job, stages))
            self.job = job
        except BaseException:
            self.writing.release()
            raise
        return respond(self.status(), 202)

    async def execute(self, job, stages):
        args = {**self.workspace, "run_id": job["run"]}
        try:
            if job["action"] == "collect":
                selection = [job["source"]] if job["source"] else None
                with report_progress(job.setdefault("pool", {})):
                    result = await self.pipeline.fetch_items(hours=job["hours"], sources=selection, **args)
                job.update(count=result["fetched"], partial=result["fetch_status"] == "partial_failure")
                if result["fetch_status"] == "failure":
                    job.update(status="failed", error="本次所有信息源都读取失败，请检查信息源和登录状态。")
                    return
            else:
                # Never rerun an earlier stage unnecessarily. RunStore invalidates descendants.
                if "enriched" not in stages:
                    if "filtered" in stages:
                        kept = len(await asyncio.to_thread(self.room.stage, job["run"], "filtered"))
                    else:
                        if "scored" not in stages:
                            await self.pipeline.score_items(**args)
                        job["step"] = "filter"
                        kept = (await self.pipeline.filter_items(**args))["kept"]
                    if kept:
                        job["step"] = "enrich"
                        details = await self.pipeline.enrich_items(**args)
                        job.update(partial=details["status"] == "partial_failure")
                job["step"] = "render"
                result = await self.pipeline.generate_summary(
                    language="zh", report_day=datetime.now().astimezone().date(),
                    save_to_horizon_data=False, **args,
                )
                job["count"] = result["items_used"]
            job["status"] = "complete"
        except asyncio.CancelledError:
            job.update(status="failed", error="任务已中断。已保存的采集批次和处理结果仍可读取。")
            raise
        except Exception as error:
            # Upstream exception text can contain account details or authenticated URLs.
            logger.warning("Horizon web job failed during %s (%s)", job["step"], type(error).__name__)
            if isinstance(error, AIProviderUnavailableError):
                message = "模型暂不可用，请检查 Horizon 的登录授权与套餐额度。"
            elif isinstance(error, HorizonMcpError) and error.code == "HZ_ENRICHMENT_FAILED":
                message = "入选内容的扩展阅读全部失败。请检查模型和网络后重试。"
            elif job["action"] == "collect":
                message = "未完成采集。请检查本机信息源和网络。"
            else:
                message = "日报未完成。请检查模型授权和网络，再从这个批次继续生成。"
            job.update(status="failed", error=message)
        finally:
            self.writing.release()


def register_reader(mcp, root: Path, writing: asyncio.Lock, pipeline: HorizonPipelineService, collections=None):
    jobs = ReaderJobs(root, writing, pipeline, collections)
    routes = {"/api/library": jobs.library, "/api/results": jobs.room.results,
              "/api/item": jobs.room.item, "/api/digest": jobs.room.digest}

    @mcp.custom_route("/api/library", methods=["GET"])
    @mcp.custom_route("/api/results", methods=["GET"])
    @mcp.custom_route("/api/item", methods=["GET"])
    @mcp.custom_route("/api/digest", methods=["GET"])
    @mcp.custom_route("/api/jobs", methods=["GET", "POST"])
    async def reader(request: Request):
        try:
            path = request.url.path
            params = request.query_params
            if len(params) != len(params.multi_items()) or (params and path == "/api/jobs"):
                raise InvalidSettings("请检查查询参数。")
            if path == "/api/jobs":
                if request.method == "POST":
                    return await jobs.start(await read_body(request))
                return respond(jobs.status())
            result = await asyncio.to_thread(routes[path], **dict(params))
            if path == "/api/library":
                result.update(jobs.status())
            return respond(result)
        except InvalidSettings as error:
            return respond({"error": str(error)}, 422)
        except FileNotFoundError:
            return respond({"error": "找不到对应的批次、内容或日报。请刷新后重试。"}, 404)
        except (ValueError, TypeError, RecursionError, OverflowError):
            return respond({"error": "查询参数或本机数据格式无效。"}, 422)
        except OSError:
            return respond({"error": "无法访问 Horizon 的本机数据。"}, 503)
