# V8.04a — Explicit request-cache expiry maintenance

The V8.03 rights audit identified that the legacy shared SQLite request cache
filters expired results but does not delete expired payloads. This first
operational-hardening slice adds a conservative **explicit, bounded local
maintenance operation**, not automatic garbage collection or a license grant.
No actual operator cache was opened or modified while preparing this code.

```python
from mcp_trendpulse.intelligence_cache_maintenance import prune_expired_request_cache

# Choose the exact existing, trusted, operator-owned cache database.
# Use an absolute path ending in intelligence.sqlite3.
preview = prune_expired_request_cache(existing_database_path, limit=128)

# Only after separate operator authorization and quiescing the cache writers:
result = prune_expired_request_cache(existing_database_path, apply=True, limit=128)
```

Preview uses SQLite read-only mode and query-only transaction; it never
creates a database, returns payloads, or removes rows. Apply requires
explicit boolean opt-in, an existing database, the exact three-table
BudgetCache schema, application/user version zero, rollback-journal mode,
and a regular unshared file on an absolute non-symlink path. Existing
journal/WAL sidecars, unknown schemas, triggers, malformed expiry metadata,
oversized databases or lock contention are rejected. This is a trusted-local
operation, not an attacker-controlled file interface. Schema matching
cannot establish file ownership or prevent hostile local path races.

Selection samples the actual current system clock inside the transaction,
not a caller-controlled future timestamp. Eligible rows are numeric
expiry <= cutoff only. At most 512 entries per invocation (default 128),
oldest expiry first with deterministic rowid tie-break; explicit flag
indicates additional expired rows. It is not a full-population count
when the limit is reached. Only rowids are selected; payloads are not
deserialized or exported. An atomic BEGIN IMMEDIATE transaction deletes
the selected still-expired rows, with SQLite secure_delete enabled, and
rolls back on failure. Active cache records, daily budget and cooldown
tables are untouched. No schema migration, VACUUM, resetting provider
limits, history/watch deletion, archive, scheduler or production access.

Bounded physical size 128 MiB, 1-second SQLite busy timeout and 3-second
progress-handler work allowance. These limit typical SQLite work but are
not hard I/O or wall-clock guarantees. A busy/oversized/corrupt database
needs operator review rather than silently skipping or retrying mutations.
A later explicit invocation can process another batch. No guarantee of
secure filesystem, free-page, journal or backup erasure. SQLite
secure_delete only applies to this deletion connection; historical
copies and already freed pages remain separate retention concerns.

**Remaining gate:** the legacy table has no reliable source identifier,
so this operation cannot determine source-specific earlier rights
deadlines or erase specific providers. It does not run automatically,
and an operator must still review all retention/rights constraints,
backups, access permissions and the deployed runtime. Restore/rollback
testing here covers transaction failure/restart; full backup restoration
and release rollback are not demonstrated. V8.04 continues with resource
limits, concurrency, timeout/cancellation, persistent MCP sessions,
privacy-safe telemetry, source health, exports and sustained load before
operational acceptance. V8.01/V8.02 independent evidence, V8.03 exact
rights, V8.05 conformance and V8.06/V8.07 authorization remain open.
