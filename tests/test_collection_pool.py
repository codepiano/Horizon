"""Deterministic scheduling checks that do not access external providers."""

import asyncio
from threading import Event

import httpx

from src.models import CollectionConfig
from src.scrapers.pool import CollectionClient, CollectionPool, report_progress, scheduled, scheduled_thread


def test_staggered_admission_rotates_and_uses_free_slots():
    async def scenario():
        pool = CollectionPool(2, 10)
        starts = []
        release = asyncio.Event()
        available = asyncio.Event()

        async def work(name):
            async with pool.slot(name[0]):
                starts.append((name, asyncio.get_running_loop().time()))
                if len(starts) >= 2:
                    available.set()
                if name == "A1":
                    await release.wait()
                if name == "B1":
                    await asyncio.sleep(0.025)

        tasks = [asyncio.create_task(work(name)) for name in ["A1", "A2", "A3", "A4", "B1", "B2", "C1"]]
        await available.wait()
        assert pool.stats["active"] == 2 and pool.stats["waiting"] == 5
        await asyncio.gather(*tasks[1:])
        assert pool.stats["active"] == 1
        release.set()
        await tasks[0]
        assert [name for name, _ in starts] == ["A1", "B1", "C1", "A2", "B2", "A3", "A4"]
        assert all(b[1] - a[1] >= .009 for a, b in zip(starts, starts[1:]))
        assert pool.stats["completed"] == 7 and pool.stats["peak"] == 2
        assert not pool.pending and not pool.wake

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_cancelled_waiters_and_failed_reads_release_capacity_and_timers():
    async def scenario():
        pool = CollectionPool(1, 0)
        entered = asyncio.Event()

        async def hanging():
            async with pool.slot("a"):
                entered.set()
                await asyncio.Event().wait()

        first = asyncio.create_task(hanging())
        await entered.wait()
        queued = asyncio.create_task(hanging())
        await asyncio.sleep(0)
        assert pool.stats["waiting"] == 1
        queued.cancel()
        first.cancel()
        await asyncio.gather(first, queued, return_exceptions=True)
        assert pool.stats["active"] == pool.stats["waiting"] == 0
        try:
            async with pool.slot("other"):
                raise LookupError
        except LookupError:
            pass
        pool.interval = 3600
        async with pool.slot("other"):
            pass
        delayed = asyncio.create_task(hanging())
        await asyncio.sleep(0)
        assert pool.wake is not None
        delayed.cancel()
        await asyncio.gather(delayed, return_exceptions=True)
        assert pool.wake is None and not pool.pending and not pool.stats["active"]

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_http_and_external_backends_use_one_pool_without_context_leaks():
    async def scenario():
        stats, order = {}, []
        started = asyncio.Event()
        with report_progress(stats):
            pool = CollectionPool(1, 0, 2)

        async def op(name):
            assert stats["active"] == 1
            order.append(name)
            if name == "/0":
                started.set()
            await asyncio.sleep(.004)

        async def handle(request):
            await op(request.url.path)
            return httpx.Response(200)

        async with CollectionClient(transport=httpx.MockTransport(handle)) as client:
            async def http():
                with pool.source("feeds"):
                    await asyncio.gather(*(client.get(f"https://example.invalid/{i}") for i in range(3)))

            async def external():
                with pool.source("x"):
                    await started.wait()
                    await scheduled(op, "profile")
                    await scheduled(op, "search")

            await asyncio.gather(http(), external())
        assert order == ["/0", "profile", "/1", "search", "/2"]
        assert stats["sources_done"] == 2 and stats["completed"] == 5
        assert stats["peak"] == 1 and not stats["active"]
        await scheduled(asyncio.sleep, 0)
        assert stats["completed"] == 5

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_pool_defaults_do_not_require_an_existing_configuration_migration():
    cfg = CollectionConfig(time_window_hours=72)
    assert cfg.concurrency == 4 and cfg.start_interval_ms == 500
    assert cfg.time_window_hours == 72

def test_blocking_sdk_retains_its_slot_until_worker_finishes():
    async def scenario():
        pool = CollectionPool(1, 0, 1)
        started = asyncio.Event()
        loop = asyncio.get_running_loop()
        finish = Event()

        def blocking():
            loop.call_soon_threadsafe(started.set)
            finish.wait(2)

        async def run():
            with pool.source("openbb"):
                await scheduled_thread(blocking)

        task = asyncio.create_task(run())
        await started.wait()
        try:
            task.cancel()
            await asyncio.sleep(0)
            assert pool.stats["active"] == 1 and not task.done()
        finally:
            finish.set()
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled() and pool.stats["active"] == pool.stats["sources_done"] == 0
        assert pool.stats["completed"] == 0 and pool.stats["cancelled"] == 1

    asyncio.run(asyncio.wait_for(scenario(), 3))
