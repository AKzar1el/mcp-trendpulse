"""Bound optional MCP client callbacks without awaiting uncooperative cancellation."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from threading import Lock
from typing import Any, TypeVar

T = TypeVar("T")


class OptionalCallbackPool:
    """Process-local admission limit, shared safely across event-loop threads.

    Reservation precedes task creation (including eager task factories).
    Tasks retain capacity until actually done, not merely until a caller
    requests cancellation. Only the owning loop waits on or cancels its
    tasks; the lock protects cross-loop admission/accounting, not execution.
    """

    def __init__(self) -> None:
        self.tasks: set[asyncio.Task[Any]] = set()
        self._lock = Lock()
        self._starting = 0

    def _finished(self, task: asyncio.Task[Any]) -> None:
        with self._lock:
            self.tasks.discard(task)
        if not task.cancelled():
            task.exception()

    async def call(
        self, factory: Callable[[], Awaitable[T]], *, limit: int, timeout: float
    ) -> T:
        with self._lock:
            if len(self.tasks) + self._starting >= limit:
                raise TimeoutError("Optional callback capacity exhausted")
            self._starting += 1

        # Do not call client code until admission succeeds. Never hold a
        # thread lock across task creation, client code or an async wait.
        async def invoke() -> T:
            return await factory()

        coroutine = invoke()
        try:
            task = asyncio.create_task(coroutine)
        except BaseException:
            coroutine.close()
            with self._lock:
                self._starting -= 1
            raise

        with self._lock:
            self._starting -= 1
            self.tasks.add(task)
        task.add_done_callback(self._finished)
        try:
            done, _ = await asyncio.wait((task,), timeout=timeout)
            if not done:
                raise TimeoutError("Optional callback exceeded its deadline")
            if task.cancelled():
                # Child cancellation is an unavailable optional service,
                # not cancellation of the caller's research request.
                raise RuntimeError("Optional callback cancelled")
            return task.result()
        finally:
            # Outer cancellation still propagates. Do not await a child
            # that may swallow cancellation while closing its transport.
            if not task.done():
                task.cancel()
