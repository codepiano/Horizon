"""Allow managed MCP collection to outlive a synchronous tool response."""

import asyncio
import logging

from ..scrapers.pool import report_progress
from . import server
from .service import HorizonPipelineService

# This bounds how long to hold a response open, never how long to collect.
# Short calls preserve their existing result shape.
REPLY_SECONDS = 20
logger = logging.getLogger(__name__)


class CollectionCalls:
    def __init__(self, writing: asyncio.Lock, pipeline: HorizonPipelineService):
        self.writing = writing
        self.pipeline = pipeline
        self.active = None
        self.task = None

    async def submit(self, name: str, run_id: str, runner):
        await self.writing.acquire()
        job = {"run_id": run_id, "tool": name, "status": "running", "pool": {}}
        self.active = job
        try:
            task = self.task = asyncio.create_task(self._execute(job, runner))
        except BaseException:
            self.active = None
            self.writing.release()
            raise
        # asyncio.wait leaves the task alive on timeout or client disconnect.
        done, _ = await asyncio.wait({task}, timeout=REPLY_SECONDS)
        if done:
            return task.result()
        return server._ok(name, {**job, "next": "hz_get_run_meta"})

    async def _execute(self, job, runner):
        code = "HZ_INTERRUPTED"
        directory = self.pipeline.runs_root / job["run_id"]
        new = False
        try:
            new = not (directory.exists() or directory.is_symlink())
            with report_progress(job["pool"]):
                reply = await server._run_tool(job["tool"], runner)
            code = None if reply["ok"] else reply["error"]["code"]
            return reply
        finally:
            try:
                # Do not annotate a pre-existing directory if a supplied ID was
                # rejected, or create artifacts for rejected input.
                if (new and code != "HZ_RUN_ID_EXISTS" and not directory.is_symlink()
                        and (directory / "meta.json").is_file() and not (directory / "meta.json").is_symlink()):
                    final = {"status": "failed" if code else "complete", "tool": job["tool"]}
                    if code:
                        final["code"] = code
                    self.pipeline.run_store.update_meta(job["run_id"], {"mcp_job": final})
            except (OSError, ValueError):
                logger.warning("Unable to store collection job status")
            finally:
                self.active = None
                self.task = None
                self.writing.release()
