"""Offline admission, cancellation and recovery checks for optional callbacks."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import AsyncMock

import pytest

from mcp_trendpulse._optional_callbacks import OptionalCallbackPool


async def test_capacity_remains_reserved_until_noncooperative_child_finishes():
    pool = OptionalCallbackPool()
    entered, release, cancellation = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def child():
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancellation.set()
            await release.wait()
        raise RuntimeError("late failure")

    factory = AsyncMock(side_effect=child)
    try:
        with pytest.raises(TimeoutError, match="deadline"):
            await pool.call(factory, limit=1, timeout=0.02)
        await asyncio.wait_for(entered.wait(), 2)
        await asyncio.wait_for(cancellation.wait(), 2)
        for _ in range(20):
            with pytest.raises(TimeoutError, match="capacity"):
                await pool.call(factory, limit=1, timeout=1)
        assert factory.await_count == 1
        assert len(pool.tasks) == 1
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(*tuple(pool.tasks), return_exceptions=True), 2)
        await asyncio.sleep(0)
    assert not pool.tasks
    assert await pool.call(AsyncMock(return_value="recovered"), limit=1, timeout=1) == "recovered"


async def test_task_creation_failure_releases_admission(monkeypatch):
    pool = OptionalCallbackPool()
    factory = AsyncMock(return_value="ok")

    def fail(_coroutine):
        raise RuntimeError("synthetic scheduling rejection")

    with monkeypatch.context() as patch:
        patch.setattr(asyncio, "create_task", fail)
        with pytest.raises(RuntimeError, match="scheduling rejection"):
            await pool.call(factory, limit=1, timeout=1)
    factory.assert_not_awaited()
    assert not pool.tasks
    assert await pool.call(factory, limit=1, timeout=1) == "ok"


async def test_child_cancellation_does_not_cancel_waiter():
    pool = OptionalCallbackPool()

    async def cancel_self():
        raise asyncio.CancelledError()

    with pytest.raises(RuntimeError, match="callback cancelled"):
        await pool.call(cancel_self, limit=1, timeout=1)
    assert not pool.tasks
    assert await pool.call(AsyncMock(return_value=42), limit=1, timeout=1) == 42


def test_concurrent_event_loop_threads_share_admission_limit():
    pool = OptionalCallbackPool()
    barrier = Barrier(2, timeout=5)
    rejected = Event()

    async def child():
        # Keep the admitted slot until the competing loop tries admission.
        assert await asyncio.to_thread(rejected.wait, 5)
        return "admitted"

    async def attempt():
        await asyncio.to_thread(barrier.wait)
        try:
            return await pool.call(child, limit=1, timeout=6)
        except TimeoutError as exc:
            assert "capacity" in str(exc)
            rejected.set()
            return "rejected"

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(asyncio.run, attempt()) for _ in range(2)]
        results = [f.result(timeout=10) for f in futures]
    assert sorted(results) == ["admitted", "rejected"]
    assert not pool.tasks
