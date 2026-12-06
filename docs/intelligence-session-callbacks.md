# V8.04c — Optional session callback resilience

The V8.04b exact-head CI passed all 22 new executor/backpressure tests
on Python 3.11–3.14. Python 3.13/3.14 nevertheless failed an existing
sampling test that checked cancellation acknowledgement immediately after
the caller returned. Task cancellation is a request, not synchronous
acknowledgement; the regression now explicitly waits for the child's
cancellation event while retaining the caller completion bound.

A shared internal OptionalCallbackPool replaces the duplicate sampling,
MCP progress and news progress deadline helpers, preserving their existing
limits and deadlines. Admission is protected across threads/event loops,
including reservations made before task creation; client code is not
called before admission and no lock is held during task creation or an
async wait. Child tasks retain capacity until actual completion, consume
late exceptions, and cannot return a late sampling result to an abandoned
caller. Submission failure releases the reservation. Child cancellation
is an unavailable optional callback; caller cancellation still propagates.
Noncooperative children are cancelled without awaiting their shutdown.

Sampling warning/debug notifications were previously awaited without a
deadline and could strand a request after sampling had already failed.
They now have an independent four-task pool and a one-second deadline,
using only fixed messages rather than raw exception arguments. Local
summary fallback remains available. No additional inference, provider
call, new dependency, public tool, scheduler or production configuration
change. The limit is process-local, not distributed, and an event loop
blocked by synchronous client code or an indefinitely non-returning
callback cannot be forcefully recovered by this helper.

Offline regressions cover child/parent cancellation, noncooperative
diagnostic timeouts and saturation, private error text omission,
submission failure, late error cleanup and simultaneous admission from
two real event-loop threads. Full persistent transport restart,
reconnect, tenant isolation, source-health telemetry and sustained-load
acceptance remain separate work; these tests do not establish hosted
readiness.
