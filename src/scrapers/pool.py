"""Fair admission of outbound collection work on one event loop."""

import asyncio
from collections import deque
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from typing import Any

import httpx


# Child tasks (feed readers, comments, etc.) inherit the source of their work.
# Never share a queue across independent runs or event loops.
_source = ContextVar("collection_source", default=None)
_progress = ContextVar("collection_progress", default=None)


@contextmanager
def report_progress(target: dict):
    """Expose only counters to the job owner. No queries, URLs or credentials."""
    token = _progress.set(target)
    try:
        yield
    finally:
        _progress.reset(token)


class CollectionPool:
    """Share capacity, rotating among ready sources and staggering launches.

    A request joins the queue only when ready. Backoff, parsing and an idle
    source hold no permits. No dispatcher or periodic timer lives past demand.
    """

    def __init__(self, concurrency: int, start_interval_ms: int, sources: int = 0):
        if concurrency < 1 or start_interval_ms < 0:
            raise ValueError("Invalid collection pool capacity or interval")
        self.loop = asyncio.get_running_loop()
        self.limit = concurrency
        self.interval = start_interval_ms / 1000
        self.next_start = 0.0
        self.pending: dict[str, deque[asyncio.Future]] = {}
        self.last_turn: dict[str, int] = {}
        self.turn = 0
        self.wake: asyncio.Handle | None = None
        target = _progress.get()
        self.stats = {} if target is None else target
        self.stats.update(concurrency=concurrency, start_interval_ms=start_interval_ms,
                          active=0, waiting=0, completed=0, cancelled=0, peak=0, sources_done=0, sources_total=sources)

    @contextmanager
    def source(self, name: str):
        token = _source.set((self, name))
        try:
            yield
            self.stats["sources_done"] += 1
        finally:
            _source.reset(token)

    def _schedule(self):
        if not self.pending:
            if self.wake:
                self.wake.cancel()
                self.wake = None
            return
        if self.wake is None and self.stats["active"] < self.limit:
            self.wake = self.loop.call_at(max(self.next_start, self.loop.time()), self._grant)

    def _grant(self):
        self.wake = None
        if self.loop.time() < self.next_start:
            self._schedule()
            return
        while self.pending:
            # Previously idle sources need not wait behind a large backlog.
            name = min(self.pending, key=lambda key: self.last_turn.get(key, 0))
            queue = self.pending[name]
            waiter = queue.popleft()
            if not queue:
                del self.pending[name]
            self.stats["waiting"] -= 1
            if waiter.cancelled():
                continue
            self.turn += 1
            self.last_turn[name] = self.turn
            self.stats["active"] += 1
            self.stats["peak"] = max(self.stats["active"], self.stats["peak"])
            self.next_start = self.loop.time() + self.interval
            waiter.set_result(None)
            break
        self._schedule()

    @asynccontextmanager
    async def slot(self, name: str):
        waiter = self.loop.create_future()
        queue = self.pending.setdefault(name, deque())
        queue.append(waiter)
        self.stats["waiting"] += 1
        self._schedule()
        outcome = "completed"
        try:
            await waiter
            yield
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            # Cancellation can race a grant, before the coroutine resumes.
            if waiter.cancelled():
                if waiter in queue:
                    queue.remove(waiter)
                    self.stats["waiting"] -= 1
                    if not queue:
                        del self.pending[name]
            else:
                self.stats["active"] -= 1
                self.stats[outcome] += 1
            self._schedule()


def pooled() -> bool:
    return _source.get() is not None


async def scheduled(operation, /, *args, **kwargs) -> Any:
    """Start the operation's own timeout only after admission."""
    bound = _source.get()
    if not bound:
        return await operation(*args, **kwargs)
    pool, name = bound
    async with pool.slot(name):
        return await operation(*args, **kwargs)


async def scheduled_thread(operation, /, *args, **kwargs):
    """A cancelled await cannot stop synchronous SDK work already running."""
    async def run():
        worker = asyncio.create_task(asyncio.to_thread(operation, *args, **kwargs))
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            # Hold the slot and writer lock until the thread actually exits.
            await asyncio.gather(worker, return_exceptions=True)
            raise

    return await scheduled(run)


class CollectionClient(httpx.AsyncClient):
    """Meter the shared HTTP client, including retries and nested readers."""

    async def send(self, request, **kwargs):
        return await scheduled(super().send, request, **kwargs)
