"""Internal executor dispatch with physical slot ownership and stale-work denial.

The caller acquires the existing family semaphore before calling this helper.
A timed-out or cancelled waiter does not cancel the underlying executor
future. Queued work retains its reservation until the executor drains it,
but cannot invoke the operation after abandonment or its start deadline.
Already-started synchronous operations cannot be interrupted safely.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from contextvars import copy_context
from time import perf_counter
from typing import TypeVar

T = TypeVar("T")


class _WorkerLease:
    def __init__(self, slot: threading.BoundedSemaphore, deadline: float) -> None:
        self._slot = slot
        self._deadline = deadline
        self._lock = threading.Lock()
        self._state = "queued"
        self._abandoned = False

    def abandon(self) -> None:
        with self._lock:
            self._abandoned = True

    def finish_unstarted(self) -> None:
        # Submission failure or actual executor-future cancellation. Normal
        # waiter cancellation never takes this path: its inner future is shielded.
        with self._lock:
            if self._state == "queued":
                self._state = "finished"
                self._slot.release()

    def run(self, invoke: Callable[[], T]) -> T:
        with self._lock:
            if self._state != "queued":
                raise TimeoutError("Blocking worker reservation is no longer active")
            self._state = "running"
            allowed = not self._abandoned and perf_counter() < self._deadline
        try:
            if not allowed:
                raise TimeoutError("Blocking worker expired before execution")
            return invoke()
        finally:
            with self._lock:
                self._state = "finished"
                self._slot.release()


async def run_worker_with_slot(
    slot: threading.BoundedSemaphore, invoke: Callable[[], T], *, timeout: float
) -> T:
    """Take ownership of an acquired slot and dispatch once, preserving context.

    The deadline includes executor queue time. It is not a hard wall-clock
    limit on a blocking operation that has already started. Queued abandoned
    submissions keep their slot until drained, preventing an unbounded queue
    of cancelled no-op jobs during executor saturation.
    """
    deadline = perf_counter() + timeout
    lease = _WorkerLease(slot, deadline)
    try:
        # Submit synchronously, rather than scheduling a to_thread coroutine
        # that could be cancelled before it ever submits/relinquishes its slot.
        context = copy_context()
        future = asyncio.get_running_loop().run_in_executor(
            None, context.run, lease.run, invoke
        )
    except BaseException:
        lease.finish_unstarted()
        raise

    def finish(done: asyncio.Future) -> None:
        if done.cancelled():
            lease.finish_unstarted()
        else:
            # Retrieve failures even if the original waiter has already left.
            done.exception()

    future.add_done_callback(finish)
    try:
        remaining = max(0.0, deadline - perf_counter())
        return await asyncio.wait_for(asyncio.shield(future), timeout=remaining)
    finally:
        lease.abandon()
