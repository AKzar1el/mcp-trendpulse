# V8.04i — Durable uncertainty guard for shared Google Trends operations

## Why a pre-request marker

V8.04h made configured coordination failures fail closed. It still could
not tell a restarted or sibling process about a 429 whose cooldown write
failed. Recording only after receiving a response cannot solve that crash
window. The new shared-state guard commits a single opaque owner and local
start time before a logical TrendSpy operation begins. It retains ownership
across the operation's HTTP requests and response decoding, including
detected embedded quota errors after HTTP 200. Only a known completion
retires its exact owner. Detected quota signals extend the existing
cooldown and retire the marker in the same SQLite transaction. SQLite
connections explicitly request synchronous=FULL; no power-loss claim.

Shared admission now serializes logical operations across participating
processes, not merely individual HTTP starts. A competing operation fails
closed rather than waiting indefinitely or interpreting a local busy guard
as a new upstream quota signal. Each actual HTTP request still passes the
existing paced reservation and cooldown checks. Valid cached results remain
usable without acquiring a new marker. No increased quota, retry, lease
expiry or provider request budget. A failure before the wrapped transport
starts can retire its marker. An unknown started outcome (transport failure,
unknown HTTP status or undecoded response) deliberately leaves the marker.
A swallowed transport exception or unknown status also prevents additional
HTTP starts and cannot be cleared by a normal logical return. A detected
quota signal prevents further HTTP starts for that logical operation.
The production thread-local proxy holds it through logical return/error
classification; standalone internal transport calls cover only the HTTP
status, not a later unrelated decoding operation. The guard does not
detect a provider rejection that the library itself silently returns as
success, nor an HTTP path that bypasses the supported session seam.

A process that knows its own completed outcome may retry only the local
atomic finalization with its exact token and original state instance;
it never retries the provider. On failure it preserves the marker.
If the process exits, no automatic expiry, PID inference or takeover
is attempted. Reopening a valid state with an outstanding marker allows
inspection but not new provider work.

## Migration and operator recovery

Quiesce all participants running older code before upgrading. An exact
legacy three-table state is migrated under the initialization file lock,
adding only the singleton operation_guard table and a fixed marker
.operation-guard-v1. Existing pacing, cooldown, cache and leases remain.
The migration marker precedes the schema commit, so interruption or later
loss of only the guard table/marker fails closed. Never delete or recreate
files to resolve a guard. Full-state deletion/rollback, concurrent
untrusted-directory replacement, old clients and power loss are not covered.

The internal local methods pending_operation() and
reconcile_abandoned_operation(owner, confirm_all_participants_stopped=True)
are operator-only recovery primitives, not new public tools or a background
task. Do not invoke reconciliation on a live request. First stop and
independently verify every participating process and in-flight operation
has stopped; preserve the trusted state and inspect the exact owner token.
The recovery primitive requires that token and explicit attestation, and
atomically extends cooldown to at least 24 hours from the recovery time,
never shortening an existing later cooldown, before clearing the guard.
This is a deliberately conservative local policy, not a verified upstream
quota reset time. Do not change the clock, switch directories or delete
state to shorten it. A failed recovery leaves the guard in place; operator
attestation is not a technical liveness proof. The actual user directory
must not be accessed or modified without separate authorization.

Tests exercise real temporary SQLite instances, concurrent admission,
actual process exit before transport/after an uncommitted 429/during
decoding and between the SQLite finalization mutations and their commit,
interrupted migration, missing initialization markers, wrong-owner recovery,
swallowed ambiguous transport failures, unknown outcomes,
and retained cooldown. No upstream calls, new dependencies, paid services,
public tools, scheduler, user state or production configuration changes.
Windows runs the focused suite. This is same-host cooperative safety on
trusted local storage, not distributed fencing, independent provider
availability, electrical power-loss durability, or hosted release evidence.
