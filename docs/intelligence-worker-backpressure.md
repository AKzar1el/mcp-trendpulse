# V8.04b — Blocking worker admission and article backpressure

## Concrete gaps and scope

The existing physical worker semaphores already bounded running synchronous
TrendSpy, GNews, article preflight (DNS/RSS decode), scraper and NLP work.
However, an `asyncio.to_thread` task waiting in the shared executor could
start its provider or CPU operation after its caller timed out or cancelled.
A task cancelled before submitting could also strand its acquired slot.
Article processing previously created one async task per feed item, even
though the concurrent download semaphore was small.

The five existing worker families now share an internal slot-owning dispatch
helper. Submission uses the current event loop's existing default executor,
not a new pool; caller context variables are copied explicitly. The start
deadline includes queue time. A thread-safe lease denies invocation if
abandoned or expired before admission into the synchronous callable. A
queued abandoned job retains its physical reservation until the executor
drains it; cancelling an outer waiter cannot release the reservation early
or accumulate unbounded abandoned submissions. Submission failure and
actual pre-start executor-future cancellation release the reservation;
physical worker completion releases it exactly once. Late exceptions are
retrieved without logging raw provider data. Existing timeout/error and
saturation behavior, family semaphore sizes, provider limits, retries,
rate-limit coordination, request budgets and egress rules are preserved.

A batch of up to the existing 100-result Google News hard limit uses at
most four async runner tasks, with caller-selected concurrency restricted
to integer 1–4. Oversized upstream feeds fail explicitly before publisher
work, rather than silently truncating. Results retain input order;
completed/skipped progress semantics remain advisory. Cancelled items
do not initiate new progress callbacks; sibling runners are cancelled and
drained on failure or cancellation. No new public tools, dependencies,
executor pool or scheduler.

## Limits

This is admission/start-deadline enforcement, not a way to interrupt a
blocking HTTP request, DNS lookup or NLP operation that has started.
Such a worker retains its slot until actual completion. A blocked shared
executor can keep queued reservations saturated until it drains. A stopped
event loop or externally destroyed executor is not guaranteed recoverable;
process restart remains the last resort for non-returning threads.
Per-process limits are not distributed load limits; the batch runner cap
is per invocation. Existing provider and transport timeouts remain unchanged.
No empirical production-load, hard wall-clock, persistent-session recovery
or hosted acceptance is claimed. Tests use synthetic inputs and real local
executor contention, no upstream provider access or production changes.
