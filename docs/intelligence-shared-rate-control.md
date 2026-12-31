# V8.04h — Shared rate-control failure handling

Historical checkpoint: the later [V8.04i durable operation guard](intelligence-durable-operation-guard.md) supersedes the three-table schema and the process-local-only boundary for uncommitted logical operations described here.

Optional same-host coordination is deliberately stricter when configured.
An absent/blank TRENDPULSE_SHARED_STATE_DIR still means process-local mode.
A configured directory that cannot be opened, validated or reserved is an
unavailable coordination service, not an opt-out. The application rejects
new coordinated provider work rather than silently dropping the shared gate.
An already-valid process-cache result remains usable without any provider
operation. Shared-cache reads/lease acquisition failures do not call the
loader. Publication or lease cleanup errors after a completed result remain
best effort; existing lease expiry bounds are retained. The stable public
provider_unavailable code is unchanged; the related-query transient retry
does not retry a local coordination refusal. A configured unpaced library
client is rejected before logical provider invocation.

## Existing state, new initialization and recovery

First initialization uses the existing filelock dependency and creates the
key, empty database and a small fixed initialization marker exclusively.
The marker is created before the other files, and existing initialized
state is opened with SQLite mode=rw, not an implicit create. The original
three-table schema is retained; compatible legacy databases are adopted
without changing pacing, cooldown, cache or leases. Missing rows/tables,
unexpected schema objects, wrong journal mode, malformed/nonfinite
pacing values and partial key/database pairs fail closed. No auto-repair,
rotation, quota reset, copying or deletion. A live instance also verifies
its database file identity, marker and key before opening a connection.
Regular single-link file checks and bounded key/marker reads prevent
several accidental substitution cases; the directory must be trusted.
If initialization is interrupted, the marker may intentionally require
operator investigation. If the marker and all state are removed or a
complete old valid snapshot is substituted, this is not authenticated
tamper/rollback detection.

Existing local exponential cooldown and shared durable cooldown remain.
A failed shared cooldown write leaves the local pending duration in memory.
After the local cooldown, admission must first reconcile it with a
successful durable write (conservatively reapplying the full duration);
missing state or failed reconciliation still blocks the original process.
This adds no upstream retry. Other processes cannot infer a 429 that was
never successfully committed, and the pending write is not crash-durable.
After a storage outage or process crash with an uncommitted quota signal,
quiesce all participants and reconcile the trusted latest cooldown before
restarting. Do not switch directories, delete the state, clear marker
files or use a different account to work around throttling. Same-host
processes must all run the compatible implementation; older versions
can still fail open. No distributed or provider quota guarantee.

Tests use temporary SQLite state, injected transport and storage
failures, deterministic clocks, concurrency and legacy-state fixtures.
Real SQLite write contention is exercised, as are actual subprocess exits
after a committed 429 and after the initialization marker is created.
Corrupt database bytes and invalid pacing inputs are refused without repair.
The focused Windows runner includes both shared-state suites.
No actual user cache or provider accessed. No new dependency, scheduler,
public tool, paid service or production configuration change. Recovery of
a lost 429 across process death, electrical power-loss durability,
hostile directory mutation, complete-state rollback, shared filesystem
semantics and live operational load are not established by this slice.
