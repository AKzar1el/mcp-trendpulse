# V8.04f — Isolated recovery and platform verification

This slice converts operational limitations into reproducible, bounded
offline tests. It uses only temporary synthetic databases and exports,
real local subprocesses, a fake source transport and the existing MCP SDK.
No operator database, backup, credentials, provider quota, scheduler or
production instance is touched.

## Corrected race and rollback path

Catalog collection now uses the existing transactional
`reserve(..., guard_cooldown=True)` after the optimistic cooldown read.
If a sibling request records a cooldown before the reservation transaction,
the collector returns the same cooldown-blocked result without consuming
budget or starting the transport. This closes that specific check/reserve
race, not a guarantee of stopping already-admitted requests or all
distributed concurrency. Cache maintenance now removes the SQLite work
deadline handler on both successful and failing transaction paths before
commit/rollback, so an expired handler is not intentionally retained
during transaction finalization.

## Recovery exercises

- Four abrupt subprocess-exit export cases at the publication boundary,
  both before and after no-replace link / explicit replacement. Before
  publication final bytes are absent or old; after publication they are
  complete. The test removes only its own staging files.
- Abrupt uncommitted SQLite writer exit followed by the normal store
  reopening, integrity check and comparison of all committed cache,
  budget and cooldown rows. No manual journal deletion.
- SQLite backup of a quiescent synthetic database and restoration into
  a new empty directory, integrity and exact row comparisons, expiry
  cleanup preserving quota/cooldown. The original and backup remain
  unchanged. This is a fixture exercise, not a restore command.
- Bounded four-worker local load: 128 identical collection requests
  coalesce to one fake transport call; 64 distinct queries against an
  eight-operation budget produce exactly eight fake requests and 56
  budget blocks. No throughput/latency SLA or production load claim.
- Real local MCP stdio protocol initialize/list/call on two independent
  server processes using the same temporary cache. Repeated calls and
  restart preserve cached success, cached 429 and active cooldown, with
  exactly two fake transport invocations total. No automatic replay,
  hosted HTTP session resumption or real provider access.

The public repository's standard Windows hosted runner now runs the
locked Python 3.13 environment and these focused recovery, article
export, safe export and cache-maintenance tests. The existing Linux
Python matrix and packaging checks remain. No new dependencies or paid
runner class. This verifies the actual CI Windows runner, not the
operator's Windows install; inspect skips (e.g. unavailable symlinks)
and dependency manifest receipts separately.

## Boundaries still open

Abrupt process exit is not electrical power-loss testing, disk
controller failure, directory-fsync durability, or a full backup
strategy. Do not restore an old snapshot into an active database:
it can resurrect expired content, undercount reservations made after
the snapshot and shorten cooldowns. Restoring real data requires
separate owner authorization, quiescing writers, rights/retention
review and reconciliation of current quota/cooldown with a trusted
latest ledger. Backups have independent retention and deletion duties.
No automatic restore, pruning or quota reset is introduced.

Synthetic concurrent load is bounded to the stated workload, not
sustained live traffic. Process-local callbacks and source telemetry
remain non-distributed. Actual hosted reconnect/auth isolation, complete
SDK/application logging privacy, physical erasure, source-specific
rights, production recovery and independent acceptance remain open.
